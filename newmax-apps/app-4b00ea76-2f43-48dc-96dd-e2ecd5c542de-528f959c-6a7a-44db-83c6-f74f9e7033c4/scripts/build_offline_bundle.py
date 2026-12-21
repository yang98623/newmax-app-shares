#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""构建「医生运营看板」离线一键部署包（全部使用本机已有文件，不访问任何网络）。

产物（默认写入 <应用目录>/dist/）：
- 医生运营看板-离线部署包-macOS-arm64.zip   含自带 Python 运行时：Apple Silicon Mac 双击即用，无需安装 Python；
- 医生运营看板-离线部署包-通用版.zip        不含运行时：Windows / Linux / Intel Mac 需本机已有 Python 3.9+（仍离线，
                                            由安装脚本用本机 Python 创建 backend/.venv 并使用内嵌 pymysql）；
- SHA256SUMS.txt、离线部署包说明.txt（分发与使用说明）。

包内绝不包含：数据库连接 config.json、业务缓存 cache_*.json.gz、访问口令 web_auth.json、连接/锁/日志文件、
本机 .venv、测试与开发文档。构建完成后会做安全扫描（见 check_archive_safety）。

用法（应用根目录）：
    python3 scripts/build_offline_bundle.py               # 构建两个包
    python3 scripts/build_offline_bundle.py --only mac     # 只构建 macOS arm64 包
    python3 scripts/build_offline_bundle.py --only universal
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import stat
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BUNDLE_DIR = "医生运营看板-离线部署包"
APP_VERSION = "0.1.0"

APP_SINGLE_FILES = [
    "backend/server.py",
    "src/index.html",
    "src/styles.css",
    "src/app.js",
    "scripts/setup_runtime.py",
    "newmax.app.json",
]
APP_TREES = [
    ("backend/vendor/pymysql", False),   # (相对路径, 是否仅 macOS 包)
]
RUNTIME_TREE = "backend/runtime/python"

# 不应进入分发包的文件/目录名（双重保险：白名单收集后再扫描）
FORBIDDEN_DIR_PARTS = {"__pycache__", ".venv", "venv", ".git", ".scratch", "tests", "dist", "node_modules"}
FORBIDDEN_NAMES = {
    "config.json", "cache_efficiency.json.gz", "cache_cost.json.gz", "web_auth.json",
    "connection.json", "web_connection.json", "service.lock", "service_web.lock",
    "server.log", "board.json", ".DS_Store",
}
FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".log", ".lock")
TEXT_SUFFIXES = (".py", ".js", ".html", ".css", ".json", ".txt", ".md", ".command", ".bat", ".sh")

MAC_ZIP_NAME = "医生运营看板-离线部署包-macOS-arm64.zip"
UNIVERSAL_ZIP_NAME = "医生运营看板-离线部署包-通用版.zip"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _is_excluded(name: str, path: Path) -> bool:
    parts = set(path.parts)
    if parts & FORBIDDEN_DIR_PARTS:
        return True
    if name in FORBIDDEN_NAMES or name.startswith(".") and name != ".gitignore":
        return True
    return name.endswith(FORBIDDEN_SUFFIXES)


def install_command_script() -> str:
    return """#!/bin/bash
# 医生运营看板 · 离线一键部署启动器（仅在本机运行，不联网下载任何东西）
# 首次使用：双击本文件。若系统提示“无法打开”，请右键 → 打开。
cd "$(dirname "$0")" || exit 1
RUNTIME="app/backend/runtime/python/bin/python3.13"
if [ -x "$RUNTIME" ] && "$RUNTIME" -c "import sys" >/dev/null 2>&1; then
  exec "$RUNTIME" install.py install "$@"
fi
for py in python3 python; do
  if command -v "$py" >/dev/null 2>&1 && "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1; then
    exec "$py" install.py install "$@"
  fi
done
echo "未找到可用的 Python 3.9+。"
echo "本安装包为通用版（Windows / Linux / Intel Mac 适用）：请先在本机安装 Python 3.9+ 后重新双击本文件。"
echo "Apple Silicon 的 Mac 请改用 macOS 版安装包（自带运行时，无需安装 Python）。"
echo
read -r -p "按回车键关闭本窗口..." _
exit 1
"""


