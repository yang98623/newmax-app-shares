#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为「医生运营看板」准备后端运行环境（跨平台、离线、无需 pip 安装）。

背景：
- 后端 backend/server.py 只依赖 Python 标准库 + 应用内嵌的纯 Python 数据库驱动
  backend/vendor/pymysql，不需要联网 pip install；
- macOS（Apple Silicon）应用内自带可重定位运行时 backend/runtime/python，开箱即用；
- Windows / Linux，以及无法运行自带运行时的 macOS（如 Intel 芯片），只要系统里有
  Python 3.9+，执行一次本脚本即可在应用目录创建 backend/.venv 并完成校验。

用法（在应用根目录执行，任意 Python 3.9+ 均可）：
    python scripts/setup_runtime.py          # 准备并校验当前平台的运行环境
    python scripts/setup_runtime.py --check  # 只检查，不创建

完成后再在 NewMax 中重新打开「医生运营看板」，进入后填写只读 MySQL 连接即可。
"""
import argparse
import json
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
VENDOR = BACKEND / "vendor"
SERVER_PY = BACKEND / "server.py"
MANIFEST = ROOT / "newmax.app.json"

BUNDLED_DARWIN_REL = "backend/runtime/python/bin/python3.13"


def _platform_rel():
    """当前平台在 manifest 中对应的后端可执行相对路径。"""
    if os.name == "nt":
        return "backend/.venv/Scripts/python.exe"
    return "backend/.venv/bin/python"


def _manifest_key():
    if os.name == "nt":
        return "win32"
    if sys.platform == "darwin":
        return "darwin"
    return "linux"


def _bundled_runtime():
    """macOS 应用自带的运行时（存在则返回路径）。"""
    if os.environ.get("DOCTORBOARD_SETUP_SKIP_BUNDLED") == "1":  # 供测试/排障跳过自带运行时
        return None
    if sys.platform == "darwin":
        p = BACKEND / "runtime" / "python" / "bin" / "python3.13"
        if p.exists():
            return p
    return None


def _probe(py):
    """验证某个 Python 可执行文件能运行，并能加载内嵌 pymysql 与后端所需核心标准库。"""
    code = (
        "import sys; sys.path.insert(0, %r); "
        "import pymysql, ssl, json, gzip, threading, http.server, urllib.request, decimal; "
        "print(sys.version.split()[0])" % str(VENDOR)
    )
    try:
        r = subprocess.run([str(py), "-c", code], capture_output=True, text=True, timeout=20)
    except Exception as e:
        return False, str(e)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "无法执行").strip().splitlines()
        return False, (tail[-1] if tail else "无法执行")[:200]
    return True, r.stdout.strip()


def _ensure_manifest(relpath):
    """把 newmax.app.json 中当前平台的可执行路径设为 relpath（仅在需要时写回）。"""
    if not MANIFEST.exists():
        return False
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        svc = next(s for s in data.get("services", []) if s.get("id") == "api")
        exe = svc.setdefault("executable", {})
        key = _manifest_key()
        if exe.get(key) == relpath:
            return False
        exe[key] = relpath
        MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return True
    except Exception as e:
        print(f"提示：更新 newmax.app.json 失败（不影响运行）：{e}")
        return False


def main():
    ap = argparse.ArgumentParser(description="医生运营看板 · 后端运行环境准备")
    ap.add_argument("--check", action="store_true", help="只检查当前环境，不创建 venv")
    args = ap.parse_args()

    print("医生运营看板 · 后端运行环境准备")
    print(f"应用目录：{ROOT}")
    print(f"当前系统：{sys.platform} / Python {sys.version.split()[0]}")

    if not SERVER_PY.exists():
        print(f"错误：未找到后端脚本 {SERVER_PY}")
        return 2
    if not (VENDOR / "pymysql" / "__init__.py").exists():
        print(f"错误：未找到内嵌数据库驱动 {VENDOR / 'pymysql'}（应用源码不完整）")
        return 2

    # 1) macOS 自带运行时（Apple Silicon）
    bundled = _bundled_runtime()
    if bundled is not None:
        ok, info = _probe(bundled)
        if ok:
            changed = _ensure_manifest(BUNDLED_DARWIN_REL)
            print(f"✓ 应用自带运行时可用：{bundled}（Python {info}，内嵌 pymysql 可导入）")
            print("  当前平台无需额外操作；请在 NewMax 中打开「医生运营看板」。")
            if changed:
                print("  已同步 newmax.app.json 的可执行路径；如应用已打开，请重新打开。")
            return 0
        print(f"提示：应用自带的 macOS 运行时无法在本机执行（{info}）。")
        print("      这通常发生在 Intel 芯片的 Mac 上（自带运行时面向 Apple Silicon）；将改用本机 Python 创建 backend/.venv。")

    # 2) 已有 backend/.venv
    target_rel = _platform_rel()
    target = ROOT / target_rel
    if target.exists():
        ok, info = _probe(target)
        if ok:
            changed = _ensure_manifest(target_rel)
            print(f"✓ 后端运行环境已就绪：{target}（Python {info}，内嵌 pymysql 可导入）")
            print("  请在 NewMax 中打开「医生运营看板」。")
            if changed:
                print("  已同步 newmax.app.json 的可执行路径；如应用已打开，请重新打开。")
            return 0
        print(f"提示：已有 {target_rel} 无法运行（{info}），将重新创建 backend/.venv。")

    if args.check:
        print(f"✗ 尚未准备当前平台的运行环境（缺少可用的 {target_rel}）。")
        print("  请去掉 --check 后重新运行：python scripts/setup_runtime.py")
        return 1

    # 3) 用当前 Python 创建应用内 venv（不安装 pip 包，离线可用）
    print(f"正在创建 {target_rel} …")
    try:
        venv.EnvBuilder(with_pip=False, clear=True, symlinks=(os.name != "nt")).create(str(BACKEND / ".venv"))
    except Exception as e:
        print(f"✗ 创建 backend/.venv 失败：{e}")
        print("  请确认已安装 Python 3.9+，且对应用目录有写权限。")
        return 1
    if not target.exists():
        print(f"✗ 创建完成但未找到 {target_rel}，请检查当前 Python 的 venv 模块是否可用。")
        return 1
    ok, info = _probe(target)
    if not ok:
        print(f"✗ 新建的后端运行环境校验失败：{info}")
        return 1
    changed = _ensure_manifest(target_rel)
    print(f"✓ 已创建 {target_rel}（Python {info}，内嵌 pymysql 可导入）")
    if changed:
        print("  已把 newmax.app.json 的当前平台可执行路径指向 backend/.venv。")
    print("完成：请在 NewMax 中重新打开「医生运营看板」，进入后填写只读 MySQL 连接。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
