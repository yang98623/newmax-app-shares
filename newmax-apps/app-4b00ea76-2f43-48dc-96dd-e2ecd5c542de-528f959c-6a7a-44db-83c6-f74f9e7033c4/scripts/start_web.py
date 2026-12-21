#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""以「局域网 Web 模式」启动医生运营看板（可选功能，不影响 NewMax 应用窗口）。

用法（应用根目录；macOS 用自带运行时 backend/runtime/python/bin/python3，或系统 python3）：
    python3 scripts/start_web.py                 # 默认监听 0.0.0.0:8765
    python3 scripts/start_web.py --port 8770
    python3 scripts/start_web.py --show-passcode # 查看访问口令
    python3 scripts/start_web.py --set-passcode ABCD-EFGH
    python3 scripts/start_web.py --stop          # 停止局域网服务

工作方式：
- 网页与 API 由 backend/server.py --web 同源提供，同事在浏览器打开 http://<本机局域网IP>:8765/ 即可。
- 首次运行把 NewMax 数据目录里的 config.json（数据库只读连接）与现有缓存复制到 <dataDir>/web/ 作为独立
  运行目录；之后 NewMax 窗口与局域网网站各自使用自己的缓存与连接配置，互不干扰、可同时运行。
- 访问口令保存在 <dataDir>/web/web_auth.json（0600）；首次运行自动生成并打印，可用 --show-passcode 再次查看。
- 仅限可信局域网使用：HTTP 明文、未启用 HTTPS；数据库账号与密码只保存在服务端，不会下发到浏览器。
"""
import argparse
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
import server  # noqa: E402

DEFAULT_APP_DATA = os.path.expanduser("~/.newmax/app-data/app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de")


def main():
    ap = argparse.ArgumentParser(description="医生运营看板 · 局域网 Web 模式启动器")
    ap.add_argument("--data-dir", default=DEFAULT_APP_DATA, help="NewMax 应用数据目录（默认 %(default)s）")
    ap.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0，即同网段可访问）")
    ap.add_argument("--port", type=int, default=server.WEB_DEFAULT_PORT, help="监听端口（默认 %(default)s）")
    ap.add_argument("--set-passcode", default="", help="设置/重置访问口令后退出（重启服务后生效）")
    ap.add_argument("--show-passcode", action="store_true", help="显示当前访问口令后退出")
    ap.add_argument("--stop", action="store_true", help="停止正在运行的局域网服务")
    args = ap.parse_args()
    if not (1 <= args.port <= 65535):
        print("端口不合法：应为 1–65535")
        return 2

    app_data = Path(os.path.abspath(os.path.expanduser(args.data_dir)))
    web_dir = app_data / "web"
    web_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(web_dir, 0o700)
    except OSError:
        pass
    auth_path = web_dir / "web_auth.json"

    def log(msg):
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    if args.stop:
        if not (web_dir / "web_connection.json").exists():
            log("局域网服务未在运行（未找到 web_connection.json）")
            return 0
        return server.do_stop(str(web_dir), log, web=True)

    auth = server.read_json(str(auth_path)) or {}
    if args.set_passcode:
        pc = args.set_passcode.strip()
        if len(pc) < 4:
            print("口令至少 4 位")
            return 2
        server.write_json_atomic(str(auth_path), {"passcode": pc, "updatedAt": int(time.time())}, 0o600)
        print("访问口令已更新（若服务正在运行，请先 --stop 再重新启动）")
        return 0
    if args.show_passcode:
        if not auth.get("passcode"):
            print("尚未生成访问口令：首次运行 scripts/start_web.py 时自动生成")
            return 1
        print(auth["passcode"])
        return 0

    # 首次运行：继承 NewMax 窗口数据目录中的数据库连接与现有缓存（不覆盖已有文件）
    inherited = []
    for name in ("config.json", "cache_efficiency.json.gz", "cache_cost.json.gz"):
        src = app_data / name
        dst = web_dir / name
        if src.exists() and not dst.exists():
            shutil.copy2(src, dst)
            if name == "config.json":
                try:
                    os.chmod(dst, 0o600)
                except OSError:
                    pass
            inherited.append(name)
    if inherited:
        log("已复制到 Web 运行目录：" + "、".join(inherited))

    if not auth.get("passcode"):
        pc = server.generate_passcode()
        server.write_json_atomic(str(auth_path), {"passcode": pc, "updatedAt": int(time.time())}, 0o600)
        auth = {"passcode": pc}
    passcode = auth["passcode"]

    lan = server.lan_ipv4()
    print("", flush=True)
    print("=" * 60, flush=True)
    print("  医生运营看板 · 局域网 Web 模式", flush=True)
    print(f"  本机访问：   http://127.0.0.1:{args.port}/", flush=True)
    if lan and args.host in ("0.0.0.0", "::"):
        print(f"  局域网访问： http://{lan}:{args.port}/   （同事用这个地址）", flush=True)
    print(f"  访问口令：   {passcode}", flush=True)
    print(f"  运行目录：   {web_dir}", flush=True)
    print("  停止服务：   Ctrl+C，或另开终端执行 scripts/start_web.py --stop", flush=True)
    print("  注意：仅限可信局域网访问（HTTP 明文未加密）；电脑睡眠/关机或本窗口关闭后服务不可用。", flush=True)
    print("=" * 60, flush=True)
    print("", flush=True)

    if not (web_dir / "config.json").exists():
        log("提示：Web 运行目录没有 config.json —— 请先在 NewMax 应用窗口完成「连接设置」，或在窗口数据目录放置 config.json 后重新运行")

    argv = [sys.executable, str(ROOT / "backend" / "server.py"), "--web",
            "--host", args.host, "--port", str(args.port), "--data-dir", str(web_dir)]
    if os.name == "nt":
        # Windows 没有 execv 语义：以子进程运行并透传退出码
        import subprocess
        sys.exit(subprocess.call(argv))
    os.execv(sys.executable, argv)


if __name__ == "__main__":
    sys.exit(main())