def install_bat_script() -> str:
    return (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal\r\n"
        "cd /d \"%~dp0\"\r\n"
        "rem 医生运营看板 · 离线一键部署启动器（仅在本机运行，不联网下载任何东西）\r\n"
        "set \"PY=\"\r\n"
        "where py >nul 2>nul && set \"PY=py -3\"\r\n"
        "if not defined PY ( where python >nul 2>nul && set \"PY=python\" )\r\n"
        "if not defined PY ( where python3 >nul 2>nul && set \"PY=python3\" )\r\n"
        "if not defined PY (\r\n"
        "  echo 未找到 Python 3.9+。请先在本机安装 Python 3.9+（安装时勾选 Add Python to PATH），再重新双击本文件。\r\n"
        "  echo.\r\n"
        "  pause\r\n"
        "  exit /b 1\r\n"
        ")\r\n"
        "%PY% -c \"import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)\" >nul 2>nul\r\n"
        "if errorlevel 1 (\r\n"
        "  echo 本机 Python 版本低于 3.9，请安装 Python 3.9+ 后重试。\r\n"
        "  echo.\r\n"
        "  pause\r\n"
        "  exit /b 1\r\n"
        ")\r\n"
        "%PY% install.py install %*\r\n"
        "if errorlevel 1 pause\r\n"
    )


def usage_text(kind: str) -> str:
    mac = kind == "mac-arm64"
    lines = [
        "医生运营看板 · 离线一键部署包（%s）" % ("macOS Apple Silicon 版" if mac else "通用版"),
        "=" * 56,
        "",
        "【重要】本文件仅限公司内部分发：请用 U 盘、公司内网共享盘或局域网拷贝传递，",
        "         不要上传到公网（包括公网网盘、公开代码仓库、外部聊天工具等）。",
        "         安装、运行全程不需要联网（只在看板里查询公司内网的只读 MySQL）。",
        "",
        "一、这个包是什么",
        "  把「医生运营看板」以局域网网站的方式一次性安装到当前电脑：安装完成后，",
        "  看板服务在后台运行，你和其他同事用浏览器（电脑/手机均可）访问：",
        "    本机：    http://127.0.0.1:8765/",
        "    同事：    http://<这台电脑的局域网IP>:8765/",
        "  首次进入需要输入访问口令（安装时自动生成，每个安装互不相同）。",
        "",
        "二、安装前准备",
    ]
    if mac:
        lines += [
            "  · 适用：Apple Silicon（M1/M2/M3/M4 等）芯片的 Mac，macOS 13 及以上；",
            "    自带 Python 运行时，无需安装 Python，无需联网。",
            "  · 先退出部署包所在目录的只读位置：把压缩包解压到桌面或“下载”等可写目录再双击。",
        ]
    else:
        lines += [
            "  · 适用：Windows 10/11、Linux、Intel 芯片的 Mac；",
            "  · 需要本机已安装 Python 3.9 或更高版本（Windows 安装 Python 时请勾选 Add Python to PATH）；",
            "    不需要 pip install、不需要联网——安装脚本会用本机 Python 离线创建运行环境，",
            "    并使用安装包内已内嵌的数据库驱动 pymysql。",
            "  · 先退出部署包所在目录的只读位置：把压缩包解压到桌面或“下载”等可写目录再双击。",
        ]
    lines += [
        "",
        "三、安装（一键，约 10–30 秒）",
        "  macOS：解压后双击「一键安装并启动.command」；",
        "        若系统提示“无法打开，因为来自身份不明的开发者”：右键点击该文件 → 选择「打开」→ 再点「打开」。",
        "        若仍被拦截：打开「终端」，cd 到解压后的目录，执行：",
        "            xattr -dr com.apple.quarantine . && ./一键安装并启动.command",
        "  Windows：解压后双击「一键安装并启动.bat」；",
        "        若弹出“Windows 已保护你的电脑”（SmartScreen）：点「更多信息」→「仍要运行」。",
        "  安装过程中会问你是否现在配置只读 MySQL 连接（rz_health_inquiry）：",
        "    · 输入数据库主机、端口、只读账号、密码与库名（默认 rz_health_inquiry），脚本会测试连接并保存；",
        "    · 密码输入时不显示，只保存在本机安装目录的 data/config.json（仅本机可读），不会发给浏览器；",
        "    · 也可以先跳过，稍后运行安装目录里的「配置数据库」脚本再配置。",
        "  安装完成后：",
        "    · 浏览器会自动打开看板；安装目录里会生成「启动看板」「停止看板」「配置数据库」脚本；",
        "    · 桌面会生成「医生运营看板」快捷入口，以后双击即可启动并打开浏览器。",
        "    · 安装位置：本机用户目录下的 .doctor-ops-board 文件夹（Windows 为 C:\\Users\\<你>\\.doctor-ops-board）；",
        "      数据（数据库连接、访问口令、缓存）在该目录的 data 子目录，卸载时会删除。",
        "",
        "四、日常使用",
        "  · 启动并打开看板：双击桌面「医生运营看板」（或安装目录的「启动看板」）；",
        "  · 停止看板服务：运行安装目录的「停止看板」；",
        "  · 查看或修改访问口令：安装目录执行 boardctl.py show-passcode / set-passcode --random；",
        "  · 修改数据库连接：运行「配置数据库」；",
        "  · 修改端口：boardctl.py port 8770（默认 8765）；",
        "  · 卸载：boardctl.py uninstall（会停止服务并删除安装目录与数据）。",
        "  命令里的 python 请使用安装时所用的解释器（macOS 版在安装目录：",
        "  app/backend/runtime/python/bin/python3.13；Windows/Linux：app/backend/.venv 下的 Python）。",
        "",
        "五、给同事使用",
        "  · 同事必须与你（运行看板的电脑）在同一个公司局域网/Wi-Fi 下，用浏览器打开：",
        "        http://<这台电脑的局域网IP>:8765/",
        "    安装完成时会显示该地址；之后可用 boardctl.py status 重新查看。",
        "  · 访问口令首次进入输一次（不区分大小写，横线可省略），12 小时内免重复输入；服务重启后需重输。",
        "  · 看板服务在运行看板的电脑上，电脑关机、休眠或换到别的网络后同事无法访问；重新启动看板即可。",
        "  · 仅限可信局域网使用：HTTP 明文、未启用 HTTPS，访问口令是唯一门禁；",
        "    请不要把端口映射到公网或使用公网穿透。",
        "  · 看板里的数据来自只读 MySQL，看板只做 SELECT 查询，不会写库。",
        "",
        "六、常见问题",
        "  · 提示端口 8765 被占用：执行 boardctl.py port 8770 换端口后重试；",
        "  · 打不开页面：先在运行看板的电脑上确认「启动看板」显示“已启动”，再检查两台设备是否在同一网段；",
        "  · macOS 首次启动可能弹出“是否允许 Python 接受传入连接”，请选择「允许」；",
        "  · Windows 首次启动可能弹出“Windows 防火墙已阻止部分功能”，请勾选专用网络并选择「允许访问」；",
        "  · 浏览器里显示“尚未配置数据库连接”：运行安装目录里的「配置数据库」脚本，完成后「停止看板」→「启动看板」；",
        "  · 安装包内 app 目录是一份完整的应用源码，也可以交给同样使用 NewMax 的同事导入使用（可选）。",
        "",
        "七、升级",
        "  收到新版离线部署包后，解压并再次双击「一键安装并启动」即可：程序文件会更新，",
        "  数据库连接、访问口令与缓存（data 目录）会保留。",
        "",
    ]
    return "\n".join(lines)


