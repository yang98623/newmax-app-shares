#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Windows 真机验证脚本（也可在任意平台做基础冒烟自检）。

验证内容：
  1) python scripts/setup_runtime.py 在 Windows 上离线创建 backend/.venv（backend\\.venv\\Scripts\\python.exe）
     且再次 --check 返回 0；
  2) manifest.services.executable.win32 已对齐为 backend/.venv/Scripts/python.exe；
  3) 用新建 venv 的 Python 运行全部离线单元测试（tests/）；
  4) 用新建 venv 的 Python 模拟 NewMax 宿主启动「窗口后端」：
     backend/server.py --data-dir <临时目录> → connection.json → /health → /api/state → /api/web/status
     → 无 token 401 → /api/shutdown 安全退出并清理 connection.json；
  5) 用新建 venv 的 Python 启动局域网 Web 模式（随机端口 + 临时数据目录）：
     首页 200（登录浮层）→ 未登录 401 → 口令登录 200 + Cookie → /api/state 200(web=true)
     → Web 模式下 /api/web/start 403 → /api/shutdown 安全退出。

用法（应用根目录，任意 Python 3.9+）：
    python scripts/verify_windows.py
    powershell -ExecutionPolicy Bypass -File scripts\\verify_windows.ps1
报告同时输出到终端并写入应用根目录 verify_windows_report.txt（不要把报告连同 <appData> 一起分享）。
"""
import http.client
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

try:  # 保证 Windows 控制台/重定向时中文不因编码失败
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
REPORT = ROOT / "verify_windows_report.txt"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕过系统/环境代理访问本机
LINES = []


def log(msg=""):
    print(msg, flush=True)
    LINES.append(str(msg))


def run(cmd, timeout=300, cwd=None):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, env=env, cwd=str(cwd or ROOT))


def http_json(url, method="GET", token=None, body=None, timeout=10):
    headers = {}
    data = None
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    with OPENER.open(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def venv_python():
    if os.name == "nt":
        return BACKEND / ".venv" / "Scripts" / "python.exe"
    return BACKEND / ".venv" / "bin" / "python"


def wait_conn(conn_path, timeout=25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if conn_path.exists():
            try:
                info = json.loads(conn_path.read_text(encoding="utf-8"))
                if info.get("baseUrl") and info.get("token"):
                    return info
            except Exception:
                pass
        time.sleep(0.2)
    return None


def check_window_backend(py):
    """模拟 NewMax 宿主：启动窗口后端（无数据库配置的临时目录），验证健康、状态、鉴权与安全关闭。"""
    with tempfile.TemporaryDirectory() as tmp:
        conn = Path(tmp) / "connection.json"
        env = dict(os.environ, NEWMAX_APP_ID="verify-win-app", PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.Popen(
            [str(py), str(BACKEND / "server.py"), "--data-dir", tmp],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        try:
            info = wait_conn(conn, timeout=25)
            if not info:
                out = ""
                try:
                    proc.wait(timeout=3)
                    out = (proc.stdout.read() or b"").decode("utf-8", "replace")[-500:]
                except Exception:
                    proc.kill()
                log("✗ 窗口后端未发布 connection.json（25s 超时）。输出：" + out)
                return False
            base = info["baseUrl"]
            code, health = http_json(base + "/health", token=info["token"])
            assert code == 200 and health.get("ok"), health
            code, state = http_json(base + "/api/state", token=info["token"])
            assert code == 200 and state.get("ok") and state.get("web") is False and state.get("configured") is False, state
            code, wst = http_json(base + "/api/web/status", token=info["token"])
            assert code == 200 and wst.get("ok") and wst["data"].get("running") is False, wst
            try:
                http_json(base + "/api/state")
                raise AssertionError("未带 Bearer 访问 /api/state 应返回 401")
            except urllib.error.HTTPError as e:
                assert e.code == 401, e.code
            code, _ = http_json(base + "/api/shutdown", method="POST", token=info["token"], body={})
            assert code == 200
            for _ in range(60):
                if not conn.exists():
                    break
                time.sleep(0.1)
            proc.wait(timeout=10)
            assert not conn.exists(), "connection.json 未在关闭后清理"
            log("✓ 窗口后端：connection.json 发布、/health 200、/api/state 200(web=false, configured=false)、"
                "/api/web/status 200(running=false)、无 token 401、/api/shutdown 退出并清理 connection.json")
            return True
        except Exception as e:
            log(f"✗ 窗口后端验证失败：{e!r}")
            try:
                proc.kill()
            except Exception:
                pass
            return False


def check_web_mode(py):
    """用同一 Python 启动局域网 Web 模式（随机端口 + 临时数据目录），验证登录、接口与权限边界。"""
    with tempfile.TemporaryDirectory() as tmp:
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        conn = Path(tmp) / "web_connection.json"
        env = dict(os.environ, NEWMAX_APP_ID="verify-win-app", PYTHONDONTWRITEBYTECODE="1")
        proc = subprocess.Popen(
            [str(py), str(BACKEND / "server.py"), "--web", "--host", "127.0.0.1", "--port", str(port), "--data-dir", tmp],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        try:
            info = wait_conn(conn, timeout=25)
            if not info:
                log("✗ Web 模式未发布 web_connection.json（25s 超时）")
                return False
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/")
            r = c.getresponse()
            html = r.read().decode("utf-8", "replace")
            c.close()
            assert r.status == 200 and 'id="cfg-login"' in html, r.status
            try:
                http_json(base + "/api/state")
                raise AssertionError("未登录 /api/state 应返回 401")
            except urllib.error.HTTPError as e:
                assert e.code == 401, e.code
            passcode = json.loads((Path(tmp) / "web_auth.json").read_text(encoding="utf-8"))["passcode"]
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("POST", "/api/login",
                      body=json.dumps({"passcode": passcode.lower().replace("-", "")}).encode("utf-8"),
                      headers={"Content-Type": "application/json"})
            r = c.getresponse()
            r.read()
            sc = r.getheader("Set-Cookie") or ""
            c.close()
            assert r.status == 200 and "docboard_sid=" in sc, (r.status, sc)
            sid = sc.split("docboard_sid=", 1)[1].split(";", 1)[0]
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            c.request("GET", "/api/state", headers={"Cookie": "docboard_sid=" + sid})
            r = c.getresponse()
            data = json.loads(r.read().decode("utf-8"))
            c.close()
            assert r.status == 200 and data.get("ok") and data.get("web") is True, data
            try:
                req = urllib.request.Request(base + "/api/web/start", method="POST", data=b"{}",
                                             headers={"Cookie": "docboard_sid=" + sid, "Content-Type": "application/json"})
                OPENER.open(req, timeout=10)
                raise AssertionError("Web 模式下 POST /api/web/start 应返回 403")
            except urllib.error.HTTPError as e:
                assert e.code == 403, e.code
            code, _ = http_json(info["baseUrl"] + "/api/shutdown", method="POST", token=info["token"], body={})
            assert code == 200
            for _ in range(60):
                if not conn.exists():
                    break
                time.sleep(0.1)
            proc.wait(timeout=10)
            log("✓ 局域网 Web 模式：首页 200（含登录浮层）、未登录 401、口令登录 200 + Cookie、"
                "/api/state 200(web=true)、/api/web/start 403、/api/shutdown 退出")
            return True
        except Exception as e:
            log(f"✗ Web 模式验证失败：{e!r}")
            try:
                proc.kill()
            except Exception:
                pass
            return False


def main():
    log("医生运营看板 · Windows 真机验证")
    log(f"系统: {platform.platform()} | 架构: {platform.machine()} | Python {sys.version.split()[0]} | {sys.executable}")
    if os.name != "nt":
        log("提示：当前不是 Windows；win32 专属断言将跳过或按当前平台自检（用于验证脚本自身逻辑）。")
    ok_all = True

    # 1) setup_runtime.py
    r = run([sys.executable, ROOT / "scripts" / "setup_runtime.py"])
    log(f"$ python scripts/setup_runtime.py → rc={r.returncode}")
    for line in (r.stdout + r.stderr).strip().splitlines()[-6:]:
        log("  " + line)
    if r.returncode != 0:
        ok_all = False
    r2 = run([sys.executable, ROOT / "scripts" / "setup_runtime.py", "--check"])
    log(f"$ python scripts/setup_runtime.py --check → rc={r2.returncode}")
    for line in (r2.stdout + r2.stderr).strip().splitlines()[-3:]:
        log("  " + line)
    if r2.returncode != 0:
        ok_all = False

    # 2) manifest win32 路径
    data = json.loads((ROOT / "newmax.app.json").read_text(encoding="utf-8"))
    svc = next(s for s in data["services"] if s["id"] == "api")
    log("manifest.services.executable = " + json.dumps(svc.get("executable"), ensure_ascii=False))
    if os.name == "nt":
        if svc["executable"].get("win32") != "backend/.venv/Scripts/python.exe":
            log("✗ manifest.services.executable.win32 未指向 backend/.venv/Scripts/python.exe")
            ok_all = False
        else:
            log("✓ manifest.services.executable.win32 = backend/.venv/Scripts/python.exe")

    # 3) 选择用于后续验证的 Python
    vpy = venv_python()
    py_for_checks = None
    if vpy.exists():
        pv = run([vpy, "-c", "import sys; print(sys.version_info[0], sys.version.split()[0])"], timeout=30)
        if pv.returncode == 0:
            py_for_checks = vpy
            log(f"✓ 后端运行环境可用：{vpy}（Python {pv.stdout.strip()}）")
        else:
            log(f"✗ {vpy} 无法运行：{(pv.stderr or pv.stdout).strip()[-200:]}")
    if py_for_checks is None:
        if os.name == "nt":
            log(f"✗ 未找到可用的 {vpy}")
            ok_all = False
        else:
            py_for_checks = Path(sys.executable)
            log(f"（非 Windows：使用当前解释器做基础自检）{py_for_checks}")

    if py_for_checks is not None:
        # 4) 全部离线单元测试
        rt = run([py_for_checks, "-m", "unittest", "discover", "-s", "tests"], timeout=600)
        tail = (rt.stdout + rt.stderr).strip().splitlines()[-4:]
        log(f"$ <运行环境 python> -m unittest discover -s tests → rc={rt.returncode}")
        for line in tail:
            log("  " + line)
        if rt.returncode != 0:
            ok_all = False
        # 5) 窗口后端 + 6) Web 模式
        if not check_window_backend(py_for_checks):
            ok_all = False
        if not check_web_mode(py_for_checks):
            ok_all = False

    log("")
    log("总结果: " + ("全部通过" if ok_all else "存在失败项"))
    try:
        REPORT.write_text("\n".join(LINES) + "\n", encoding="utf-8")
        print("\n报告已写入: " + str(REPORT), flush=True)
    except OSError as e:
        print(f"\n报告写入失败（不影响结果）：{e}", flush=True)
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
