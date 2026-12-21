# -*- coding: utf-8 -*-
"""离线一键部署包测试：构建产物、安全扫描（不含凭据/缓存/口令）与真实安装生命周期。

离线、只使用 Python 标准库；不连 MySQL、不访问外网；安装测试使用临时 HOME / 临时安装目录 / 随机端口，
不会碰真实桌面、真实 ~/.doctor-ops-board 或正在运行的看板服务。
运行（应用根目录）：
    backend/runtime/python/bin/python3.13 -m unittest tests.test_bundle -v
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = ROOT / "scripts" / "build_offline_bundle.py"
BOARDCTL = ROOT / "scripts" / "boardctl.py"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 模块级共享的构建产物目录（只构建一次，避免每个用例重复压缩 46MB 运行时）
_BUILD_TMP = None
_BUILD_INFO = {}


def _load_build_module():
    spec = importlib.util.spec_from_file_location("build_offline_bundle_under_test", BUILD_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bundle = _load_build_module()


def _build_once():
    global _BUILD_TMP
    if _BUILD_TMP is not None:
        return _BUILD_TMP
    _BUILD_TMP = tempfile.mkdtemp(prefix="board-bundle-build-")
    out = Path(_BUILD_TMP)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        bundle.main(["--out", str(out)])
    _BUILD_INFO["out"] = out
    _BUILD_INFO["mac"] = out / bundle.MAC_ZIP_NAME
    _BUILD_INFO["universal"] = out / bundle.UNIVERSAL_ZIP_NAME
    return _BUILD_TMP


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract(zip_path: Path, dest: Path):
    """解压并恢复 Unix 权限位（zipfile.extractall 不恢复可执行位）。"""
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            out = dest / info.filename
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            mode = (info.external_attr >> 16) & 0o777
            if mode:
                try:
                    os.chmod(out, mode)
                except OSError:
                    pass


def _free_port(exclude=None):
    while True:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        if port != exclude:
            return port


def _port_open(port):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def _req(url, method="GET", data=None, headers=None, timeout=8):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    h = dict(headers or {})
    if body is not None:
        h.setdefault("Content-Type", "application/json")
    r = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with OPENER.open(r, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()
    except Exception as e:
        return 0, None, str(e).encode("utf-8")


def _wait_up(base, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        code, _h, _b = _req(base + "/", timeout=1)
        if code == 200:
            return True
        time.sleep(0.2)
    return False


class TestBundleBuild(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _build_once()
        cls.out = _BUILD_INFO["out"]
        cls.mac = _BUILD_INFO["mac"]
        cls.uni = _BUILD_INFO["universal"]

    def test_outputs_and_checksums(self):
        for p in (self.mac, self.uni, self.out / "SHA256SUMS.txt", self.out / "离线部署包说明.txt"):
            self.assertTrue(p.is_file(), p)
        sums = (self.out / "SHA256SUMS.txt").read_text(encoding="utf-8")
        self.assertIn("%s  %s" % (_sha256(self.mac), self.mac.name), sums)
        self.assertIn("%s  %s" % (_sha256(self.uni), self.uni.name), sums)
        note = (self.out / "离线部署包说明.txt").read_text(encoding="utf-8")
        self.assertIn("不要上传到公网", note)
        for p in (self.mac, self.uni):
            text = _usage_text(p)
            self.assertIn("不要上传到公网", text)
            self.assertIn("仅限公司内部分发", text)
        self.assertIn("Apple Silicon", _usage_text(self.mac))
        self.assertNotIn("需要本机已安装 Python", _usage_text(self.mac))
        self.assertIn("Python 3.9", _usage_text(self.uni))
        self.assertIn("Windows", _usage_text(self.uni))

    def test_universal_layout_has_no_runtime(self):
        with zipfile.ZipFile(self.uni) as zf:
            names = set(zf.namelist())
            self.assertIn("医生运营看板-离线部署包/install.py", names)
            self.assertIn("医生运营看板-离线部署包/一键安装并启动.command", names)
            self.assertIn("医生运营看板-离线部署包/一键安装并启动.bat", names)
            self.assertIn("医生运营看板-离线部署包/使用说明.txt", names)
            self.assertIn("医生运营看板-离线部署包/app/backend/server.py", names)
            self.assertIn("医生运营看板-离线部署包/app/backend/vendor/pymysql/__init__.py", names)
            self.assertIn("医生运营看板-离线部署包/app/src/app.js", names)
            self.assertIn("医生运营看板-离线部署包/app/scripts/setup_runtime.py", names)
            self.assertFalse(any("/backend/runtime/" in n for n in names))
            self.assertEqual(zf.read("医生运营看板-离线部署包/install.py"), BOARDCTL.read_bytes())

    def test_mac_layout_has_runtime_and_exec_bits(self):
        with zipfile.ZipFile(self.mac) as zf:
            by_name = {i.filename: i for i in zf.infolist()}
            rt = "医生运营看板-离线部署包/app/backend/runtime/python/bin/python3.13"
            self.assertIn(rt, by_name)
            mode = lambda n: (by_name[n].external_attr >> 16) & 0o777
            self.assertTrue(mode(rt) & 0o111, "运行时需可执行")
            self.assertTrue(mode("医生运营看板-离线部署包/install.py") & 0o111)
            self.assertTrue(mode("医生运营看板-离线部署包/一键安装并启动.command") & 0o111)
            for info in zf.infolist():
                self.assertNotEqual(((info.external_attr >> 16) & 0o170000), 0o120000, "不允许符号链接：" + info.filename)
            self.assertEqual(zf.read("医生运营看板-离线部署包/install.py"), BOARDCTL.read_bytes())
            cmd = zf.read("医生运营看板-离线部署包/一键安装并启动.command").decode("utf-8", "replace")
            bat = zf.read("医生运营看板-离线部署包/一键安装并启动.bat").decode("utf-8", "replace")
            self.assertIn("#!/bin/bash", cmd)
            self.assertIn("install.py install", cmd)
            self.assertIn("install.py install", bat)

    def test_archives_have_no_secrets_cache_or_dev_files(self):
        for p in (self.mac, self.uni):
            with zipfile.ZipFile(p) as zf:
                names = zf.namelist()
                for n in names:
                    base = n.rsplit("/", 1)[-1]
                    self.assertNotIn(base, bundle.FORBIDDEN_NAMES, n)
                    self.assertNotIn("__pycache__", n, n)
                    self.assertNotIn("/tests/", "/" + n, n)
                    self.assertNotIn("/.venv/", "/" + n, n)
                    self.assertNotIn("/dist/", "/" + n, n)
                    self.assertFalse(n.endswith((".pyc", ".log", ".lock")), n)
                self.assertTrue(names)
            with zipfile.ZipFile(p) as zf:
                for info in zf.infolist():
                    if info.filename.lower().endswith(bundle.TEXT_SUFFIXES):
                        text = zf.read(info).decode("utf-8", "replace")
                        self.assertNotIn("app-data/app-4b00ea76", text, info.filename)
            self.assertEqual(bundle.check_archive_safety(p), [])

    def test_safety_scan_detects_leaks(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            (td / "data").mkdir()
            (td / "data" / "config.json").write_text(json.dumps({
                "host": "10.20.30.40", "port": 3306, "user": "u", "password": "Sup3r-Secret-Pw!", "database": "bi_analysis",
            }), encoding="utf-8")
            bad = td / "bad.zip"
            with zipfile.ZipFile(bad, "w") as zf:
                zf.writestr("bundle/app/config.json", "{}")
                zf.writestr("bundle/app/notes.txt", "db host 10.20.30.40")
                zf.writestr("bundle/app/scripts/x.py", "pw = 'Sup3r-Secret-Pw!'")
                zf.writestr("bundle/app/helper.txt", "缓存路径 /Users/x/.newmax/app-data/app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de/cache")
            problems = bundle.check_archive_safety(bad, data_dir=td / "data")
            joined = "\n".join(problems)
            self.assertIn("禁止文件", joined)
            self.assertIn("主机地址", joined)
            self.assertIn("密码", joined)
            self.assertIn("数据目录路径", joined)


def _usage_text(zip_path: Path) -> str:
    with zipfile.ZipFile(zip_path) as zf:
        return zf.read("医生运营看板-离线部署包/使用说明.txt").decode("utf-8")


class TestBundleInstallLifecycle(unittest.TestCase):
    """在临时 HOME、临时安装目录与随机端口上真实执行一次完整生命周期（安装→使用→升级→卸载）。"""

    @classmethod
    def setUpClass(cls):
        if sys.version_info < (3, 9):
            raise unittest.SkipTest("需要 Python 3.9+")
        _build_once()
        is_mac_arm = sys.platform == "darwin" and platform.machine() == "arm64"
        cls.kind = "mac-arm64" if is_mac_arm else "universal"
        cls.zip_path = _BUILD_INFO["mac"] if is_mac_arm else _BUILD_INFO["universal"]
        cls.tmp = Path(tempfile.mkdtemp(prefix="board-bundle-install-"))
        cls.home = cls.tmp / "home"
        (cls.home / "Desktop").mkdir(parents=True)
        cls.unpacked = cls.tmp / "unpacked"
        _extract(cls.zip_path, cls.unpacked)
        cls.bundle_dir = cls.unpacked / "医生运营看板-离线部署包"
        if not (cls.bundle_dir / "install.py").exists():
            raise unittest.SkipTest("解压后的部署包结构不完整")
        cls.inst = cls.tmp / "inst"
        cls.port1 = _free_port()
        cls.port2 = _free_port(exclude=cls.port1)
        cls.base1 = "http://127.0.0.1:%d" % cls.port1
        cls.base2 = "http://127.0.0.1:%d" % cls.port2
        cls.env = dict(os.environ, HOME=str(cls.home), USERPROFILE=str(cls.home), BOARD_NO_PAUSE="1")
        # 与真实“双击安装”一致：macOS 包用包内自带运行时；通用版用本机 Python
        if cls.kind == "mac-arm64":
            cls.pkg_py = cls.bundle_dir / "app" / "backend" / "runtime" / "python" / "bin" / "python3.13"
        else:
            cls.pkg_py = Path(sys.executable)
        cls.install_log = cls._run_install(port=cls.port1)

    @classmethod
    def _installed_python(cls):
        if (cls.inst / "app" / "backend" / "runtime" / "python" / "bin" / "python3.13").exists():
            return cls.inst / "app" / "backend" / "runtime" / "python" / "bin" / "python3.13"
        if os.name == "nt":
            return cls.inst / "app" / "backend" / ".venv" / "Scripts" / "python.exe"
        return cls.inst / "app" / "backend" / ".venv" / "bin" / "python"

    @classmethod
    def _run_install(cls, port):
        r = subprocess.run(
            [str(cls.pkg_py), str(cls.bundle_dir / "install.py"), "install", "--install-dir", str(cls.inst),
             "--port", str(port), "--no-browser", "--no-pause", "--skip-db"],
            capture_output=True, text=True, env=cls.env, cwd=str(cls.bundle_dir), timeout=120)
        return r

    @classmethod
    def tearDownClass(cls):
        try:
            ctl = cls.inst / "boardctl.py"
            py = cls._installed_python()
            if ctl.exists() and py.exists():
                subprocess.run([str(py), str(ctl), "stop"], capture_output=True, text=True, env=cls.env, timeout=30)
        except Exception:
            pass
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _ctl(self, *args, timeout=60):
        r = subprocess.run([str(self._installed_python()), str(self.inst / "boardctl.py")] + list(args),
                           capture_output=True, text=True, env=self.env, timeout=timeout)
        return r.returncode, (r.stdout or "") + (r.stderr or "")

    def _passcode(self):
        rc, out = self._ctl("show-passcode")
        self.assertEqual(rc, 0, out)
        return out.strip().splitlines()[-1].strip()

    def _login(self, base, pc):
        code, hd, _b = _req(base + "/api/login", "POST", {"passcode": pc})
        self.assertEqual(code, 200)
        return (hd.get("Set-Cookie") or "").split(";")[0]

    def test_lifecycle(self):
        # ---- 1) 安装 ----
        self.assertEqual(self.install_log.returncode, 0, (self.install_log.stdout or "") + (self.install_log.stderr or ""))
        self.assertTrue((self.inst / "boardctl.py").is_file())
        self.assertTrue(_wait_up(self.base1), "安装后看板未在端口 %d 响应" % self.port1)
        if self.kind == "mac-arm64":
            self.assertTrue((self.inst / "app" / "backend" / "runtime" / "python" / "bin" / "python3.13").exists())
            self.assertFalse((self.inst / "app" / "backend" / ".venv").exists())
        else:
            self.assertTrue(self._installed_python().exists(), "通用版应离线创建 backend/.venv")
        for name in (("启动看板.command", "停止看板.command", "配置数据库.command") if os.name != "nt" else
                     ("启动看板.bat", "停止看板.bat", "配置数据库.bat")):
            self.assertTrue((self.inst / name).is_file(), name)
        code, _h, body = _req(self.base1 + "/")
        self.assertEqual(code, 200)
        self.assertIn("医生运营看板", body.decode("utf-8", "replace"))
        self.assertEqual(_req(self.base1 + "/api/state")[0], 401)
        self.assertEqual(_req(self.base1 + "/api/login", "POST", {"passcode": "WRONG-CODE"})[0], 401)
        pc = self._passcode()
        cookie = self._login(self.base1, pc.lower().replace("-", ""))
        self.assertIn("docboard_sid=", cookie)
        code, _h, body = _req(self.base1 + "/api/state", headers={"Cookie": cookie})
        st = json.loads(body)
        self.assertEqual((code, st.get("ok"), st.get("web"), st.get("configured")), (200, True, True, False))
        self.assertEqual(_req(self.base1 + "/api/web/status", headers={"Cookie": cookie})[0], 403)
        self.assertEqual(_req(self.base1 + "/api/config", "POST", {"host": "127.0.0.1", "user": "x"},
                              headers={"Cookie": cookie})[0], 403)
        self.assertNotIn(pc, _req(self.base1 + "/api/state")[2].decode("utf-8", "replace"))
        self.assertEqual((self.inst / "data" / "web_auth.json").stat().st_mode & 0o777, 0o600)

        # ---- 2) 修改口令（自动重启；旧口令与旧会话失效） ----
        rc, out = self._ctl("set-passcode", "--random")
        self.assertEqual(rc, 0, out)
        self.assertTrue(_wait_up(self.base1))
        new_pc = self._passcode()
        self.assertNotEqual(new_pc, pc)
        self.assertEqual(_req(self.base1 + "/api/login", "POST", {"passcode": pc})[0], 401)
        cookie = self._login(self.base1, new_pc)

        # ---- 3) 配置数据库（假配置 + --no-test，不连接真实数据库） ----
        rc, out = self._ctl("set-db", "--host", "127.0.0.1", "--port", "3399", "--user", "demo_user",
                            "--password", "demo-pass-123", "--database", "bi_analysis", "--no-test")
        self.assertEqual(rc, 0, out)
        cfg_path = self.inst / "data" / "config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual((cfg["host"], cfg["port"], cfg["user"], cfg["database"]), ("127.0.0.1", 3399, "demo_user", "bi_analysis"))
        self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(_wait_up(self.base1))
        self.assertEqual(_req(self.base1 + "/api/state", headers={"Cookie": cookie})[0], 401)  # 重启后旧会话失效
        cookie = self._login(self.base1, new_pc)
        code, _h, body = _req(self.base1 + "/api/state", headers={"Cookie": cookie})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body).get("configured"))
        self.assertNotIn("demo-pass-123", body.decode("utf-8", "replace"))

        # ---- 4) 停止 / 启动（口令与配置保留） ----
        rc, out = self._ctl("stop")
        self.assertEqual(rc, 0, out)
        self.assertFalse(_port_open(self.port1))
        self.assertFalse((self.inst / "data" / "web_connection.json").exists())
        rc, out = self._ctl("launch", "--no-browser", "--no-pause")
        self.assertEqual(rc, 0, out)
        self.assertTrue(_wait_up(self.base1))
        self.assertEqual(self._passcode(), new_pc)
        self._login(self.base1, new_pc)

        # ---- 5) 换端口（自动重启） ----
        rc, out = self._ctl("port", str(self.port2))
        self.assertEqual(rc, 0, out)
        self.assertTrue(_wait_up(self.base2), "换端口后新端口未响应")
        self.assertFalse(_port_open(self.port1))
        self.assertEqual(_req(self.base2 + "/")[0], 200)

        # ---- 6) 升级（再次安装）：先停旧服务再覆盖文件，保留配置与口令 ----
        r = self._run_install(port=self.port2)
        self.assertEqual(r.returncode, 0, (r.stdout or "") + (r.stderr or ""))
        self.assertTrue(_wait_up(self.base2))
        cfg2 = json.loads((self.inst / "data" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg2["user"], "demo_user")
        self.assertEqual(self._passcode(), new_pc)
        if self.kind == "mac-arm64":
            self.assertFalse((self.inst / "app" / "backend" / ".venv").exists(), "升级不应损坏自带运行时")

        # ---- 7) 卸载（停止服务并删除安装目录） ----
        rc, out = self._ctl("uninstall")
        self.assertEqual(rc, 0, out)
        self.assertFalse(self.inst.exists())
        self.assertFalse(_port_open(self.port2))
        if sys.platform == "darwin":
            desktop = self.home / "Desktop" / "医生运营看板.command"
            self.assertFalse(desktop.exists(), "卸载应移除桌面入口")


if __name__ == "__main__":
    unittest.main()