def _collect_entries(kind: str):
    """返回 [(zip 内路径, 来源文件路径或 None, bytes 或 None, 是否可执行)]。"""
    with_runtime = kind == "mac-arm64"
    entries = []
    for rel in APP_SINGLE_FILES:
        p = ROOT / rel
        if not p.is_file():
            raise SystemExit("缺少必要文件：%s" % p)
        entries.append(("%s/app/%s" % (BUNDLE_DIR, rel), p, None, False))
    for tree_rel, _mac_only in APP_TREES:
        base = ROOT / tree_rel
        if not base.is_dir():
            raise SystemExit("缺少必要目录：%s" % base)
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            if _is_excluded(path.name, path.relative_to(ROOT)):
                continue
            entries.append(("%s/app/%s" % (BUNDLE_DIR, rel), path, None, False))
    if with_runtime:
        base = ROOT / RUNTIME_TREE
        if not base.is_dir():
            raise SystemExit("缺少 macOS 自带运行时目录：%s" % base)
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                raise SystemExit("运行时目录不允许包含符号链接：%s" % path)
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if _is_excluded(path.name, rel):
                continue
            executable = bool(path.stat().st_mode & stat.S_IXUSR) and (path.suffix == "" or path.name.endswith(".dylib") or "/bin/" in "/" + rel.as_posix())
            entries.append(("%s/app/%s" % (BUNDLE_DIR, rel.as_posix()), path, None, executable))
    # 安装器（与 scripts/boardctl.py 同一份代码）与启动器、说明
    ctl = ROOT / "scripts" / "boardctl.py"
    if not ctl.is_file():
        raise SystemExit("缺少安装器：%s" % ctl)
    entries.append(("%s/install.py" % BUNDLE_DIR, ctl, None, True))
    now = time.time()
    entries.append(("%s/一键安装并启动.command" % BUNDLE_DIR, None, install_command_script().encode("utf-8"), True))
    entries.append(("%s/一键安装并启动.bat" % BUNDLE_DIR, None, install_bat_script().encode("utf-8"), False))
    entries.append(("%s/使用说明.txt" % BUNDLE_DIR, None, usage_text(kind).encode("utf-8"), False))
    return entries


