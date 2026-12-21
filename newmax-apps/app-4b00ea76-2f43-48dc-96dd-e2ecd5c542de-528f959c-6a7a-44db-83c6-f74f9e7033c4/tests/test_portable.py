# -*- coding: utf-8 -*-
"""可移植运行环境测试：内嵌 pymysql、应用自带 Python 运行时、manifest 平台映射、单例锁与 setup_runtime.py。

离线、只使用标准库 + 标准库 unittest，不连 MySQL、不访问外网。
运行（应用根目录）：
    backend/runtime/python/bin/python3 -m unittest discover -s tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
VENDOR = BACKEND / "vendor"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import server  # noqa: E402


def _manifest_key():
    if os.name == "nt":
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def _venv_manifest_rel():
    """manifest.services.executable 中 backend/.venv 可执行文件的平台写法（正斜杠）。"""
    return "backend/.venv/Scripts/python.exe" if os.name == "nt" else "backend/.venv/bin/python"


def _venv_python_path(app):
    """backend/.venv 下 Python 可执行文件的实际文件系统路径。"""
    if os.name == "nt":
        return os.path.join(app, "backend", ".venv", "Scripts", "python.exe")
    return os.path.join(app, "backend", ".venv", "bin", "python")


def backend_symlinks():
    """后端目录内的符号链接（应为空：NewMax 源码校验不接受符号链接）。"""
    out = []
    for dirpath, dirnames, filenames in os.walk(str(BACKEND)):
        for name in dirnames + filenames:
            p = os.path.join(dirpath, name)
            if os.path.islink(p):
                out.append(p)
    return out


class PortableRuntimeTest(unittest.TestCase):
    def test_vendor_pymysql_present_and_importable_without_venv(self):
        vendor = VENDOR / "pymysql"
        self.assertTrue((vendor / "__init__.py").exists())
        self.assertTrue((vendor / "LICENSE").exists())
        r = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r); import pymysql; print(pymysql.VERSION)" % str(VENDOR)],
            capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip())

    def test_manifest_declares_portable_executables_for_all_platforms(self):
        data = json.loads((ROOT / "newmax.app.json").read_text(encoding="utf-8"))
        svc = next(s for s in data["services"] if s["id"] == "api")
        exe = svc["executable"]
        root_real = str(ROOT.resolve()) + os.sep
        for key in ("darwin", "win32", "linux"):
            self.assertIn(key, exe)
            rel = exe[key]
            self.assertFalse(os.path.isabs(rel), rel)
            # realpath containment：解析符号链接后仍在应用目录内
            resolved = str((ROOT / rel).resolve())
            self.assertTrue(resolved.startswith(root_real), (key, rel, resolved))
        if sys.platform == "darwin":
            bundled = ROOT / exe["darwin"]
            self.assertTrue(bundled.exists(), exe["darwin"])
            self.assertTrue(os.access(bundled, os.X_OK), exe["darwin"])

    def test_bundled_darwin_runtime_runs_and_is_relocatable(self):
        if sys.platform != "darwin":
            self.skipTest("bundled runtime is macOS-only")
        runtime = BACKEND / "runtime" / "python"
        self.assertTrue((runtime / "bin" / "python3.13").exists())
        # 运行时目录内不能带符号链接（NewMax 源码校验不接受符号链接）
        self.assertEqual([str(p) for p in backend_symlinks()], [])
        # 复制到新目录后仍能运行，且 sys.prefix 指向新位置（不依赖本机 uv 安装路径）
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "py")
            subprocess.run(["cp", "-R", str(runtime), dest], check=True, timeout=90)
            r = subprocess.run(
                [os.path.join(dest, "bin", "python3.13"), "-c",
                 "import sys; sys.path.insert(0, %r); import pymysql, ssl, json, http.server; "
                 "print(sys.prefix); print(sys.version_info[0])" % str(VENDOR)],
                capture_output=True, text=True, timeout=30,
                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = r.stdout.strip().splitlines()
            self.assertEqual(os.path.realpath(lines[0]), os.path.realpath(dest))
            self.assertEqual(lines[1], "3")

    def test_setup_runtime_check_passes_with_bundled_or_existing_runtime(self):
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "setup_runtime.py"), "--check"],
                           capture_output=True, text=True, timeout=60, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("可", r.stdout)

    def test_setup_runtime_creates_venv_offline_on_fresh_machine(self):
        # 模拟「没有自带运行时、也没有 venv」的接收方（Windows/Linux 或 Intel Mac）：
        # 复制最小源码到临时目录，用 DOCTORBOARD_SETUP_SKIP_BUNDLED=1 强制走创建 backend/.venv 分支。
        with tempfile.TemporaryDirectory() as tmp:
            app = os.path.join(tmp, "app")
            os.makedirs(os.path.join(app, "backend"))
            os.makedirs(os.path.join(app, "scripts"))
            shutil.copy2(BACKEND / "server.py", os.path.join(app, "backend", "server.py"))
            shutil.copytree(VENDOR, os.path.join(app, "backend", "vendor"))
            shutil.copy2(ROOT / "scripts" / "setup_runtime.py", os.path.join(app, "scripts", "setup_runtime.py"))
            shutil.copy2(ROOT / "newmax.app.json", os.path.join(app, "newmax.app.json"))
            script = os.path.join(app, "scripts", "setup_runtime.py")
            env = dict(os.environ, DOCTORBOARD_SETUP_SKIP_BUNDLED="1", PYTHONDONTWRITEBYTECODE="1")
            r = subprocess.run([sys.executable, script], capture_output=True, text=True, timeout=120, cwd=app, env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("已创建", r.stdout)
            venv_py = _venv_python_path(app)
            self.assertTrue(os.path.exists(venv_py), r.stdout)
            # 用新建的 venv 导入后端模块（触发 vendor pymysql 回退路径），确认可运行
            chk = subprocess.run(
                [venv_py, "-c",
                 "import sys; sys.path.insert(0, %r); import server; print('import ok', server.APP_ID_FALLBACK)" % os.path.join(app, "backend")],
                capture_output=True, text=True, timeout=30, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
            self.assertEqual(chk.returncode, 0, chk.stderr)
            self.assertIn("import ok", chk.stdout)
            # manifest 的当前平台可执行路径已指向 backend/.venv
            data = json.loads(Path(app, "newmax.app.json").read_text(encoding="utf-8"))
            svc = next(s for s in data["services"] if s["id"] == "api")
            self.assertEqual(svc["executable"][_manifest_key()], _venv_manifest_rel())


class SingletonLockTest(unittest.TestCase):
    def test_lock_is_exclusive_and_released_on_close(self):
        with tempfile.TemporaryDirectory() as d:
            lock_path = os.path.join(d, "service.lock")
            fd1 = server.acquire_singleton_lock(lock_path, wait=0.2)
            self.assertIsNotNone(fd1)
            try:
                server.write_lock_pid(fd1, 12345)
                self.assertEqual(Path(lock_path).read_text().strip(), "12345")
                fd2 = server.acquire_singleton_lock(lock_path, wait=0.2)
                self.assertIsNone(fd2)  # 已有持有者时获取失败
            finally:
                os.close(fd1)
            fd3 = server.acquire_singleton_lock(lock_path, wait=0.2)
            self.assertIsNotNone(fd3)  # 关闭后释放可再次获取
            os.close(fd3)

    def test_pid_alive(self):
        self.assertTrue(server._pid_alive(os.getpid()))
        self.assertFalse(server._pid_alive(-1))
        self.assertFalse(server._pid_alive(99999999))


if __name__ == "__main__":
    unittest.main()
