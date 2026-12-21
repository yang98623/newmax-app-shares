#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""医生运营看板 · 离线部署版：安装与启停管理（只依赖 Python 标准库，全程离线）。

两种运行位置（同一份代码）：
1) 解压后的部署包目录里的 install.py：
       python install.py install            # 安装到用户目录并启动（双击「一键安装并启动」等效）
2) 安装目录（默认 ~/.doctor-ops-board）里的 boardctl.py：
       python boardctl.py launch            # 启动（若未运行）并打开浏览器
       python boardctl.py start | stop | status
       python boardctl.py show-passcode | set-passcode [--random | 新口令]
       python boardctl.py set-db [--host ... --user ... --password ...]   # 配置只读 MySQL 连接
       python boardctl.py port 8770         # 修改监听端口
       python boardctl.py uninstall [--keep-data]

说明：
- 安装目录：默认 ~/.doctor-ops-board（Windows 为 C:\\Users\\<你>\\.doctor-ops-board），内含 app/ 与 data/；
- 数据目录：<安装目录>/data，保存数据库连接 config.json（0600）、访问口令 web_auth.json（0600）与缓存；
- 看板服务由 <安装目录>/app/backend/server.py --web 提供（默认 0.0.0.0:8765），后台运行、关闭终端后仍可用；
- 仅限可信局域网使用（HTTP 明文、访问口令门禁）；数据库账号与密码只保存在服务端 config.json，不会下发到浏览器。
"""
from __future__ import annotations

import argparse
import datetime
import getpass
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_ID = "app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de"
APP_NAME = "医生运营看板"
DEFAULT_PORT = 8765
DEFAULT_HOST = "0.0.0.0"
PASSCODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
MARKER = "doctor-ops-board launcher"
DEFAULT_INSTALL_DIR = Path.home() / ".doctor-ops-board"

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ----------------------------------------------------------------------------
# 基础工具
# ----------------------------------------------------------------------------
def _setup_console():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # Python 3.7+
        except Exception:
            pass


def log(msg=""):
    print(msg, flush=True)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_atomic(path, obj, mode=0o600):
    path = str(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def lan_ipv4():
    """尽力获取本机局域网 IPv4（UDP connect 不发包）；取不到返回 None。"""
    for target in ("10.255.255.255", "192.168.0.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect((target, 1))
                ip = s.getsockname()[0]
            finally:
                s.close()
            if ip and not ip.startswith("127."):
                return ip
        except OSError:
            continue
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return None


def generate_passcode():
    raw = "".join(secrets.choice(PASSCODE_ALPHABET) for _ in range(8))
    return raw[:4] + "-" + raw[4:]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pid_alive(pid):
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        if os.name == "nt":  # pragma: no cover - Windows
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            k32 = ctypes.windll.kernel32
            handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == STILL_ACTIVE
                return False
            finally:
                k32.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------
# 目录与模式
# ----------------------------------------------------------------------------
def bundle_root():
    """当前文件是部署包里的 install.py 时返回包根目录，否则返回 None。"""
    here = Path(__file__).resolve().parent
    if Path(__file__).name == "install.py" and (here / "app" / "backend" / "server.py").exists():
        return here
    return None


def installed_root():
    if bundle_root() is not None or Path(__file__).name == "install.py":
        return None  # 包内模式（install.py），不是已安装目录
    return Path(__file__).resolve().parent


def data_dir_of(install_dir: Path) -> Path:
    return install_dir / "data"


def ensure_data_dir(install_dir: Path, quiet=False):
    data = data_dir_of(install_dir)
    data.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(data, 0o700)
    except OSError:
        pass
    cfg = read_json(data / "board.json")
    if not isinstance(cfg, dict):
        cfg = {}
    changed = False
    if not isinstance(cfg.get("port"), int) or not (1 <= cfg["port"] <= 65535):
        cfg["port"] = DEFAULT_PORT
        changed = True
    if not cfg.get("host"):
        cfg["host"] = DEFAULT_HOST
        changed = True
    if changed:
        write_json_atomic(data / "board.json", {"port": cfg["port"], "host": cfg["host"]}, 0o600)
    return data


def board_settings(data: Path):
    cfg = read_json(data / "board.json")
    if not isinstance(cfg, dict):
        cfg = {}
    port = cfg.get("port") if isinstance(cfg.get("port"), int) and 1 <= cfg.get("port", 0) <= 65535 else DEFAULT_PORT
    host = cfg.get("host") or DEFAULT_HOST
    return port, host


def ensure_passcode(data: Path) -> str:
    """读取已有访问口令；不存在则生成并保存（0600）。"""
    auth_path = data / "web_auth.json"
    auth = read_json(auth_path) or {}
    pc = str(auth.get("passcode") or "").strip()
    if not pc:
        pc = generate_passcode()
        write_json_atomic(auth_path, {"passcode": pc, "updatedAt": int(time.time())}, 0o600)
    return pc


def read_db_config(data: Path):
    cfg = read_json(data / "config.json")
    return cfg if isinstance(cfg, dict) and cfg.get("host") and cfg.get("user") else None


# ----------------------------------------------------------------------------
# 运行环境（离线）
# ----------------------------------------------------------------------------
def candidate_pythons(app_dir: Path):
    """按优先级列出本安装可用的后端 Python 解释器。"""
    out = []
    if sys.platform == "darwin":
        out.append(app_dir / "backend" / "runtime" / "python" / "bin" / "python3.13")
        out.append(app_dir / "backend" / ".venv" / "bin" / "python")
    elif os.name == "nt":  # pragma: no cover - Windows
        out.append(app_dir / "backend" / ".venv" / "Scripts" / "python.exe")
    else:
        out.append(app_dir / "backend" / ".venv" / "bin" / "python")
    return out


def _probe(py: Path, app_dir: Path):
    """验证解释器可执行，并能加载内嵌 pymysql 与后端所需标准库。"""
    vendor = app_dir / "backend" / "vendor"
    code = (
        "import sys; sys.path.insert(0, %r); "
        "import pymysql, ssl, json, gzip, threading, http.server, urllib.request, decimal; "
        "print('%%d.%%d' %% sys.version_info[:2])" % str(vendor)
    )
    extra = {}
    if os.name == "nt":  # pragma: no cover - Windows
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run([str(py), "-c", code], capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL, **extra)
    except Exception as e:
        return False, str(e)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "无法执行").strip().splitlines()
        return False, (tail[-1] if tail else "无法执行")[:200]
    return True, r.stdout.strip()


def find_working_python(app_dir: Path):
    for py in candidate_pythons(app_dir):
        ok, _info = _probe(py, app_dir)
        if ok:
            return py
    return None


def prepare_runtime(app_dir: Path, verbose=True):
    """返回可用于运行后端的 Python 路径；缺失时尝试用当前 Python 离线创建 backend/.venv。"""
    py = find_working_python(app_dir)
    if py is not None:
        if verbose:
            log("✓ 后端运行环境就绪：%s" % py)
        return py
    if verbose:
        if sys.platform == "darwin" and not (app_dir / "backend" / "runtime" / "python" / "bin" / "python3.13").exists():
            log("提示：本安装包未附带 macOS 自带运行时（通用版），将使用本机 Python 创建运行环境。")
        elif sys.platform == "darwin":
            log("提示：应用自带的 macOS 运行时无法在本机执行（常见于 Intel 芯片 Mac），将使用本机 Python 创建运行环境。")
    if sys.version_info < (3, 9):
        log("✗ 需要 Python 3.9 或更高版本（当前 %d.%d）。请先安装 Python 3.9+ 后重新运行。" % sys.version_info[:2])
        return None
    setup = app_dir / "scripts" / "setup_runtime.py"
    if not setup.exists():
        log("✗ 安装包缺少 scripts/setup_runtime.py，无法准备运行环境。")
        return None
    if verbose:
        log("正在用本机 Python %s 离线创建运行环境 backend/.venv …" % sys.version.split()[0])
    r = subprocess.run([sys.executable, str(setup)], cwd=str(app_dir), capture_output=True, text=True,
                       stdin=subprocess.DEVNULL)
    if verbose and r.stdout.strip():
        for line in r.stdout.strip().splitlines():
            log("  " + line)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip().splitlines()
        log("✗ 准备运行环境失败：%s" % (tail[-1] if tail else "未知错误"))
        log("  请确认本机已安装 Python 3.9+（带 venv 模块），且对安装目录有写权限。")
        return None
    py = find_working_python(app_dir)
    if py is None:
        log("✗ 运行环境创建后仍无法加载后端依赖，请检查安装包是否完整。")
        return None
    if verbose:
        log("✓ 后端运行环境就绪：%s" % py)
    return py


# ----------------------------------------------------------------------------
# 服务控制
# ----------------------------------------------------------------------------
def _health(base_url, token, timeout=1.5):
    if not base_url or not token:
        return False
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/health",
                                     headers={"Authorization": "Bearer " + token})
        with _OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return bool(data and data.get("ok"))
    except Exception:
        return False


def read_connection(data: Path):
    info = read_json(data / "web_connection.json")
    if not isinstance(info, dict) or not info.get("baseUrl") or not info.get("token"):
        return None
    return info


def service_status(install_dir: Path):
    data = data_dir_of(install_dir)
    port, host = board_settings(data) if data.exists() else (DEFAULT_PORT, DEFAULT_HOST)
    info = read_connection(data) if data.exists() else None
    running = False
    conn_port = port
    if info:
        try:
            conn_port = int(info["baseUrl"].rsplit(":", 1)[1].split("/")[0]) or port
        except Exception:
            conn_port = port
        running = _health(info.get("baseUrl", ""), info.get("token", ""))
    lan = lan_ipv4()
    return {
        "running": running,
        "pid": info.get("pid") if (info and running) else None,
        "port": conn_port,
        "host": host,
        "localUrl": "http://127.0.0.1:%d/" % conn_port,
        "lanIp": lan,
        "lanUrl": ("http://%s:%d/" % (lan, conn_port)) if lan else None,
        "dataDir": str(data),
        "installDir": str(install_dir),
    }


def _log_tail(path: Path, limit=2000):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - limit))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def start_service(install_dir: Path, port=None, host=None, verbose=True):
    """后台启动看板服务并等待健康检查通过；已运行则直接返回状态。失败抛 RuntimeError（中文原因）。"""
    data = ensure_data_dir(install_dir)
    app_dir = install_dir / "app"
    cur = service_status(install_dir)
    if cur.get("running"):
        return cur
    ensure_passcode(data)
    cfg_port, cfg_host = board_settings(data)
    use_port = int(port or cfg_port)
    use_host = host or cfg_host
    py = find_working_python(app_dir)
    if py is None:
        raise RuntimeError("后端运行环境不可用：请重新运行安装（或检查安装包是否完整）")
    # 清理陈旧连接文件（记录的进程已不存在，或服务已不健康）
    conn_path = data / "web_connection.json"
    stale = read_json(conn_path)
    if stale and not _pid_alive(stale.get("pid", -1)):
        try:
            os.remove(conn_path)
        except OSError:
            pass
    server_py = app_dir / "backend" / "server.py"
    log_path = data / "server.log"
    argv = [str(py), str(server_py), "--web", "--host", use_host, "--port", str(use_port),
            "--data-dir", str(data)]
    extra = {}
    if os.name == "nt":  # pragma: no cover - Windows
        extra["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                  | getattr(subprocess, "DETACHED_PROCESS", 0))
    else:
        extra["start_new_session"] = True
    with open(log_path, "ab") as lf:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
                                cwd=str(app_dir), close_fds=True, **extra)
    threading.Thread(target=proc.wait, name="board-proc-reaper", daemon=True).start()
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        info = read_connection(data)
        if info and _health(info.get("baseUrl", ""), info.get("token", "")):
            st = service_status(install_dir)
            if st.get("running"):
                return st
        time.sleep(0.15)
    tail = _log_tail(log_path)
    if "已被占用" in tail:
        raise RuntimeError("端口 %d 已被占用（可能已有另一个程序或另一个看板实例在运行）。"
                           "可关闭占用程序，或执行 boardctl.py port 8770 换端口后重试。" % use_port)
    if proc.poll() is not None:
        last = [ln for ln in tail.strip().splitlines() if ln.strip()][-3:]
        raise RuntimeError("看板服务启动后意外退出%s（日志：%s）" % (
            ("：" + last[-1]) if last else "", log_path))
    try:
        proc.terminate()
    except Exception:
        pass
    raise RuntimeError("看板服务启动超时，请查看日志：%s" % log_path)


def stop_service(install_dir: Path, verbose=True):
    """停止看板服务；返回是否已停止。未运行时返回 False。"""
    data = data_dir_of(install_dir)
    conn_path = data / "web_connection.json"
    info = read_connection(data)
    if not info:
        return False
    st = service_status(install_dir)
    if not st.get("running"):
        # 残留连接文件：清理即可
        try:
            os.remove(conn_path)
        except OSError:
            pass
        return False
    try:
        req = urllib.request.Request(info["baseUrl"] + "/api/shutdown", method="POST", data=b"{}",
                                     headers={"Authorization": "Bearer " + info["token"],
                                              "Content-Type": "application/json"})
        with _OPENER.open(req, timeout=5) as resp:
            resp.read()
    except Exception:
        pass
    for _ in range(50):
        if not _health(info.get("baseUrl", ""), info.get("token", ""), timeout=0.5):
            break
        time.sleep(0.1)
    if _health(info.get("baseUrl", ""), info.get("token", ""), timeout=0.5):
        try:
            os.kill(int(info.get("pid")), signal.SIGTERM)
        except Exception:
            pass
        time.sleep(0.5)
    running = _health(info.get("baseUrl", ""), info.get("token", ""), timeout=0.5)
    if not running:
        try:
            if not _pid_alive(info.get("pid", -1)):
                os.remove(conn_path)
        except OSError:
            pass
    if verbose:
        log("已停止看板服务。" if not running else "停止失败：请手动结束进程 PID %s" % info.get("pid"))
    return not running


# ----------------------------------------------------------------------------
# 输出
# ----------------------------------------------------------------------------
def print_banner(st, passcode, install_dir: Path):
    data = data_dir_of(install_dir)
    db = read_db_config(data)
    log("")
    log("=" * 64)
    log("  %s · 已启动" % APP_NAME)
    log("  本机访问：   %s" % st["localUrl"])
    if st.get("lanUrl"):
        log("  局域网访问： %s   （同一局域网内的电脑或手机用这个）" % st["lanUrl"])
    else:
        log("  局域网访问： 未检测到局域网 IP（请确认这台电脑已连接公司网络/Wi-Fi）")
    if passcode:
        log("  访问口令：   %s   （不区分大小写，横线可省略）" % passcode)
    if db:
        log("  数据库连接： %s:%s / %s / %s（只读）" % (db.get("host"), db.get("port", 3306),
                                               db.get("user"), db.get("database", "rz_health_inquiry")))
    else:
        log("  数据库连接： 尚未配置 —— 请先运行安装目录里的「配置数据库」脚本（或 boardctl.py set-db），")
        log("               配置完成后停止并重新启动看板，再刷新浏览器。")
    log("  安装目录：   %s" % install_dir)
    log("  数据目录：   %s" % data)
    log("  停止服务：   运行安装目录里的「停止看板」脚本（或 boardctl.py stop）")
    log("")
    log("  说明：仅限可信局域网使用（HTTP 明文，未启用 HTTPS），请勿把端口映射到公网；")
    log("        数据库只读账号与密码只保存在本机数据目录，不会发送到浏览器；")
    log("        电脑休眠、关机或切换网络后同事可能无法访问，重新启动看板即可。")
    log("=" * 64)


def open_browser(url):
    try:
        if os.name == "nt" and hasattr(os, "startfile"):  # pragma: no cover - Windows
            os.startfile(url)  # type: ignore[attr-defined]
            return True
    except Exception:
        pass
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:
        return False


def pause_if_interactive(no_pause):
    if no_pause or os.environ.get("BOARD_NO_PAUSE") == "1":
        return
    try:
        if sys.stdin and sys.stdin.isatty():
            input("\n按回车键关闭本窗口（看板服务会继续在后台运行）...")
    except (EOFError, KeyboardInterrupt, OSError):
        pass


# ----------------------------------------------------------------------------
# 数据库连接配置
# ----------------------------------------------------------------------------
def _test_db_with_runtime(install_dir: Path, cfg):
    """用后端运行环境测试数据库连接（凭据经 stdin 传递，不出现在命令行参数中）。"""
    py = find_working_python(install_dir / "app")
    if py is None:
        return False, "后端运行环境不可用"
    backend = install_dir / "app" / "backend"
    code = (
        "import sys, json\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import server\n"
        "cfg = json.load(sys.stdin)\n"
        "try:\n"
        "    print('OK:' + str(server.test_db(cfg)))\n"
        "except Exception as e:\n"
        "    print('ERR:' + str(e))\n"
    )
    extra = {}
    if os.name == "nt":  # pragma: no cover - Windows
        extra["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run([str(py), "-c", code, str(backend)], input=json.dumps(cfg),
                           capture_output=True, text=True, timeout=25, **extra)
    except Exception as e:
        return False, str(e)
    out = (r.stdout or "").strip().splitlines()
    line = out[-1] if out else ""
    if line.startswith("OK:"):
        return True, line[3:].strip() or "OK"
    if line.startswith("ERR:"):
        return False, _friendly_db_error(line[4:].strip())
    err = (r.stderr or "").strip().splitlines()
    return False, (err[-1] if err else "数据库连接测试失败")[:200]


def _friendly_db_error(msg):
    if "Access denied" in msg:
        return "账号或密码错误（Access denied）"
    if "Unknown database" in msg:
        return "数据库不存在（Unknown database）"
    if "timed out" in msg or "Can't connect" in msg or "Connection refused" in msg:
        return "无法连接数据库服务，请检查地址、端口和网络：" + msg[:160]
    return msg[:200]


def save_db_config(install_dir: Path, cfg):
    data = ensure_data_dir(install_dir)
    old = read_db_config(data)
    write_json_atomic(data / "config.json", cfg, 0o600)
    # 连接变更后旧缓存不再可信：清理缓存（下次加载重建）
    changed = old != cfg
    if changed:
        for name in ("cache_efficiency.json.gz", "cache_cost.json.gz"):
            try:
                os.remove(data / name)
            except OSError:
                pass
    return changed


def prompt_db(install_dir: Path):
    """交互式引导填写只读 MySQL 连接并测试保存；返回是否已保存。"""
    if not sys.stdin or not sys.stdin.isatty():
        return False
    data = data_dir_of(install_dir)
    existing = read_db_config(data) or {}
    log("")
    log("配置只读 MySQL 连接（rz_health_inquiry）。直接回车可使用方括号中的默认值；输入 q 可跳过，稍后运行「配置数据库」再配。")
    for attempt in range(3):
        try:
            host = input("数据库主机（IP 或域名）[%s]: " % (existing.get("host") or "")).strip()
            if host.lower() == "q":
                return False
            host = host or existing.get("host") or ""
            if not host:
                log("主机不能为空。")
                continue
            port_s = input("端口 [%s]: " % (existing.get("port") or 3306)).strip()
            port = int(port_s) if port_s else int(existing.get("port") or 3306)
            if not (1 <= port <= 65535):
                log("端口不合法，应为 1–65535。")
                continue
            user = input("只读账号 [%s]: " % (existing.get("user") or "")).strip()
            user = user or existing.get("user") or ""
            if not user:
                log("账号不能为空。")
                continue
            pw = getpass.getpass("密码（输入时不显示）: ").strip()
            database = input("数据库名 [%s]: " % (existing.get("database") or "rz_health_inquiry")).strip()
            database = database or existing.get("database") or "rz_health_inquiry"
        except (EOFError, KeyboardInterrupt):
            log("\n已跳过数据库配置。")
            return False
        except ValueError:
            log("端口应为数字，请重试。")
            continue
        cfg = {"host": host, "port": port, "user": user, "password": pw, "database": database}
        log("正在测试连接 …")
        ok, info = _test_db_with_runtime(install_dir, cfg)
        if ok:
            save_db_config(install_dir, cfg)
            log("✓ 连接成功（MySQL %s），已保存到 %s（仅本机可读）" % (info, data / "config.json"))
            return True
        log("✗ 连接失败：%s" % info)
        retry = input("是否重新输入？[Y/n]: ").strip().lower()
        if retry == "n":
            break
    log("未保存数据库连接：可稍后运行安装目录里的「配置数据库」脚本（或 boardctl.py set-db）。")
    return False


def cmd_set_db(install_dir: Path, args):
    data = ensure_data_dir(install_dir)
    if args.host or args.user:
        if not args.host or not args.user:
            log("✗ 非交互配置需同时提供 --host 与 --user")
            return 2
        try:
            port = int(args.port)
        except ValueError:
            log("✗ --port 应为数字")
            return 2
        if not (1 <= port <= 65535):
            log("✗ --port 应在 1–65535 之间")
            return 2
        cfg = {"host": args.host.strip(), "port": port, "user": args.user.strip(),
               "password": args.password or "", "database": (args.database or "rz_health_inquiry").strip() or "rz_health_inquiry"}
        saved = True
        if not args.no_test:
            ok, info = _test_db_with_runtime(install_dir, cfg)
            if not ok:
                log("✗ 连接失败：%s" % info)
                return 1
            log("✓ 连接测试通过（MySQL %s）" % info)
    else:
        saved = prompt_db(install_dir)
        if not saved:
            pause_if_interactive(args.no_pause)
            return 1
    was_running = service_status(install_dir).get("running")
    if args.host or args.user:
        save_db_config(install_dir, cfg)
    log("✓ 数据库连接已保存：%s。（密码仅保存在本机 data/config.json，不会发送到浏览器）" %
        str(data / "config.json"))
    if was_running:
        log("看板服务正在运行：正在重启以加载新配置 …")
        stop_service(install_dir, verbose=False)
        try:
            st = start_service(install_dir)
            log("✓ 看板服务已重启：%s" % st["localUrl"])
        except RuntimeError as e:
            log("✗ 重启失败：%s" % e)
            pause_if_interactive(args.no_pause)
            return 1
    else:
        log("提示：请运行 boardctl.py start（或「启动看板」脚本）启动看板，再在浏览器中刷新数据。")
    pause_if_interactive(args.no_pause)
    return 0


# ----------------------------------------------------------------------------
# 快捷方式与安装
# ----------------------------------------------------------------------------
def _write_launcher(path: Path, content: str, executable=True):
    """写入启动脚本；已存在且不是本应用生成的同名文件时不覆盖，改用备用文件名。"""
    target = path
    if target.exists():
        try:
            if MARKER not in target.read_text(encoding="utf-8", errors="replace"):
                target = path.with_name(path.stem + "-看板" + path.suffix)
        except OSError:
            pass
    with open(target, "w", encoding="utf-8", newline=("\r\n" if target.suffix == ".bat" else "\n")) as f:
        f.write(content)
    if executable and os.name != "nt":
        try:
            os.chmod(target, 0o755)
        except OSError:
            pass
    return target


def _mac_command(py: Path, ctl: Path, subcmd: str, pause_after=False):
    lines = ["#!/bin/bash", "# " + MARKER, 'exec %s %s %s' % (_sh_quote(str(py)), _sh_quote(str(ctl)), subcmd)]
    if pause_after:
        lines = ["#!/bin/bash", "# " + MARKER,
                 '%s %s %s' % (_sh_quote(str(py)), _sh_quote(str(ctl)), subcmd),
                 'echo', 'read -r -p "按回车键关闭本窗口..." _']
    return "\n".join(lines) + "\n"


def _win_bat(py: Path, ctl: Path, subcmd: str, pause_after=False):
    lines = ["@echo off", "chcp 65001 >nul", "rem " + MARKER,
             '"%s" "%s" %s' % (py, ctl, subcmd)]
    if pause_after:
        lines.append("echo.")
        lines.append("pause")
    return "\r\n".join(lines) + "\r\n"


def create_shortcuts(install_dir: Path, py: Path):
    """在安装目录与桌面创建启动/停止/配置入口；返回已创建的路径列表。"""
    ctl = install_dir / "boardctl.py"
    made = []
    if os.name == "nt":  # pragma: no cover - Windows
        entries = [
            (install_dir / "启动看板.bat", _win_bat(py, ctl, "launch")),
            (install_dir / "停止看板.bat", _win_bat(py, ctl, "stop", pause_after=True)),
            (install_dir / "配置数据库.bat", _win_bat(py, ctl, "set-db")),
        ]
        desktop = Path.home() / "Desktop"
        if desktop.is_dir():
            entries.append((desktop / (APP_NAME + ".bat"), _win_bat(py, ctl, "launch")))
    elif sys.platform == "darwin":
        entries = [
            (install_dir / "启动看板.command", _mac_command(py, ctl, "launch")),
            (install_dir / "停止看板.command", _mac_command(py, ctl, "stop", pause_after=True)),
            (install_dir / "配置数据库.command", _mac_command(py, ctl, "set-db")),
        ]
        desktop = Path.home() / "Desktop"
        if desktop.is_dir():
            entries.append((desktop / (APP_NAME + ".command"), _mac_command(py, ctl, "launch")))
    else:
        entries = [
            (install_dir / "启动看板.sh", _mac_command(py, ctl, "launch")),
            (install_dir / "停止看板.sh", _mac_command(py, ctl, "stop", pause_after=True)),
            (install_dir / "配置数据库.sh", _mac_command(py, ctl, "set-db")),
        ]
        desktop = Path.home() / "Desktop"
        if desktop.is_dir():
            entries.append((desktop / (APP_NAME + ".sh"), _mac_command(py, ctl, "launch")))
    for path, content in entries:
        try:
            made.append(_write_launcher(path, content))
        except OSError as e:
            log("提示：无法创建 %s：%s" % (path, e))
    return made


def _sh_quote(s: str):
    return "'" + s.replace("'", "'\"'\"'") + "'"


def cmd_install(args):
    src_root = Path(__file__).resolve().parent
    src_app = src_root / "app"
    if not (src_app / "backend" / "server.py").exists():
        log("✗ 未找到安装包内容（app/backend/server.py）。请在解压后的部署包目录中运行本脚本。")
        return 2
    install_dir = Path(os.path.abspath(os.path.expanduser(args.install_dir))) if args.install_dir else DEFAULT_INSTALL_DIR
    if install_dir.resolve() == src_root.resolve():
        log("✗ 安装目录不能是部署包解压目录本身，请换一个目录。")
        return 2
    log("%s · 离线一键部署" % APP_NAME)
    log("安装目录：%s" % install_dir)
    install_dir.mkdir(parents=True, exist_ok=True)
    dst_app = install_dir / "app"
    # 0) 若同一安装目录的看板正在运行，先停止，避免覆盖正在使用的运行时/程序文件
    if data_dir_of(install_dir).exists() and service_status(install_dir).get("running"):
        log("检测到旧看板服务正在运行：先停止再更新文件 …")
        stop_service(install_dir, verbose=False)
    # 1) 复制应用文件（增量覆盖，保留已有 backend/.venv 与 data/）
    log("正在复制应用文件 …")
    try:
        shutil.copytree(src_app, dst_app, dirs_exist_ok=True, copy_function=shutil.copy2)
    except Exception as e:
        log("✗ 复制应用文件失败：%s" % e)
        return 1
    ctl = install_dir / "boardctl.py"
    src_ctl = Path(__file__).resolve()
    if ctl.resolve() != src_ctl:
        shutil.copy2(src_ctl, ctl)
    # 2) 数据目录与端口配置
    data = ensure_data_dir(install_dir)
    if args.port is not None:
        if not (1 <= int(args.port) <= 65535):
            log("✗ 端口不合法：应为 1–65535")
            return 2
        write_json_atomic(data / "board.json", {"port": int(args.port), "host": DEFAULT_HOST}, 0o600)
    # 3) 运行环境（macOS Apple Silicon 用自带运行时；其他平台离线创建 .venv）
    py = prepare_runtime(dst_app)
    if py is None:
        pause_if_interactive(args.no_pause)
        return 1
    ensure_passcode(data)
    made = create_shortcuts(install_dir, py)
    # 4) 首次配置数据库连接（交互式）
    if not read_db_config(data):
        if args.skip_db or not (sys.stdin and sys.stdin.isatty()):
            log("提示：尚未配置数据库连接。安装后可运行安装目录里的「配置数据库」脚本（或 boardctl.py set-db）。")
        else:
            prompt_db(install_dir)
    # 5) 启动服务
    if args.no_start:
        log("已安装（未启动，按 --no-start）。启动：%s %s start" % (py, ctl))
        pause_if_interactive(args.no_pause)
        return 0
    try:
        st = start_service(install_dir)
    except RuntimeError as e:
        log("✗ 启动失败：%s" % e)
        if py and "端口" in str(e):
            log("  换端口启动：%s %s port 8770 && %s %s start" % (py, ctl, py, ctl))
        pause_if_interactive(args.no_pause)
        return 1
    passcode = ensure_passcode(data)
    log("✓ 安装完成，已创建入口：%s" % "、".join(str(p) for p in made))
    print_banner(st, passcode, install_dir)
    if not args.no_browser:
        open_browser(st["localUrl"])
    pause_if_interactive(args.no_pause)
    return 0


# ----------------------------------------------------------------------------
# 已安装后的命令
# ----------------------------------------------------------------------------
def _need_installed():
    root = installed_root()
    if root is None or not (root / "app" / "backend" / "server.py").exists():
        log("✗ 未找到已安装的看板。请先在解压后的部署包目录里运行「一键安装并启动」（或 install.py install）。")
        return None
    return root


def _ensure_runtime_or_hint(root: Path):
    py = find_working_python(root / "app")
    if py is None:
        py = prepare_runtime(root / "app")
    return py


def cmd_launch(root: Path, args):
    py = _ensure_runtime_or_hint(root)
    if py is None:
        return 1
    data = ensure_data_dir(root)
    try:
        already = service_status(root).get("running")
        st = start_service(root)
    except RuntimeError as e:
        log("✗ 启动失败：%s" % e)
        pause_if_interactive(getattr(args, "no_pause", False))
        return 1
    passcode = ensure_passcode(data)
    if not already:
        log("看板服务已启动。")
    print_banner(st, passcode, root)
    if not getattr(args, "no_browser", False):
        if not open_browser(st["localUrl"]):
            log("（未能自动打开浏览器，请手动在浏览器访问上面的本机地址）")
    pause_if_interactive(getattr(args, "no_pause", False))
    return 0


def cmd_start(root: Path, args):
    py = _ensure_runtime_or_hint(root)
    if py is None:
        return 1
    try:
        st = start_service(root)
    except RuntimeError as e:
        log("✗ 启动失败：%s" % e)
        return 1
    print_banner(st, ensure_passcode(data_dir_of(root)), root)
    if getattr(args, "open", False):
        open_browser(st["localUrl"])
    return 0


def cmd_stop(root: Path, args):
    stopped = stop_service(root)
    if not stopped and not read_connection(data_dir_of(root)):
        log("看板服务当前未在运行。")
    return 0


def cmd_status(root: Path, args):
    data = data_dir_of(root)
    st = service_status(root)
    if st["running"]:
        log("状态：运行中（PID %s）" % st["pid"])
        log("本机访问：%s" % st["localUrl"])
        if st.get("lanUrl"):
            log("局域网访问：%s" % st["lanUrl"])
    else:
        log("状态：未运行（运行「启动看板」或 boardctl.py start 启动）")
    log("安装目录：%s" % root)
    log("数据目录：%s" % data)
    db = read_db_config(data)
    if db:
        log("数据库连接：%s:%s / %s / %s" % (db.get("host"), db.get("port", 3306), db.get("user"),
                                     db.get("database", "rz_health_inquiry")))
    else:
        log("数据库连接：尚未配置（运行「配置数据库」或 boardctl.py set-db）")
    return 0


def cmd_show_passcode(root: Path, args):
    auth = read_json(data_dir_of(root) / "web_auth.json") or {}
    pc = str(auth.get("passcode") or "").strip()
    if not pc:
        log("尚未生成访问口令：请先启动一次看板（boardctl.py start）。")
        return 1
    log(pc)
    return 0


def cmd_set_passcode(root: Path, args):
    data = data_dir_of(root)
    if args.random:
        pc = generate_passcode()
    else:
        pc = (args.value or "").strip()
        if not pc:
            log("用法：boardctl.py set-passcode 新口令  或  boardctl.py set-passcode --random")
            return 2
    if len(pc) < 4:
        log("✗ 口令至少 4 位")
        return 2
    was_running = service_status(root).get("running")
    write_json_atomic(data / "web_auth.json", {"passcode": pc, "updatedAt": int(time.time())}, 0o600)
    log("✓ 访问口令已更新：%s" % pc)
    if was_running:
        log("看板服务正在运行：正在重启以使新口令生效 …")
        stop_service(root, verbose=False)
        try:
            start_service(root)
            log("✓ 看板服务已重启，请用新口令重新登录浏览器。")
        except RuntimeError as e:
            log("✗ 重启失败：%s" % e)
            return 1
    return 0


def cmd_port(root: Path, args):
    data = ensure_data_dir(root)
    if not (1 <= args.value <= 65535):
        log("✗ 端口不合法：应为 1–65535")
        return 2
    was_running = service_status(root).get("running")
    if was_running:
        stop_service(root, verbose=False)
    write_json_atomic(data / "board.json", {"port": args.value, "host": DEFAULT_HOST}, 0o600)
    log("✓ 端口已设为 %d" % args.value)
    if was_running:
        try:
            st = start_service(root)
            log("✓ 看板服务已在新端口重启：%s" % st["localUrl"])
        except RuntimeError as e:
            log("✗ 在新端口启动失败：%s" % e)
            return 1
    else:
        log("下次启动后生效：http://127.0.0.1:%d/" % args.value)
    return 0


def cmd_uninstall(root: Path, args):
    if not (root / "boardctl.py").exists() or not (root / "app").exists():
        log("✗ 安装目录结构不符合预期，拒绝卸载：%s" % root)
        return 2
    stop_service(root, verbose=True)
    # 删除桌面快捷方式（仅删除带 marker 的、由本应用生成的）
    desktop = Path.home() / "Desktop"
    patterns = [APP_NAME + ".command", APP_NAME + ".bat", APP_NAME + ".sh"]
    for name in patterns:
        p = desktop / name
        try:
            if p.exists() and MARKER in p.read_text(encoding="utf-8", errors="replace"):
                p.unlink()
                log("已删除桌面入口：%s" % p)
        except OSError:
            pass
    if args.keep_data:
        for child in root.iterdir():
            if child.name == "data":
                continue
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        log("已移除程序文件，保留数据目录：%s" % (root / "data"))
    else:
        shutil.rmtree(root)
        log("已卸载并删除安装目录（含数据库连接、口令与缓存）：%s" % root)
    log("如浏览器仍开着页面，可直接关闭；如需重装，重新解压部署包并双击「一键安装并启动」。")
    return 0


# ----------------------------------------------------------------------------
# 入口
# ----------------------------------------------------------------------------
def build_parser(prog=None):
    ap = argparse.ArgumentParser(prog=prog, description="%s · 离线部署版安装与启停管理" % APP_NAME)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("install", help="在解压后的部署包目录运行：安装到本机并启动（离线）")
    p.add_argument("--install-dir", default="", help="安装目录（默认 %s）" % DEFAULT_INSTALL_DIR)
    p.add_argument("--port", type=int, default=None, help="看板监听端口（默认 8765）")
    p.add_argument("--no-browser", action="store_true", help="安装完成后不自动打开浏览器")
    p.add_argument("--no-start", action="store_true", help="只安装不启动")
    p.add_argument("--skip-db", action="store_true", help="跳过首次数据库连接引导")
    p.add_argument("--no-pause", action="store_true", help="结束时不等待回车（脚本/自动化用）")

    p = sub.add_parser("launch", help="启动（若未运行）并打开浏览器")
    p.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    p.add_argument("--no-pause", action="store_true", help="结束时不等待回车")

    p = sub.add_parser("start", help="启动看板服务（后台运行）")
    p.add_argument("--open", action="store_true", help="启动后打开浏览器")
    sub.add_parser("stop", help="停止看板服务")
    sub.add_parser("status", help="查看运行状态与配置概况")
    sub.add_parser("show-passcode", help="显示当前访问口令")

    p = sub.add_parser("set-passcode", help="修改访问口令（运行中会自动重启）")
    p.add_argument("value", nargs="?", default="", help="新口令（至少 4 位）")
    p.add_argument("--random", action="store_true", help="随机生成新口令")

    p = sub.add_parser("set-db", help="配置只读 MySQL 连接（不带参数时为交互输入）")
    p.add_argument("--host", default="", help="MySQL 主机/IP")
    p.add_argument("--port", type=int, default=3306, help="MySQL 端口（默认 3306）")
    p.add_argument("--user", default="", help="只读账号")
    p.add_argument("--password", default="", help="密码（建议留空由交互输入，避免留在命令历史中）")
    p.add_argument("--database", default="rz_health_inquiry", help="数据库名（默认 rz_health_inquiry）")
    p.add_argument("--no-test", action="store_true", help="跳过连接测试直接保存（仅排障/测试用）")
    p.add_argument("--no-pause", action="store_true", help="结束时不等待回车")

    p = sub.add_parser("port", help="修改看板监听端口（运行中会自动重启）")
    p.add_argument("value", type=int, help="新端口，如 8770")

    p = sub.add_parser("uninstall", help="卸载看板（停止服务并删除安装目录）")
    p.add_argument("--keep-data", action="store_true", help="保留 data 目录（数据库连接、口令与缓存）")
    return ap


def main(argv=None):
    _setup_console()
    in_bundle = bundle_root() is not None
    prog = "install.py" if in_bundle else "boardctl.py"
    ap = build_parser(prog)
    args = ap.parse_args(argv)
    cmd = args.cmd
    if not cmd:
        if in_bundle:
            log("在解压后的部署包目录运行：python install.py install")
            log("（或直接双击「一键安装并启动」）")
        else:
            ap.print_help()
        return 0
    if in_bundle:
        if cmd != "install":
            log("当前位于部署包目录：请先运行「一键安装并启动」（或 python install.py install）。")
            return 2
        return cmd_install(args)
    if cmd == "install":
        return cmd_install(args)
    root = installed_root()
    if cmd == "uninstall":
        if root is None:
            log("✗ 未找到已安装的看板。")
            return 2
        return cmd_uninstall(root, args)
    root = _need_installed() if root is None else root
    if root is None:
        return 2
    handlers = {
        "launch": cmd_launch,
        "start": cmd_start,
        "stop": cmd_stop,
        "status": cmd_status,
        "show-passcode": cmd_show_passcode,
        "set-passcode": cmd_set_passcode,
        "set-db": cmd_set_db,
        "port": cmd_port,
    }
    fn = handlers.get(cmd)
    if fn is None:
        ap.print_help()
        return 2
    return fn(root, args)


if __name__ == "__main__":
    sys.exit(main())