def _write_zip(zip_path: Path, entries):
    tmp = zip_path.with_suffix(zip_path.suffix + ".tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for arcname, src, data, executable in entries:
            st = os.stat(src) if src is not None else None
            mtime = time.localtime(st.st_mtime if st is not None else time.time())[:6]
            zi = zipfile.ZipInfo(arcname, date_time=mtime)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.create_system = 3  # Unix，便于保留可执行位
            mode = 0o755 if executable else 0o644
            zi.external_attr = (stat.S_IFREG | mode) << 16
            with zf.open(zi, "w") as out:
                if src is not None:
                    with open(src, "rb") as f:
                        while True:
                            chunk = f.read(1 << 20)
                            if not chunk:
                                break
                            out.write(chunk)
                else:
                    out.write(data)
    os.replace(tmp, zip_path)


def check_archive_safety(zip_path: Path, data_dir: Path | None = None):
    """检查分发包内容：不得含凭据/缓存/口令/本机数据路径，且不允许符号链接。返回问题列表（空列表为通过）。"""
    problems = []
    secrets_host = []
    secrets_password = []
    cfg_path = None
    if data_dir is not None:
        cfg_path = Path(data_dir) / "config.json"
    else:
        # 若本机存在 NewMax 应用数据目录，用其 config.json 中的真实值做泄漏检查（不输出这些值）
        cand = Path.home() / ".newmax" / "app-data" / "app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de" / "config.json"
        if cand.exists():
            cfg_path = cand
    if cfg_path is not None and cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            host = str(cfg.get("host") or "").strip()
            if len(host) >= 7 and host not in ("localhost", "127.0.0.1", "::1"):
                secrets_host.append(host.encode("utf-8"))
            pw = str(cfg.get("password") or "")
            if len(pw) >= 6:
                secrets_password.append(pw.encode("utf-8"))
        except Exception:
            pass
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        if not names:
            problems.append("压缩包为空")
        for info in zf.infolist():
            arc = info.filename
            parts = [p for p in arc.split("/") if p]
            mode = (info.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                problems.append("压缩包含符号链接：%s" % arc)
            for part in parts:
                if part in FORBIDDEN_DIR_PARTS:
                    problems.append("包含禁止目录：%s" % arc)
            name = parts[-1] if parts else arc
            if name in FORBIDDEN_NAMES or name.endswith(FORBIDDEN_SUFFIXES):
                problems.append("包含禁止文件：%s" % arc)
            if arc.endswith("/"):
                continue
            if arc.lower().endswith(TEXT_SUFFIXES) and info.file_size <= 2_000_000:
                raw = zf.read(info)
                text = raw.decode("utf-8", "replace")
                if "app-data/app-4b00ea76" in text or "app-data\\app-4b00ea76" in text:
                    problems.append("包含本机数据目录路径：%s" % arc)
                # 标准库/第三方驱动里可能偶然出现常见数字；真实秘密只对照本应用自身文件
                is_self_text = (any(m in arc for m in ("/app/newmax.app.json", "/app/backend/server.py",
                                                       "/app/src/", "/app/scripts/", "/install.py",
                                                       "使用说明.txt", "一键安装并启动"))
                                and "/backend/runtime/" not in arc and "/backend/vendor/" not in arc)
                if any(sec in raw for sec in secrets_host):
                    problems.append("疑似包含本机数据库主机地址：%s" % arc)
                if is_self_text and any(sec in raw for sec in secrets_password):
                    problems.append("疑似包含本机数据库密码：%s" % arc)
    return sorted(set(problems))


def _bundle_has_runtime(zip_path: Path) -> bool:
    with zipfile.ZipFile(zip_path) as zf:
        return ("%s/app/%s/bin/python3.13" % (BUNDLE_DIR, RUNTIME_TREE)) in zf.namelist()


def build(kind: str, out_dir: Path | None = None, check_only_data_dir: Path | None = None):
    out_dir = Path(out_dir) if out_dir else DIST
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_name = MAC_ZIP_NAME if kind == "mac-arm64" else UNIVERSAL_ZIP_NAME
    zip_path = out_dir / zip_name
    entries = _collect_entries(kind)
    _write_zip(zip_path, entries)
    problems = check_archive_safety(zip_path, data_dir=check_only_data_dir)
    if problems:
        try:
            zip_path.unlink()
        except OSError:
            pass
        raise SystemExit("分发包安全检查未通过：\n  - " + "\n  - ".join(problems))
    if kind == "mac-arm64":
        if not _bundle_has_runtime(zip_path):
            raise SystemExit("macOS 包缺少自带运行时")
    return zip_path


def readme_text(items):
    lines = [
        "医生运营看板 · 离线部署包说明",
        "=" * 40,
        "",
        "【分发范围】以下安装包仅限公司内部使用，请通过 U 盘、公司内网共享盘或局域网拷贝传递；",
        "            不要上传到公网（包括公网网盘、公开代码仓库、外部聊天工具等）。",
        "            安装与运行全程不需要访问公网；包内不包含你的数据库账号密码、访问口令或业务数据缓存。",
        "",
        "安装包：",
    ]
    for name, size, sha in items:
        lines += [
            "  · %s" % name,
            "      大小：%.1f MB    校验：%s" % (size / 1048576.0, sha),
        ]
    lines += [
        "",
        "选择哪个包：",
        "  · Apple Silicon（M 系列芯片）Mac → 医生运营看板-离线部署包-macOS-arm64.zip（双击即用，无需安装 Python）",
        "  · Windows / Linux / Intel Mac     → 医生运营看板-离线部署包-通用版.zip（需本机已有 Python 3.9+，无需联网）",
        "",
        "使用：解压后双击「一键安装并启动」(.command / .bat)，按提示填写只读 MySQL 连接，",
        "      完成后浏览器自动打开；同一局域网的同事访问显示的局域网地址并输入访问口令即可。",
        "      详细步骤、常见问题、升级与卸载见每个包内的「使用说明.txt」。",
        "",
        "校验方法：",
        "  macOS/Linux：  shasum -a 256 <文件名>",
        "  Windows：      certutil -hashfile <文件名> SHA256",
        "",
        "注意：",
        "  · 看板为 HTTP 明文访问 + 访问口令，仅限可信局域网；不要做端口映射/公网穿透。",
        "  · 安装包内不含数据库凭据、访问口令与缓存；每台电脑安装后会自动生成各自的口令。",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="构建医生运营看板离线一键部署包（不联网）")
    ap.add_argument("--out", default=str(DIST), help="输出目录（默认 %(default)s）")
    ap.add_argument("--only", choices=["mac", "universal"], default=None, help="只构建其中一个包")
    args = ap.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    out_dir = Path(os.path.abspath(os.path.expanduser(args.out)))
    kinds = ["mac-arm64", "universal"] if args.only is None else (["mac-arm64"] if args.only == "mac" else ["universal"])
    built = []
    for kind in kinds:
        t0 = time.time()
        p = build(kind, out_dir)
        size = p.stat().st_size
        built.append((p.name, size, _sha256(p)))
        print("✓ 已生成 %s（%.1f MB，耗时 %.1fs）" % (p, size / 1048576.0, time.time() - t0))
        print("  SHA256 %s" % built[-1][2])
    # 若两个包都在输出目录中，则重写校验文件与说明
    existing = []
    for name in (MAC_ZIP_NAME, UNIVERSAL_ZIP_NAME):
        q = out_dir / name
        if q.exists():
            existing.append((name, q.stat().st_size, _sha256(q)))
    if existing:
        (out_dir / "SHA256SUMS.txt").write_text(
            "".join("%s  %s\n" % (sha, name) for name, _s, sha in existing), encoding="utf-8")
        (out_dir / "离线部署包说明.txt").write_text(readme_text(existing), encoding="utf-8")
        print("✓ 已更新校验文件与说明：%s、%s" % (out_dir / "SHA256SUMS.txt", out_dir / "离线部署包说明.txt"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
