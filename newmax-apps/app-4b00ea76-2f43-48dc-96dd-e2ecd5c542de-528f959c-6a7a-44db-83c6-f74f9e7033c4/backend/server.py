#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""医生运营看板 · 本地只读数据服务。

- 由 NewMax 宿主按 manifest.services 启动：python server.py --data-dir <appData>（仅监听 127.0.0.1 随机端口）
- 只读连接业务库 MySQL（rz_health_inquiry / rz_health_order 等），连接信息由用户在应用内填写，保存于 <appData>/config.json
- 在 <appData> 原子发布 connection.json（{appId,pid,baseUrl,token}，0600）
- 所有 /api/* 与 /health 需 Authorization: Bearer <token>
- 聚合结果缓存到 <appData>/cache_*.json.gz（TTL 3 小时，可 refresh=1 强制刷新）
- 可选局域网 Web 模式（--web，由 scripts/start_web.py 或窗口「局域网」开关启动）：监听 0.0.0.0:8765，同源托管 src/ 静态页面，
  经访问口令换取 HttpOnly 会话 Cookie 后访问 /api/*；该模式下禁止修改数据库连接；不发布 NewMax connection.json
- 可移植：仅依赖 Python 标准库 + 应用内嵌的纯 Python 驱动 backend/vendor/pymysql（无需 pip / 联网安装）；
  macOS 应用内自带可重定位运行时 backend/runtime/python，Windows/Linux 用 scripts/setup_runtime.py 生成 backend/.venv。
"""

import argparse
import calendar
import datetime
import errno
import gzip
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    import fcntl  # POSIX 单例文件锁；Windows 没有 fcntl，改用 msvcrt.locking
except ImportError:  # pragma: no cover - Windows
    fcntl = None

# 数据库驱动：优先常规导入（.venv / 系统 site-packages），否则使用应用内嵌的纯 Python pymysql
# （backend/vendor/pymysql），分享到其他机器后无需 pip install 即可运行。
try:
    import pymysql
except ImportError:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
    try:
        import pymysql
    except ImportError as _pymysql_err:  # pragma: no cover
        raise SystemExit(
            "缺少数据库驱动 pymysql：请确认 backend/vendor/pymysql 存在；"
            "Windows / Linux 可先执行 python scripts/setup_runtime.py 准备运行环境（" + str(_pymysql_err) + "）")

APP_ID_FALLBACK = "app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de"
CACHE_TTL = 10800.0          # 秒
EFFICIENCY_DAYS = 78       # 问诊缓存覆盖最近天数（含今天）
COST_DIM_LIMIT = None
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MONTH_RE = re.compile(r"^\d{6}$")
# business_operations 每日约 10:45 更新到 T-1：效率缓存若在上次日更切点之前拉取，视为过期并自动重拉
DATA_UPDATE_CUTOFF = (10, 45)
# 运营抓手 / 医生榜视角阈值（2026-12 基于近 7 天 / 近 30 天数据分布确定；后端统一提供，前端读取 thresholds）
THRESHOLDS = {
    "minDoctorN": 10,        # 医生单量门槛（本期与上期均 ≥10）
    "lowRxPp": 5.0,          # 开方率低于整体 5 个百分点以上
    "slowDurFactor": 1.5,    # 平均问诊时长 ≥ 整体的 1.5 倍
    "slipPp": 8.0,           # 开方率较同期下滑 ≥ 8 个百分点
    "abnormalMin": 3,        # 超时未接诊 ≥ 3 单才输出抓手
    "volumeDropPct": 15.0,   # 总单量较同期下降 ≥ 15% 才提示
}
# 数据源（2026-12-21 变更）：原 bi_analysis 聚合表不再可用，改为直接连接业务生产库
# （rz_health_inquiry / rz_health_order / rz_ih_hospital 等）在构建缓存时实时计算。
# 连接配置仍由用户在应用内填写并保存在 <appData>/config.json；database 仅作为连接默认库（SQL 使用全限定库名）。
DEFAULT_DATABASE = "rz_health_inquiry"
# 接诊效率口径 v3（2026-12-21 业务库重算）：
# - 问诊模式三类：先医后药 / 便捷用药 / 组合（原始 consultation_mode 数值归一，见 CONSULT_MODE_NAMES）
# - 互联网医院：agency + SaaS 租户（sys_tenant）归一，仅保留桃子、睿择、一线（固生堂及其他排除）
# - 排除测试渠道（channel_name 含「测试」）
EFF_SCHEMA = 3
# 成本率（业务库订单/明细重算）缓存结构版本：业务库口径相对旧 rzorder_v2 不兼容，递增至 2，旧缓存自动丢弃。
COST_SCHEMA = 2
MODE_ORDER = ["先医后药", "便捷用药", "组合"]
MODE_MAP = {
    "问诊购药": "先医后药",
    "便捷购药": "便捷用药",
    "商城购药": "便捷用药",   # 非人工问诊的即时购药，与便捷购药指标一致（秒接类）
    "组合购药": "组合",
}
# 业务库 inquiry.consultation_mode → 三类（1 问诊购药 / 2 带药问诊 → 先医后药；3 便捷购药 / 5 商城购药 → 便捷用药；4 组合购药 → 组合；0/其他不计入）
CONSULT_MODE_NAMES = {1: "先医后药", 2: "先医后药", 3: "便捷用药", 4: "组合", 5: "便捷用药"}
# 业务库 inquiry.agency 与 SaaS 租户归一后的互联网医院（旧口径：仅保留桃子、睿择、一线；固生堂排除）
AGENCY_HOSPITAL = {1: "桃子", 2: "莲藕", 3: "固生堂", 4: "睿择"}
EFF_HOSPITALS = ("桃子", "睿择", "一线")
# 业务库 orders.order_type → 展示名（主要类型沿用旧看板叫法，13+ 新增类型保留数值编号）
ORDER_TYPE_NAMES = {
    1: "先医后药", 2: "便捷用药", 3: "组合商品", 4: "批量下单", 5: "开放平台",
    6: "线下支付", 7: "器械下单", 8: "护具下单", 9: "手工出单", 10: "选药问诊",
    11: "急症用药", 12: "新福利商城", 13: "订单类型13", 14: "订单类型14",
    15: "订单类型15", 17: "订单类型17", 19: "订单类型19",
}
# 业务库 formulary_goods.risk_label → 风险类型
RISK_LABELS = {0: "非风险品", 1: "一级风险品", 2: "二级风险品"}
# 成本率缓存覆盖最近自然月数（含当月），控制业务库重算耗时
COST_MONTHS_KEEP = 6
COST_ORDER_FALLBACK = ["先医后药", "组合商品", "便捷用药", "新福利商城", "选药问诊", "商城魔方"]

# 局域网 Web 模式（--web）：仅可信局域网使用；静态页面只允许以下白名单路径，避免任意文件读取
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
WEB_DEFAULT_PORT = 8765
WEB_SESSION_TTL = 12 * 3600           # 浏览器会话有效期（秒），活动时续期；服务重启后失效需重新输入口令
WEB_SESSION_COOKIE = "docboard_sid"
PASSCODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
WEB_STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def norm_hospital(raw):
    """互联网医院归一：桃子 / 睿择 / 一线（含 SaaS 后缀写法）；固生堂和其他机构返回 None（不计入）。"""
    s = (raw or "").strip()
    if not s:
        return None
    if "桃子" in s:
        return "桃子"
    if "睿择" in s:
        return "睿择"
    if "一线" in s:
        return "一线"
    return None


def norm_mode(raw):
    """问诊模式归一为三类；'其他' 等未归类值返回 None（不计入）。"""
    return MODE_MAP.get((raw or "").strip())


def norm_consult_mode(raw):
    """业务库 consultation_mode 数值归一三类；未归类返回 None（不计入）。"""
    try:
        return CONSULT_MODE_NAMES.get(int(raw))
    except (TypeError, ValueError):
        return None


def hospital_name_of(agency, tenant, tenant_map=None):
    """业务库问诊机构归一：agency=1 桃子 / 3 固生堂 / 4 睿择；agency=5 按 SaaS 租户 sys_tenant 归一。"""
    try:
        a = int(agency)
    except (TypeError, ValueError):
        a = -1
    if a == 5:
        v = (tenant_map or {}).get(str(tenant or "").strip())
        return v or "其他"
    return AGENCY_HOSPITAL.get(a, "其他")


def tenant_hospital(short_name, name):
    """由 SaaS 租户简称/名称识别互联网医院；识别不到（含测试医院）返回 None。"""
    s = "%s %s" % (short_name or "", name or "")
    if "固生堂" in s:
        return "固生堂"
    if "桃子" in s:
        return "桃子"
    if "睿择" in s:
        return "睿择"
    if "一线" in s:
        return "一线"
    return None


def order_type_name(raw):
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return "未分类"
    return ORDER_TYPE_NAMES.get(v, "订单类型%d" % v)


def month_bounds(month):
    """YYYYMM → [月初, 次月初) ISO 日期字符串。"""
    y, m = int(month) // 100, int(month) % 100
    start = datetime.date(y, m, 1)
    if m == 12:
        end = datetime.date(y + 1, 1, 1)
    else:
        end = datetime.date(y, m + 1, 1)
    return start.isoformat(), end.isoformat()


def recent_months(n, today=None):
    """最近 n 个自然月（含当月），升序 YYYYMM。"""
    today = today or datetime.date.today()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append(y * 100 + m)
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    return sorted(out)


def load_tenant_map(cfg):
    """SaaS 租户 id → 归一医院名（桃子/睿择/一线/固生堂），无法识别为 None。"""
    conn = db_connect(cfg)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, COALESCE(short_name, ''), COALESCE(name, '') FROM rz_ih_hospital.sys_tenant")
            return {str(r[0]): tenant_hospital(r[1], r[2]) for r in cur.fetchall() if r and r[0] is not None}
    finally:
        conn.close()


def load_risk_map(cfg):
    """商品编码 → 风险类型（formulary_goods.risk_label 取最大值）。"""
    conn = db_connect(cfg)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT goods_no, MAX(risk_label) FROM rz_health_goods.formulary_goods "
                "WHERE goods_no IS NOT NULL AND goods_no <> '' GROUP BY goods_no")
            out = {}
            for g, r in cur.fetchall():
                if r is None:
                    continue
                try:
                    out[str(g)] = RISK_LABELS.get(int(r), "未知")
                except (TypeError, ValueError):
                    continue
            return out
    finally:
        conn.close()


# ----------------------------------------------------------------------------
# 小工具
# ----------------------------------------------------------------------------
def generate_passcode():
    """生成 8 位易读访问口令（XXXX-XXXX，去掉 0/O/1/I/L 等易混字符）。"""
    raw = "".join(secrets.choice(PASSCODE_ALPHABET) for _ in range(8))
    return raw[:4] + "-" + raw[4:]


def norm_passcode(value):
    """口令归一：全角转半角、去掉空白与连字符/下划线、统一大写。

    便于同事在手机或中文输入法下输入（大小写、全角、是否带连字符均可），
    比对时口令与输入都走同一归一函数。
    """
    s = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"[\s\-_]+", "", s).upper()


def lan_ipv4():
    """尽力获取本机局域网 IPv4 地址（UDP connect 不发包）；取不到返回 None。"""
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


# 访问本机服务的 opener：显式绕过环境代理（HTTP_PROXY 等），避免 127.0.0.1 / 局域网地址请求被代理拦截
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def now_str():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def fnum(x):
    if x is None:
        return 0.0
    if isinstance(x, Decimal):
        return float(x)
    return float(x)


def inum(x):
    if x is None:
        return 0
    return int(x)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json_atomic(path, obj, mode=0o600):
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


def write_gz_atomic(path, obj):
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=5) as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def read_gz(path):
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def db_connect(cfg):
    return pymysql.connect(
        host=str(cfg.get("host", "")).strip(),
        port=int(cfg.get("port", 3306)),
        user=str(cfg.get("user", "")).strip(),
        password=str(cfg.get("password", "")),
        database=str(cfg.get("database") or DEFAULT_DATABASE).strip() or DEFAULT_DATABASE,
        charset="utf8mb4",
        connect_timeout=8,
        read_timeout=240,
        write_timeout=15,
        autocommit=True,
    )


def test_db(cfg):
    conn = db_connect(cfg)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            row = cur.fetchone()
            return row[0] if row else "unknown"
    finally:
        conn.close()


# ----------------------------------------------------------------------------
# 缓存构建
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# 业务库查询（2026-12-21 起数据源改为业务生产库，缓存构建时实时聚合）
# ----------------------------------------------------------------------------

# 接诊效率：inquiry（问诊主表）按月聚合 + inquiry_rx（开方后的订单状态）+ orders（支付成功金额）
# 注意：inquiry / orders 的 gmt_created 索引在本库上优化器常误判为全表扫描，因此显式 FORCE INDEX。
EFF_BASE_SQL = (
    "SELECT DATE_FORMAT(s.gmt_created, '%%Y-%%m-%%d'), s.agency, COALESCE(s.saas_hospital_tenant_id, ''), "
    "COALESCE(NULLIF(TRIM(s.channel_name), ''), '未知'), COALESCE(s.consultation_mode, 0), "
    "COALESCE(TRIM(s.doctor_name), ''), "
    "COUNT(*), SUM(s.rx_status = 1), SUM(s.status IN (0, 6)), SUM(s.finish_date IS NOT NULL), "
    "SUM(CASE WHEN s.finish_date IS NOT NULL "
    "THEN GREATEST(TIMESTAMPDIFF(SECOND, s.gmt_created, s.finish_date), 0) ELSE 0 END) "
    "FROM rz_health_inquiry.inquiry s FORCE INDEX (idx_gmt_created) "
    "WHERE s.gmt_created >= %s AND s.gmt_created < %s "
    "AND COALESCE(s.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY 1, 2, 3, 4, 5, 6"
)
EFF_RX_SQL = (
    "SELECT DATE_FORMAT(x.gmt_created, '%%Y-%%m-%%d'), x.agency, x.tenant, x.channel, x.cmode, x.doctor, "
    "SUM(x.paid), SUM(x.waitpay), SUM(x.cancel) FROM ("
    "SELECT s.inquiry_no, s.gmt_created, s.agency, COALESCE(s.saas_hospital_tenant_id, '') tenant, "
    "COALESCE(NULLIF(TRIM(s.channel_name), ''), '未知') channel, "
    "COALESCE(s.consultation_mode, 0) cmode, COALESCE(TRIM(s.doctor_name), '') doctor, "
    "CASE WHEN MAX(r.order_status IN (1, 2)) = 1 THEN 1 ELSE 0 END paid, "
    "CASE WHEN MAX(r.order_status IN (1, 2)) = 0 AND MAX(r.order_status = 0) = 1 THEN 1 ELSE 0 END waitpay, "
    "CASE WHEN MAX(r.order_status IN (1, 2)) = 0 AND MAX(r.order_status = 0) = 0 "
    "AND MAX(r.order_status = -1) = 1 THEN 1 ELSE 0 END cancel "
    "FROM rz_health_inquiry.inquiry s FORCE INDEX (idx_gmt_created) "
    "JOIN rz_health_inquiry.inquiry_rx r ON r.inquiry_no = s.inquiry_no "
    "WHERE s.gmt_created >= %s AND s.gmt_created < %s "
    "AND COALESCE(s.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY 1, 2, 3, 4, 5, 6, 7) x "
    "GROUP BY 1, 2, 3, 4, 5, 6"
)
EFF_AMT_SQL = (
    "SELECT DATE_FORMAT(s.gmt_created, '%%Y-%%m-%%d'), s.agency, COALESCE(s.saas_hospital_tenant_id, ''), "
    "COALESCE(NULLIF(TRIM(s.channel_name), ''), '未知'), COALESCE(s.consultation_mode, 0), "
    "COALESCE(TRIM(s.doctor_name), ''), SUM(o.total_amount) "
    "FROM rz_health_order.orders o FORCE INDEX (idx_gmt_created) "
    "JOIN rz_health_inquiry.inquiry s ON s.inquiry_no = o.inquiry_no "
    "WHERE o.gmt_created >= %s AND o.gmt_created < %s AND o.order_status IN (1, 2) "
    "AND COALESCE(o.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY 1, 2, 3, 4, 5, 6"
)
EFF_HOUR_SQL = (
    "SELECT DATE_FORMAT(s.gmt_created, '%%Y-%%m-%%d'), HOUR(s.gmt_created), s.agency, "
    "COALESCE(s.saas_hospital_tenant_id, ''), COALESCE(s.consultation_mode, 0), COUNT(*) "
    "FROM rz_health_inquiry.inquiry s FORCE INDEX (idx_gmt_created) "
    "WHERE s.gmt_created >= %s AND s.gmt_created < %s "
    "AND COALESCE(s.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY 1, 2, 3, 4, 5"
)


def _eff_key(r):
    return (str(r[0]), int(r[1] or 0), str(r[2] or ""), str(r[3] or ""), int(r[4] or 0), str(r[5] or ""))


def _eff_month_job(cfg, month, tenant_map=None):
    """单月问诊预聚合（每个线程独立连接）：主表 / rx 状态 / 支付金额 / 时段 四条查询。"""
    start, end = month_bounds(month)
    conn = db_connect(cfg)
    try:
        cur = conn.cursor()
        cur.execute(EFF_BASE_SQL, (start, end))
        base = {}
        for r in cur.fetchall():
            base[_eff_key(r)] = [inum(r[6]), inum(r[7]), inum(r[8]), inum(r[9]), inum(r[10])]
        cur.execute(EFF_RX_SQL, (start, end))
        rx = {_eff_key(r): (inum(r[6]), inum(r[7]), inum(r[8])) for r in cur.fetchall()}
        cur.execute(EFF_AMT_SQL, (start, end))
        amt = {_eff_key(r): fnum(r[6]) for r in cur.fetchall()}
        rows = []
        for k, v in base.items():
            date, agency, tenant, channel, cmode, doctor = k
            org = hospital_name_of(agency, tenant, tenant_map)
            mode = norm_consult_mode(cmode)
            if org not in EFF_HOSPITALS or mode is None:
                continue  # 排除固生堂及其他机构、非三类问诊模式
            n, rx1, abn, fdone, dur = v
            paid, waitpay, cancel = rx.get(k, (0, 0, 0))
            rows.append([date, org, channel, mode, doctor, n, rx1, paid, abn, fdone, dur,
                         round(amt.get(k, 0.0), 2), paid, waitpay, cancel])
        cur.execute(EFF_HOUR_SQL, (start, end))
        hour_rows = []
        for r in cur.fetchall():
            org = hospital_name_of(r[2], r[3], tenant_map)
            mode = norm_consult_mode(r[4])
            if org not in EFF_HOSPITALS or mode is None:
                continue
            hour_rows.append([str(r[0]), int(r[1]), org, mode, inum(r[5])])
        return rows, hour_rows
    finally:
        conn.close()


def build_efficiency_cache(cfg, log):
    """最近约 EFFICIENCY_DAYS 天的问诊数据：按月并行从业务库聚合，按 日期×机构×渠道×模式×医生 预聚合。"""
    today = datetime.date.today()
    start_month = int((today - datetime.timedelta(days=EFFICIENCY_DAYS)).strftime("%Y%m"))
    months = []
    sy, sm = start_month // 100, start_month % 100
    while (sy, sm) <= (today.year, today.month):
        months.append(sy * 100 + sm)
        sm += 1
        if sm > 12:
            sm = 1
            sy += 1
    t0 = time.time()
    tenant_map = load_tenant_map(cfg)
    rows, hour_rows = [], []
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(months)))) as pool:
        futs = [pool.submit(_eff_month_job, cfg, m, tenant_map) for m in months]
        for fut in futs:
            r, h = fut.result()
            rows.extend(r)
            hour_rows.extend(h)
    rows.sort(key=lambda x: x[0])
    hour_rows.sort(key=lambda x: (x[0], x[1]))

    # 数据更新截止日：按日问诊量取「最新有效业务日」（排除尾部零星记录，避免默认近 7 天落在只有几条测试/残留单的日期上）
    start_date = month_bounds(start_month)[0]
    end_date = (today + datetime.timedelta(days=1)).isoformat()
    conn = db_connect(cfg)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT DATE(s.gmt_created), COUNT(*), MAX(s.gmt_created), MAX(s.gmt_updated) "
            "FROM rz_health_inquiry.inquiry s FORCE INDEX (idx_gmt_created) "
            "WHERE s.gmt_created >= %s AND s.gmt_created < %s "
            "AND COALESCE(s.channel_name, '') NOT LIKE '%%测试%%' "
            "GROUP BY 1 ORDER BY 1",
            (start_date, end_date),
        )
        day_stats = [(str(r[0]), inum(r[1]), r[2], r[3]) for r in cur.fetchall()]
    finally:
        conn.close()

    mx_start = mx_created = mn_start = None
    if day_stats:
        mn_start = day_stats[0][0] + " 00:00:00"
        counts = sorted(x[1] for x in day_stats)
        median_n = counts[len(counts) // 2] if counts else 0
        threshold = max(200, int(median_n * 0.2))
        effective = None
        for d, n, _mx, _mxu in reversed(day_stats):
            if n >= threshold:
                effective = (d, _mx, _mxu)
                break
        if effective is None:
            effective = day_stats[-1]
        mx_start, mx_created = effective[1], effective[2]

    cache = {
        "schema": EFF_SCHEMA,
        "source": "business",
        "fetchedAt": time.time(),
        "fromMonth": start_month,
        "dataMaxStart": str(mx_start) if mx_start else None,
        "dataMaxCreated": str(mx_created) if mx_created else None,
        "dataMinStart": str(mn_start) if mn_start else None,
        "hasOrderStatus": True,
        "rows": rows,
        "hourRows": hour_rows,
    }
    log(f"efficiency cache built in {time.time() - t0:.1f}s: months={months} rows={len(rows)} "
        f"hourRows={len(hour_rows)} maxStart={cache['dataMaxStart']}")
    return cache


# 成本率：订单（orders）+ 商品明细（order_item）+ 问诊（inquiry，提供互联网医院与处方医生）
# 仅统计支付成功/已完成（order_status IN (1,2)）且排除测试渠道的订单。
# 采购额 = order_item.total_origin_amount（各批次总采购价）；销售额 = order_item.total_amount（商品总金额）。
# 行级异常：采购额 > 商品总金额（且金额 > 0）。
COST_FACT_SQL = (
    "SELECT o.order_type, DATE_FORMAT(o.gmt_created, '%%Y-%%m-%%d'), "
    "COALESCE(NULLIF(TRIM(o.channel_name), ''), '未知'), "
    "COALESCE(NULLIF(TRIM(o.project_name), ''), '未知'), "
    "COALESCE(s.agency, -1), COALESCE(s.saas_hospital_tenant_id, ''), "
    "COUNT(*), SUM(i.total_amount), SUM(i.quantity), SUM(i.total_origin_amount), "
    "SUM(CASE WHEN i.total_origin_amount > i.total_amount AND i.total_amount > 0 THEN 1 ELSE 0 END), "
    "SUM(CASE WHEN i.total_origin_amount > i.total_amount AND i.total_amount > 0 THEN i.total_amount ELSE 0 END) "
    "FROM rz_health_order.orders o FORCE INDEX (idx_gmt_created) "
    "JOIN rz_health_order.order_item i ON i.order_no = o.order_no "
    "LEFT JOIN rz_health_inquiry.inquiry s ON o.inquiry_no <> '' AND s.inquiry_no = o.inquiry_no "
    "WHERE o.gmt_created >= %s AND o.gmt_created < %s "
    "AND o.order_status IN (1, 2) "
    "AND COALESCE(o.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY 1, 2, 3, 4, 5, 6"
)

COST_PRODUCT_SQL = (
    "SELECT i.goods_no, COALESCE(MAX(i.goods_name), ''), COALESCE(MAX(i.form), ''), o.order_type, "
    "COUNT(*), SUM(i.total_amount), SUM(i.quantity), SUM(i.total_origin_amount), "
    "SUM(CASE WHEN i.total_origin_amount > i.total_amount AND i.total_amount > 0 THEN 1 ELSE 0 END), "
    "SUM(CASE WHEN i.total_origin_amount > i.total_amount AND i.total_amount > 0 THEN i.total_amount ELSE 0 END) "
    "FROM rz_health_order.orders o FORCE INDEX (idx_gmt_created) "
    "JOIN rz_health_order.order_item i ON i.order_no = o.order_no "
    "WHERE o.gmt_created >= %s AND o.gmt_created < %s "
    "AND o.order_status IN (1, 2) "
    "AND COALESCE(o.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY i.goods_no, o.order_type"
)

COST_DOCTOR_SQL = (
    "SELECT o.order_type, TRIM(s.doctor_name), COUNT(*), SUM(i.total_amount), SUM(i.quantity), "
    "SUM(i.total_origin_amount), "
    "SUM(CASE WHEN i.total_origin_amount > i.total_amount AND i.total_amount > 0 THEN 1 ELSE 0 END) "
    "FROM rz_health_order.orders o FORCE INDEX (idx_gmt_created) "
    "JOIN rz_health_order.order_item i ON i.order_no = o.order_no "
    "JOIN rz_health_inquiry.inquiry s ON o.inquiry_no <> '' AND s.inquiry_no = o.inquiry_no "
    "WHERE o.gmt_created >= %s AND o.gmt_created < %s "
    "AND o.order_status IN (1, 2) "
    "AND COALESCE(o.channel_name, '') NOT LIKE '%%测试%%' "
    "AND TRIM(COALESCE(s.doctor_name, '')) <> '' "
    "GROUP BY 1, 2"
)
# 说明：
# salesFacts 行 = [month, ot, d, channel, project, hospital, n, sales, qty, purchase, gt1n, gt1sales]
# byProduct 行 = [month, code, name, spec, risk, ot, n, sales, qty, purchase, gt1n, gt1sales]
# byDoctor 行  = [month, ot, doctor, n, sales, qty, purchase, gt1n]  （医生 × 成本率联动）


def _cost_month_job(cfg, month, tenant_map=None, risk_map=None, end=None):
    """单月动销：3 条聚合查询（事实表 + 品规表 + 医生表），其余维度在本地推导。

    end 为可选的上限日期（不含）：仅最新月传入「有效业务日 + 1 天」，剔除尾部零星记录使三张表口径一致。
    """
    start, month_end = month_bounds(month)
    end = end or month_end
    conn = db_connect(cfg)
    try:
        cur = conn.cursor()
        cur.execute(COST_FACT_SQL, (start, end))
        facts = []
        for r in cur.fetchall():
            facts.append([month, order_type_name(r[0]), str(r[1]), str(r[2]), str(r[3]),
                          hospital_name_of(r[4], r[5], tenant_map),
                          inum(r[6]), round(fnum(r[7]), 2), round(fnum(r[8]), 2),
                          round(fnum(r[9]), 2), inum(r[10]), round(fnum(r[11]), 2)])
        cur.execute(COST_PRODUCT_SQL, (start, end))
        prods = []
        for r in cur.fetchall():
            code = str(r[0] or "")
            risk = (risk_map or {}).get(code, "未知")
            prods.append([month, code, str(r[1] or ""), str(r[2] or ""), risk, order_type_name(r[3]),
                          inum(r[4]), round(fnum(r[5]), 2), round(fnum(r[6]), 2),
                          round(fnum(r[7]), 2), inum(r[8]), round(fnum(r[9]), 2)])
        cur.execute(COST_DOCTOR_SQL, (start, end))
        docs = []
        for r in cur.fetchall():
            docs.append([month, order_type_name(r[0]), str(r[1] or ""), inum(r[2]),
                         round(fnum(r[3]), 2), round(fnum(r[4]), 2), round(fnum(r[5]), 2), inum(r[6])])
        return facts, prods, docs
    finally:
        conn.close()


def build_cost_cache(cfg, log):
    """业务库成本率预聚合（最近 COST_MONTHS_KEEP 个自然月，按月并行）：salesFacts + byProduct + byDoctor。"""
    t0 = time.time()
    all_months = recent_months(COST_MONTHS_KEEP)
    tenant_map = load_tenant_map(cfg)
    risk_map = load_risk_map(cfg)

    # 先确定最新有数据月份与「有效业务日」：按日订单量中位数 ×20% 为阈值（至少 20 单），从月末往前找最近的有效日；
    # 最新月只统计到该有效日，避免新建缓存后当月每日图出现尾部零星订单拉低曲线。
    first_start = month_bounds(all_months[0])[0]
    limit_end = month_bounds(all_months[-1])[1]
    cutoff, eff_day = {}, None
    latest0 = all_months[-1]
    mn_t = mx_t = None
    conn = db_connect(cfg)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT MAX(o.gmt_created) FROM rz_health_order.orders o FORCE INDEX (idx_gmt_created) "
            "WHERE o.gmt_created >= %s AND o.gmt_created < %s AND o.order_status IN (1, 2) "
            "AND COALESCE(o.channel_name, '') NOT LIKE '%%测试%%'",
            (first_start, limit_end),
        )
        mx = cur.fetchone()[0]
        if mx:
            latest0 = int(str(mx)[:7].replace("-", ""))
        start, end = month_bounds(latest0)
        cur.execute(
            "SELECT DATE(o.gmt_created), COUNT(*), MIN(o.gmt_created), MAX(o.gmt_created) "
            "FROM rz_health_order.orders o FORCE INDEX (idx_gmt_created) "
            "WHERE o.gmt_created >= %s AND o.gmt_created < %s AND o.order_status IN (1, 2) "
            "AND COALESCE(o.channel_name, '') NOT LIKE '%%测试%%' "
            "GROUP BY 1 ORDER BY 1",
            (start, end),
        )
        day_stats = [r for r in cur.fetchall()]
    finally:
        conn.close()
    if day_stats:
        counts = sorted(inum(r[1]) for r in day_stats)
        median_n = counts[len(counts) // 2] if counts else 0
        threshold = max(20, int(median_n * 0.2))
        effective = None
        for r in reversed(day_stats):
            if inum(r[1]) >= threshold:
                effective = r
                break
        if effective is None:
            effective = day_stats[-1]
        eff_day = str(effective[0])[:10]
        mn_t, mx_t = effective[2], effective[3]
        cutoff[latest0] = (datetime.date.fromisoformat(eff_day) + datetime.timedelta(days=1)).isoformat()

    facts, prods, by_doc = [], [], []
    used_months = set()
    with ThreadPoolExecutor(max_workers=min(4, max(1, len(all_months)))) as pool:
        futs = {pool.submit(_cost_month_job, cfg, m, tenant_map, risk_map, cutoff.get(m)): m for m in all_months}
        for fut in futs:
            f, p, d = fut.result()
            if f or p or d:
                used_months.add(futs[fut])
            facts.extend(f)
            prods.extend(p)
            by_doc.extend(d)
    months = sorted(used_months)
    if not months:
        raise RuntimeError("业务库中没有可用的支付订单数据")
    facts.sort(key=lambda x: (x[0], x[2]))
    prods.sort(key=lambda x: (x[0], -x[7]))
    by_doc.sort(key=lambda x: (x[0], x[1], -x[4]))

    latest = months[-1]
    cache = {
        "schema": COST_SCHEMA,
        "source": "business",
        "fetchedAt": time.time(),
        "months": months,
        "latestMonth": latest,
        "latestEffectiveDay": eff_day,
        "latestMinTime": str(mn_t) if mn_t else None,
        "latestMaxTime": str(mx_t) if mx_t else None,
        "salesFacts": facts,
        "byProduct": prods,
        "byDoctor": by_doc,
    }
    log(f"cost cache built in {time.time() - t0:.1f}s: months={months} effectiveDay={eff_day} "
        f"salesFacts={len(facts)} byProduct={len(prods)} byDoctor={len(by_doc)}")
    return cache


def cost_cache_is_current(cache):
    """成本率缓存是否与当前结构版本一致（缺失 schema 的旧缓存按 v1 处理）。"""
    if not isinstance(cache, dict):
        return False
    try:
        schema = int(cache.get("schema", 1))
    except (TypeError, ValueError):
        return False
    return (schema == COST_SCHEMA
            and isinstance(cache.get("months"), list)
            and isinstance(cache.get("salesFacts"), list)
            and isinstance(cache.get("byProduct"), list))


def compute_cost(cache, month, ot, threshold):
    latest = cache["latestMonth"]
    facts = cache["salesFacts"]
    prods = cache["byProduct"]

    def acc():
        return [0, 0.0, 0.0, 0.0, 0, 0.0]

    def add(t, r):
        t[0] += r[6]; t[1] += r[7]; t[2] += r[8]; t[3] += r[9]; t[4] += r[10]; t[5] += r[11]

    def out(t, key=None, val=None):
        d = {}
        if key is not None:
            d[key] = val
        d.update({
            "n": int(t[0]), "sales": round(t[1], 2), "qty": round(t[2], 2), "purchase": round(t[3], 2),
            "cost": round(100.0 * t[3] / t[1], 1) if t[1] else None,
            "gt1n": int(t[4]), "gt1sales": round(t[5], 2),
        })
        return d

    # KPI（当月 + 选中订单类型）—— 先算，作为贡献度的基准
    kt = acc()
    for r in facts:
        if r[0] == month and (ot == "ALL" or r[1] == ot):
            add(kt, r)
    kpi_cost = round(100.0 * kt[3] / kt[1], 1) if kt[1] else None

    def contrib_of(t):
        """该组对整体成本率的贡献（百分点 pp）：组销售额占比 ×（组成本率 − 整体成本率）。"""
        if not kt[1]:
            return None
        return round(100.0 * (t[3] - t[1] * (kt[3] / kt[1])) / kt[1], 2)

    # 当月各订单类型
    by_ot = {}
    for r in facts:
        if r[0] == month:
            add(by_ot.setdefault(r[1], acc()), r)
    order_types = [out(t, "orderType", name) for name, t in sorted(by_ot.items(), key=lambda kv: -kv[1][1])]

    # 月度趋势
    trend = []
    for m in cache["months"]:
        t = acc()
        for r in facts:
            if r[0] == m and (ot == "ALL" or r[1] == ot):
                add(t, r)
        trend.append({"month": m, "n": int(t[0]), "sales": round(t[1], 2),
                      "cost": round(100.0 * t[3] / t[1], 1) if t[1] else None})

    def table(idx, keyname):
        g = {}
        for r in facts:
            if r[0] == month and (ot == "ALL" or r[1] == ot):
                add(g.setdefault(r[idx], acc()), r)
        res = []
        for name, t in sorted(g.items(), key=lambda kv: -kv[1][1]):
            d = out(t, keyname, name)
            d["contrib"] = contrib_of(t)
            res.append(d)
        return res

    # 品规（高成本榜 / 异常 / 风险类型表）
    prod = {}
    for r in prods:
        if r[0] != month or (ot != "ALL" and r[5] != ot):
            continue
        t = prod.get(r[1])
        if t is None:
            t = prod[r[1]] = {"code": r[1], "name": r[2], "spec": r[3], "risk": r[4],
                              "n": 0, "sales": 0.0, "qty": 0.0, "purchase": 0.0, "gt1n": 0, "gt1sales": 0.0}
        t["n"] += r[6]; t["sales"] += r[7]; t["qty"] += r[8]; t["purchase"] += r[9]
        t["gt1n"] += r[10]; t["gt1sales"] += r[11]
    products_all = []
    for t in prod.values():
        cost = round(100.0 * t["purchase"] / t["sales"], 1) if t["sales"] else None
        if cost is None:
            continue
        products_all.append({"code": t["code"], "name": t["name"], "spec": t["spec"], "risk": t["risk"],
                             "n": int(t["n"]), "sales": round(t["sales"], 2), "qty": round(t["qty"], 2),
                             "purchase": round(t["purchase"], 2), "cost": cost,
                             "gt1n": int(t["gt1n"]), "gt1sales": round(t["gt1sales"], 2)})
    products_all.sort(key=lambda x: -x["sales"])

    rx = {}
    for r in prods:
        if r[0] == month and (ot == "ALL" or r[5] == ot):
            add(rx.setdefault(r[4], acc()), r)
    by_risk = []
    for name, t in sorted(rx.items(), key=lambda kv: -kv[1][1]):
        d = out(t, "name", name)
        d["contrib"] = contrib_of(t)
        by_risk.append(d)

    thr_pct = round(float(threshold) * 100.0, 1)
    high = [p for p in products_all if p["cost"] >= thr_pct]
    high_sales = sum(p["sales"] for p in high)
    high_sales_share = round(100.0 * high_sales / kt[1], 1) if kt[1] else None
    anomalies = sorted([p for p in products_all if p["gt1n"] > 0], key=lambda x: -x["gt1sales"])
    daily = table(2, "d")
    daily.sort(key=lambda x: x["d"])

    by_channel = table(3, "name")
    by_project = table(4, "name")
    by_hospital = table(5, "name")

    # —— 成本率抓手 ——
    actions = []
    cands = []
    for dim_label, rows_ in (("渠道", by_channel), ("项目", by_project), ("医院", by_hospital)):
        for x in rows_:
            if x.get("contrib") is not None and x["contrib"] > 0:
                cands.append((x["contrib"], dim_label, x))
    if cands and kt[1]:
        cands.sort(key=lambda t: -t[0])
        c, dim_label, x = cands[0]
        share = round(100.0 * x["sales"] / kt[1], 1)
        actions.append({
            "kind": "contrib",
            "level": "high" if c >= 1.0 else "medium",
            "title": "「%s」是拉高成本率的首要%s（%+.2fpp）" % (x["name"], dim_label, c),
            "detail": "成本率 %.1f%%（整体 %s%%），销售额 %s 万（占 %.1f%%）；该组每压降 1pp，整体约降 %.2fpp" % (
                x["cost"] if x["cost"] is not None else 0.0, kpi_cost, round(x["sales"] / 10000.0, 1), share, share / 100.0),
            "suggestion": "约谈对应渠道/项目或核对结算价与品类结构，优先安排调价或品规替换",
        })
    if high:
        top3 = high[:3]
        actions.append({
            "kind": "product", "level": "medium",
            "title": "%s 个高成本品规（≥%.0f%%）可纳入调价/替换清单" % (fmt_int(len(high)), thr_pct),
            "detail": "按销售额前 3：%s" % "；".join(
                "%s %.1f%%（%s 万）" % (p["name"], p["cost"], round(p["sales"] / 10000.0, 1)) for p in top3),
            "suggestion": "优先处理销售额高且成本率 ≥ 阈值的品规：与供应商议价、核对加价配置，或替换为同类低成本品规",
        })
    if anomalies:
        top3 = anomalies[:3]
        actions.append({
            "kind": "anomaly", "level": "high",
            "title": "%s 个品规存在行级成本率 >100%% 异常" % fmt_int(len(anomalies)),
            "detail": "共 %s 行、%s 万元；按影响前 3：%s" % (
                fmt_int(kt[4]), round(kt[5] / 10000.0, 1), "；".join(
                    "%s 加权 %.0f%%（%s 行）" % (p["name"], p["cost"], fmt_int(p["gt1n"])) for p in top3)),
            "suggestion": "核查采购价、售价与特殊加价（dim_special_markup_price）配置，确认是否为定价或数据错误并修正",
        })

    # —— 医生 × 成本率联动（固定口径：最新月 · 先医后药；旧缓存缺 byDoctor → available=False）——
    link_month = latest
    link_ot = "先医后药"
    by_doc_raw = cache.get("byDoctor")
    link_available = isinstance(by_doc_raw, list)
    doc_agg = {}
    for r in (by_doc_raw or []):
        # r = [month, ot, doctor, n, sales, qty, purchase, gt1n]
        if r[0] != link_month or r[1] != link_ot:
            continue
        da = doc_agg.setdefault(r[2], {"n": 0, "sales": 0.0, "qty": 0.0, "purchase": 0.0, "gt1n": 0})
        da["n"] += r[3]; da["sales"] += r[4]; da["qty"] += r[5]; da["purchase"] += r[6]; da["gt1n"] += r[7]
    link_docs = []
    for name, da in doc_agg.items():
        if not da["sales"]:
            continue
        link_docs.append({
            "doc": name, "n": int(da["n"]), "sales": round(da["sales"], 2), "qty": round(da["qty"], 2),
            "purchase": round(da["purchase"], 2), "cost": round(100.0 * da["purchase"] / da["sales"], 1),
            "gt1n": int(da["gt1n"]),
        })
    link_docs.sort(key=lambda x: -x["sales"])

    return {
        "filters": {"month": month, "orderType": ot, "threshold": thr_pct},
        "options": {"months": cache["months"], "orderTypes": [x["orderType"] for x in order_types]},
        "kpi": {
            "sales": round(kt[1], 2), "purchase": round(kt[3], 2), "qty": round(kt[2], 2),
            "cost": kpi_cost,
            "products": len(products_all), "highCount": len(high), "highSales": round(high_sales, 2),
            "highSalesShare": high_sales_share, "gt1n": int(kt[4]), "gt1sales": round(kt[5], 2),
            "anomalyProducts": len(anomalies), "n": int(kt[0]),
        },
        "trend": trend,
        "daily": daily,
        "orderTypes": order_types,
        "byChannel": by_channel,
        "byProject": by_project,
        "byHospital": by_hospital,
        "byRisk": by_risk,
        "highProducts": high[:60],
        "highTotal": len(high),
        "anomalies": anomalies[:20],
        "anomalyTotal": len(anomalies),
        "actions": actions,
        "latestMonth": latest,
        "doctorLink": {"available": link_available, "month": link_month, "orderType": link_ot, "doctors": link_docs},
    }


# ----------------------------------------------------------------------------
# 接诊效率聚合计算（纯函数，基于缓存）
# ----------------------------------------------------------------------------
def _efficiency_filter(cache, frm, to, org, mode, ch):
    out = []
    for r in cache["rows"]:
        if r[0] < frm or r[0] > to:
            continue
        if org != "ALL" and r[1] != org:
            continue
        if mode != "ALL" and r[3] != mode:
            continue
        if ch != "ALL" and r[2] != ch:
            continue
        out.append(r)
    return out


def _shift_month(d):
    """日期前移一个自然月；月末夹紧（如 3-31 → 2-28/29）。"""
    y, m = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    last = calendar.monthrange(y, m)[1]
    return datetime.date(y, m, min(d.day, last))


def _prev_range(frm, to):
    """对比基准（v5 规则）：≤7 天按「上周同期」（前移 7 天）；>7 天按「上月同期」（自然月对齐，月末夹紧）。

    返回 (from, to, kind)，kind ∈ {'week', 'month'}；非法/倒序返回 None。
    """
    try:
        f = datetime.date.fromisoformat(frm)
        t = datetime.date.fromisoformat(to)
    except ValueError:
        return None
    days = (t - f).days + 1
    if days <= 0:
        return None
    if days <= 7:
        return ((f - datetime.timedelta(days=7)).isoformat(),
                (t - datetime.timedelta(days=7)).isoformat(), "week")
    return _shift_month(f).isoformat(), _shift_month(t).isoformat(), "month"


def fmt_int(x):
    try:
        return f"{int(x):,}"
    except Exception:
        return "—"


def _build_eff_actions(kpi, kpi_delta, compare, doctors, abn_detail):
    """由当前筛选结果生成可执行的运营抓手（只给建议，不自动动作）。阈值统一见 THRESHOLDS。"""
    th = THRESHOLDS
    actions = []
    if not kpi.get("total"):
        return actions
    ad = kpi.get("avgDur")
    manual = ad is None or ad >= 300  # 平均时长 < 5 分钟视为秒接类模式，不做医生辅导类建议
    period = "上月同期" if (compare and compare.get("kind") == "month") else "上周同期"
    min_n = th["minDoctorN"]
    if kpi.get("abnormal") and kpi["abnormal"] >= th["abnormalMin"] and abn_detail:
        top = abn_detail[0]
        share = round(100.0 * top["n"] / kpi["abnormal"], 1)
        actions.append({
            "kind": "abnormal",
            "level": "high" if (share >= 50 and top["n"] >= 10) else "medium",
            "title": "超时未接诊集中在「%s · %s」" % (top["org"], top["channel"]),
            "detail": "%s 单，占全部超时未接诊 %s%%（共 %s 单）；问诊模式：%s" % (
                fmt_int(top["n"]), share, fmt_int(kpi["abnormal"]), top["mode"]),
            "suggestion": "联系该渠道与医院值班核查派单/接诊链路，优先补派或提示患者重新发起问诊",
        })
    rx = kpi.get("rxRate")
    if manual and rx is not None:
        cand = [d for d in doctors if d["n"] >= min_n and not d.get("fast")
                and d.get("rxRate") is not None and d["rxRate"] <= rx - th["lowRxPp"]]
        cand.sort(key=lambda x: (x["rxRate"] - rx, -x["n"]))
        cand = cand[:3]
        if cand:
            actions.append({
                "kind": "rx", "level": "medium",
                "title": "%d 名医生开方率低于整体（%.1f%%）%g 个百分点以上" % (len(cand), rx, th["lowRxPp"]),
                "detail": "；".join("%s %.1f%%（%+.1fpp，%s 单）" % (
                    d["doc"], d["rxRate"], d["rxRate"] - rx, fmt_int(d["n"])) for d in cand),
                "suggestion": "抽查这些医生的问诊记录与开方话术，安排 1 对 1 带教；连续两周偏低者复盘排班与工单分配",
            })
    if manual and ad:
        cand = [d for d in doctors if d["n"] >= min_n and d.get("avgDur") is not None
                and d["avgDur"] >= ad * th["slowDurFactor"] and not d.get("fast")]
        cand.sort(key=lambda x: -x["avgDur"])
        cand = cand[:3]
        if cand:
            actions.append({
                "kind": "dur", "level": "medium",
                "title": "%d 名医生平均问诊时长高于整体（%.1f 分）的 %g 倍" % (len(cand), ad / 60.0, th["slowDurFactor"]),
                "detail": "；".join("%s %.1f 分（%+.1f 分，%s 单）" % (
                    d["doc"], d["avgDur"] / 60.0, (d["avgDur"] - ad) / 60.0, fmt_int(d["n"])) for d in cand),
                "suggestion": "核查消息响应与问诊节奏，评估分诊/模板工具支持或调整在线时段",
            })
    if compare and kpi_delta:
        if manual:
            slip = [d for d in doctors if d.get("isNew") is False and d.get("dRxRate") is not None
                    and not d.get("fast") and d["dRxRate"] <= -th["slipPp"]
                    and d["n"] >= min_n and (d.get("prevN") or 0) >= min_n]
            slip.sort(key=lambda x: x["dRxRate"])
            slip = slip[:3]
            if slip:
                actions.append({
                    "kind": "slip", "level": "medium",
                    "title": "%d 名医生开方率较%s下滑 ≥%gpp" % (len(slip), period, th["slipPp"]),
                    "detail": "；".join("%s %.1f%%（%+.1fpp，%s %s 单 → 本期 %s 单）" % (
                        d["doc"], d["rxRate"], d["dRxRate"], period, fmt_int(d["prevN"]), fmt_int(d["n"])) for d in slip),
                    "suggestion": "对照%s变化找原因（渠道/排班/患者结构），本周内完成一次沟通并观察 3 日" % period,
                })
        dtp = kpi_delta.get("dTotalPct")
        if dtp is not None and dtp <= -th["volumeDropPct"]:
            actions.append({
                "kind": "volume", "level": "high" if dtp <= -25 else "medium",
                "title": "总单量较%s下降 %.1f%%" % (period, abs(dtp)),
                "detail": "本期 %s 单 vs %s %s 单（%s ~ %s）" % (
                    fmt_int(kpi["total"]), period, fmt_int(compare["kpi"]["total"]), compare["from"], compare["to"]),
                "suggestion": "确认是否节假日/渠道停投/排班缺口导致，必要时与渠道方核实投放与流量",
            })
    return actions


def compute_efficiency(cache, frm, to, org, mode, ch):
    rows = _efficiency_filter(cache, frm, to, org, mode, ch)
    all_rows = cache["rows"]
    # 不依赖 rows 的排序：直接取最小/最大日期（缓存被重排或外部写入时也能正确判断上期是否可比）
    min_day = min((r[0] for r in all_rows), default=None)
    max_day = max((r[0] for r in all_rows), default=None)

    # 选项（基于全量缓存，不随筛选变化）
    org_n, ch_n, mode_n = {}, {}, {}
    for r in cache["rows"]:
        org_n[r[1]] = org_n.get(r[1], 0) + r[5]
        ch_n[r[2]] = ch_n.get(r[2], 0) + r[5]
        mode_n[r[3]] = mode_n.get(r[3], 0) + r[5]
    orgs = [k for k, _ in sorted(org_n.items(), key=lambda kv: -kv[1])]
    channels = [k for k, _ in sorted(ch_n.items(), key=lambda kv: -kv[1])]
    modes = [m for m in MODE_ORDER if m in mode_n] + [m for m in mode_n if m not in MODE_ORDER]

    def pct(a, b):
        return round(100.0 * a / b, 1) if b else None

    def avg(a, b):
        return round(a / b, 1) if b else None

    # 缓存行：[d, org, channel, mode, doctor, n, rx, od, abn, fdone, dur, amt]（旧 12 列）
    # 新缓存追加 [paid, waitpay, cancel]（15 列，来自 order_status）
    kpi = {"n": 0, "rx": 0, "ord": 0, "abn": 0, "fdone": 0, "dur": 0.0, "amt": 0.0,
           "paid": 0, "waitpay": 0, "cancel": 0, "has_paid": False}
    daily, by_org, by_mode, doctors, abn_detail = {}, {}, {}, {}, {}
    docs_seen = set()

    for r in rows:
        d, og, c, md, doc, n, rx, od, ab, fdone, dur, amt = r[:12]
        paid = r[12] if len(r) >= 15 else None
        waitpay = r[13] if len(r) >= 15 else None
        cancel = r[14] if len(r) >= 15 else None
        kpi["n"] += n; kpi["rx"] += rx; kpi["ord"] += od; kpi["abn"] += ab
        kpi["fdone"] += fdone; kpi["dur"] += dur; kpi["amt"] += amt
        if paid is not None:
            kpi["has_paid"] = True
            kpi["paid"] += paid
            kpi["waitpay"] += waitpay or 0
            kpi["cancel"] += cancel or 0

        t = daily.setdefault(d, {"n": 0, "rx": 0, "ord": 0, "abn": 0, "fdone": 0, "dur": 0.0, "amt": 0.0,
                                 "byOrg": {}})
        t["n"] += n; t["rx"] += rx; t["ord"] += od; t["abn"] += ab
        t["fdone"] += fdone; t["dur"] += dur; t["amt"] += amt
        t["byOrg"][og] = t["byOrg"].get(og, 0) + n

        t = by_org.setdefault(og, {"org": og, "docs": set(), "n": 0, "rx": 0, "ord": 0, "abn": 0,
                                   "fdone": 0, "dur": 0.0, "amt": 0.0})
        t["n"] += n; t["rx"] += rx; t["ord"] += od; t["abn"] += ab
        t["fdone"] += fdone; t["dur"] += dur; t["amt"] += amt
        if doc:
            t["docs"].add(doc)

        t = by_mode.setdefault(md, {"mode": md, "n": 0, "rx": 0, "ord": 0, "fdone": 0, "dur": 0.0, "amt": 0.0})
        t["n"] += n; t["rx"] += rx; t["ord"] += od; t["fdone"] += fdone; t["dur"] += dur; t["amt"] += amt

        if doc:
            docs_seen.add(doc)
            t = doctors.setdefault(doc, {"doc": doc, "org_n": {}, "n": 0, "rx": 0, "ord": 0, "abn": 0,
                                         "fdone": 0, "dur": 0.0, "amt": 0.0})
            t["n"] += n; t["rx"] += rx; t["ord"] += od; t["abn"] += ab
            t["fdone"] += fdone; t["dur"] += dur; t["amt"] += amt
            t["org_n"][og] = t["org_n"].get(og, 0) + n
        if ab:
            k = (og, c, md)
            abn_detail[k] = abn_detail.get(k, 0) + ab

    kpi_out = {
        "total": kpi["n"],
        "docs": len(docs_seen),
        "avgDur": avg(kpi["dur"], kpi["fdone"]),
        "rxRate": pct(kpi["rx"], kpi["n"]),
        "orderRate": pct(kpi["ord"], kpi["n"]),
        "avgAmt": avg(kpi["amt"], kpi["n"]),
        "abnormal": kpi["abn"],
    }

    # —— 漏斗（v5 口径）：总单量 → 已开方 → 支付成功（已下单）；已开方后订单状态含 待支付 / 已取消 ——
    funnel = None
    if kpi["n"] > 0:
        steps = [{"key": "n", "label": "总单量", "value": kpi["n"], "rate": 100.0, "stepRate": None, "drop": 0}]
        prev_v = kpi["n"]

        def add_step(key, label, value):
            nonlocal prev_v
            steps.append({
                "key": key, "label": label, "value": value,
                "rate": pct(value, kpi["n"]),
                "stepRate": pct(value, prev_v) if prev_v else None,
                "drop": max(0, prev_v - value),
            })
            prev_v = value

        add_step("rx", "已开方", kpi["rx"])
        if kpi["has_paid"]:
            add_step("paid", "支付成功（已下单）", kpi["paid"])
        else:
            add_step("ord", "已下单", kpi["ord"])
        extra = None
        if kpi["has_paid"]:
            rx_n = kpi["rx"]
            extra = {
                "ord": kpi["ord"], "paid": kpi["paid"], "waitpay": kpi["waitpay"], "cancel": kpi["cancel"],
                "paidRate": pct(kpi["paid"], rx_n),
                "waitpayRate": pct(kpi["waitpay"], rx_n),
                "cancelRate": pct(kpi["cancel"], rx_n),
            }
        funnel = {"hasPaid": kpi["has_paid"], "steps": steps, "extra": extra}

    # —— 对比基准（v5）：≤7 天上周同期 / >7 天上月同期；缓存未覆盖时不显示 ——
    compare = None
    kpi_delta = None
    prev_docs = {}
    pr = _prev_range(frm, to)
    if pr and min_day and max_day and pr[0] >= min_day and pr[1] <= max_day:
        p_rows = _efficiency_filter(cache, pr[0], pr[1], org, mode, ch)
        pk = {"n": 0, "rx": 0, "ord": 0, "abn": 0, "fdone": 0, "dur": 0.0, "amt": 0.0}
        pseen = set()
        for r in p_rows:
            d, og, c, md, doc, n, rx, od, ab, fdone, dur, amt = r[:12]
            pk["n"] += n; pk["rx"] += rx; pk["ord"] += od; pk["abn"] += ab
            pk["fdone"] += fdone; pk["dur"] += dur; pk["amt"] += amt
            if doc:
                pseen.add(doc)
                pd = prev_docs.setdefault(doc, {"n": 0, "rx": 0, "ord": 0, "abn": 0, "fdone": 0, "dur": 0.0})
                pd["n"] += n; pd["rx"] += rx; pd["ord"] += od; pd["abn"] += ab
                pd["fdone"] += fdone; pd["dur"] += dur
        pk_out = {
            "total": pk["n"], "docs": len(pseen),
            "avgDur": avg(pk["dur"], pk["fdone"]),
            "rxRate": pct(pk["rx"], pk["n"]),
            "orderRate": pct(pk["ord"], pk["n"]),
            "avgAmt": avg(pk["amt"], pk["n"]),
            "abnormal": pk["abn"],
        }
        compare = {"from": pr[0], "to": pr[1], "kind": pr[2], "kpi": pk_out}

        def dlt(a, b, nd=1):
            if a is None or b is None:
                return None
            return round(a - b, nd)

        kpi_delta = {
            "dTotal": kpi_out["total"] - pk_out["total"],
            "dTotalPct": round(100.0 * (kpi_out["total"] - pk_out["total"]) / pk_out["total"], 1) if pk_out["total"] else None,
            "dDocs": kpi_out["docs"] - pk_out["docs"],
            "dAvgDur": dlt(kpi_out["avgDur"], pk_out["avgDur"]),
            "dRxRate": dlt(kpi_out["rxRate"], pk_out["rxRate"]),
            "dOrderRate": dlt(kpi_out["orderRate"], pk_out["orderRate"]),
            "dAvgAmt": dlt(kpi_out["avgAmt"], pk_out["avgAmt"]),
            "dAbnormal": kpi_out["abnormal"] - pk_out["abnormal"],
        }

    daily_out = [
        {"d": d, "n": t["n"], "rxRate": pct(t["rx"], t["n"]), "orderRate": pct(t["ord"], t["n"]),
         "avgDur": avg(t["dur"], t["fdone"]), "avgAmt": avg(t["amt"], t["n"]), "abnormal": t["abn"],
         "byOrg": t["byOrg"]}
        for d, t in sorted(daily.items())
    ]

    by_org_out = [
        {"org": t["org"], "docs": len(t["docs"]), "n": t["n"], "avgDur": avg(t["dur"], t["fdone"]),
         "rxRate": pct(t["rx"], t["n"]), "orderRate": pct(t["ord"], t["n"]),
         "avgAmt": avg(t["amt"], t["n"]), "abnormal": t["abn"]}
        for t in sorted(by_org.values(), key=lambda x: -x["n"])
    ]

    by_mode_out = [
        {"mode": t["mode"], "n": t["n"], "avgDur": avg(t["dur"], t["fdone"]),
         "rxRate": pct(t["rx"], t["n"]), "orderRate": pct(t["ord"], t["n"]), "avgAmt": avg(t["amt"], t["n"])}
        for t in sorted(by_mode.values(), key=lambda x: -x["n"])
    ]

    doctors_out = []
    for t in doctors.values():
        ad = avg(t["dur"], t["fdone"])
        org_main = max(t["org_n"].items(), key=lambda kv: kv[1])[0] if t["org_n"] else ""
        item = {
            "doc": t["doc"], "org": org_main, "n": t["n"], "avgDur": ad,
            "rxRate": pct(t["rx"], t["n"]), "orderRate": pct(t["ord"], t["n"]),
            "avgAmt": avg(t["amt"], t["n"]), "abnormal": t["abn"],
            "fast": bool(ad is not None and ad < 120),
        }
        p = prev_docs.get(t["doc"])
        if compare is not None:
            if p and p["n"] > 0:
                p_rx = pct(p["rx"], p["n"])
                p_ord = pct(p["ord"], p["n"])
                p_dur = avg(p["dur"], p["fdone"])
                item.update({
                    "isNew": False, "prevN": p["n"], "dN": t["n"] - p["n"],
                    "prevRxRate": p_rx,
                    "dRxRate": round(item["rxRate"] - p_rx, 1) if item["rxRate"] is not None and p_rx is not None else None,
                    "prevOrderRate": p_ord,
                    "dOrderRate": round(item["orderRate"] - p_ord, 1) if item["orderRate"] is not None and p_ord is not None else None,
                    "prevAvgDur": p_dur,
                    "dAvgDur": round(ad - p_dur, 1) if ad is not None and p_dur is not None else None,
                    "prevAbnormal": p["abn"], "dAbnormal": t["abn"] - p["abn"],
                })
            else:
                item.update({"isNew": True, "prevN": 0, "dN": t["n"],
                             "prevRxRate": None, "dRxRate": None, "prevOrderRate": None, "dOrderRate": None,
                             "prevAvgDur": None, "dAvgDur": None, "prevAbnormal": 0, "dAbnormal": t["abn"]})
        else:
            item.update({"isNew": None, "prevN": None, "dN": None, "prevRxRate": None, "dRxRate": None,
                         "prevOrderRate": None, "dOrderRate": None, "prevAvgDur": None, "dAvgDur": None,
                         "prevAbnormal": None, "dAbnormal": None})
        doctors_out.append(item)
    doctors_out.sort(key=lambda x: -x["n"])

    abn_out = [
        {"org": k[0], "channel": k[1], "mode": k[2], "n": v}
        for k, v in sorted(abn_detail.items(), key=lambda kv: -kv[1])
    ]

    actions = _build_eff_actions(kpi_out, kpi_delta, compare, doctors_out, abn_out)

    # 时段分布：按日期/机构/模式筛选，全渠道
    hour = [{} for _ in range(24)]
    for r in cache["hourRows"]:
        d, h, og, md, n = r
        if d < frm or d > to:
            continue
        if org != "ALL" and og != org:
            continue
        if mode != "ALL" and md != mode:
            continue
        if 0 <= h < 24:
            hour[h][og] = hour[h].get(og, 0) + n
    by_hour = [{"h": h, "n": sum(hour[h].values()), "byOrg": hour[h]} for h in range(24)]

    return {
        "options": {"orgs": orgs, "channels": channels, "modes": modes},
        "thresholds": THRESHOLDS,
        "kpi": kpi_out,
        "kpiDelta": kpi_delta,
        "compare": compare,
        "funnel": funnel,
        "daily": daily_out,
        "byOrg": by_org_out,
        "byMode": by_mode_out,
        "byHour": by_hour,
        "byHourScope": "全渠道" if ch != "ALL" else "当前筛选",
        "doctors": doctors_out,
        "abnormalDetail": abn_out,
        "actions": actions,
    }


# ----------------------------------------------------------------------------
# 缓存新鲜度（自动判断日期重拉）
# ----------------------------------------------------------------------------
def _last_update_cutoff(now_dt):
    """最近一次日更切点：今天 10:45（若当前已过）；否则昨天 10:45。"""
    cut = now_dt.replace(hour=DATA_UPDATE_CUTOFF[0], minute=DATA_UPDATE_CUTOFF[1], second=0, microsecond=0)
    if now_dt < cut:
        cut -= datetime.timedelta(days=1)
    return cut


def eff_cache_is_fresh(cache, now=None):
    """效率缓存是否新鲜：TTL 内，且上次拉取不早于最近一次日更切点（10:45）。

    若打开应用时已跨过日更切点（如 9 点前的缓存到 11 点再打开），即使仍在 3 小时 TTL 内也视为过期并自动重拉；
    重建后 fetchedAt 晚于切点，即使数据源尚未更新也不会反复重建（直到 TTL 过期或下个切点）。
    """
    if not cache:
        return False
    now_ts = time.time() if now is None else float(now)
    try:
        fetched = float(cache.get("fetchedAt", 0))
    except (TypeError, ValueError):
        return False
    if now_ts - fetched >= CACHE_TTL:
        return False
    fetched_dt = datetime.datetime.fromtimestamp(fetched)
    now_dt = datetime.datetime.fromtimestamp(now_ts)
    return not (fetched_dt < _last_update_cutoff(now_dt))


# ----------------------------------------------------------------------------
# 服务状态
# ----------------------------------------------------------------------------
class AppState:
    def __init__(self, data_dir, app_id, log, web=False):
        self.data_dir = os.path.abspath(data_dir)
        self.app_id = app_id
        self.log = log
        self.web = bool(web)
        self.passcode = None
        self.sessions = {}
        self.sessions_lock = threading.Lock()
        self.token = secrets.token_urlsafe(32)
        self.cfg_path = os.path.join(self.data_dir, "config.json")
        self.eff_path = os.path.join(self.data_dir, "cache_efficiency.json.gz")
        self.cost_path = os.path.join(self.data_dir, "cache_cost.json.gz")
        self.config = read_json(self.cfg_path)
        self.eff_cache = read_gz(self.eff_path)
        self.cost_cache = read_gz(self.cost_path)
        if self.eff_cache and (self.eff_cache.get("schema") != EFF_SCHEMA
                               or not isinstance(self.eff_cache.get("rows"), list)):
            self.eff_cache = None  # 旧口径缓存自动失效，重新拉取
        if self.cost_cache and not cost_cache_is_current(self.cost_cache):
            self.cost_cache = None  # 结构版本不匹配或字段缺失：丢弃旧缓存，按需重建
        self.eff_lock = threading.Lock()
        self.cost_lock = threading.Lock()
        self.web_ctl_lock = threading.Lock()  # 串行化「局域网访问」开关的启动/停止

    # ---- 局域网 Web 模式：口令与会话 ----
    def set_passcode(self, passcode):
        self.passcode = str(passcode or "")

    def check_passcode(self, value):
        if not self.passcode or not isinstance(value, str):
            return False
        return hmac.compare_digest(norm_passcode(value).encode("utf-8"), norm_passcode(self.passcode).encode("utf-8"))

    def _prune_sessions(self, now):
        for k in [k for k, exp in self.sessions.items() if exp <= now]:
            self.sessions.pop(k, None)

    def create_session(self):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.sessions_lock:
            self._prune_sessions(now)
            self.sessions[token] = now + WEB_SESSION_TTL
        return token

    def check_session(self, token):
        """校验浏览器会话 Cookie，并在活动时续期；服务重启后内存会话清空，需要重新输入口令。"""
        if not self.web or not token:
            return False
        now = time.time()
        with self.sessions_lock:
            exp = self.sessions.get(token)
            if exp is None:
                return False
            if exp <= now:
                self.sessions.pop(token, None)
                return False
            self.sessions[token] = now + WEB_SESSION_TTL
            return True

    def drop_session(self, token):
        with self.sessions_lock:
            self.sessions.pop(token or "", None)

    # ---- 配置 ----
    def public_config(self):
        if not self.config:
            return None
        return {"host": self.config.get("host", ""), "port": int(self.config.get("port", 3306)),
                "user": self.config.get("user", ""), "database": self.config.get("database", "")}

    def save_config(self, cfg):
        write_json_atomic(self.cfg_path, cfg, 0o600)
        self.config = cfg

    # ---- 缓存 ----
    def _fresh(self, cache):
        """成本率缓存的新鲜度：仅 TTL（动销已停更，不做日期切点判断）。"""
        return bool(cache) and (time.time() - float(cache.get("fetchedAt", 0))) < CACHE_TTL

    def get_efficiency(self, refresh=False):
        # 效率缓存：TTL + 自动判断日期（跨过每日 10:45 日更切点即重拉）
        if not refresh and eff_cache_is_fresh(self.eff_cache):
            return self.eff_cache
        if not self.config:
            raise LookupError("unconfigured")
        with self.eff_lock:
            if not refresh and eff_cache_is_fresh(self.eff_cache):
                return self.eff_cache
            cache = build_efficiency_cache(self.config, self.log)
            self.eff_cache = cache
            try:
                write_gz_atomic(self.eff_path, cache)
            except Exception as e:  # 缓存落盘失败不影响本次返回
                self.log(f"warn: write efficiency cache failed: {e}")
            return cache

    def get_cost(self, refresh=False):
        if not refresh and self._fresh(self.cost_cache):
            return self.cost_cache
        if not self.config:
            raise LookupError("unconfigured")
        with self.cost_lock:
            if not refresh and self._fresh(self.cost_cache):
                return self.cost_cache
            cache = build_cost_cache(self.config, self.log)
            self.cost_cache = cache
            try:
                write_gz_atomic(self.cost_path, cache)
            except Exception as e:
                self.log(f"warn: write cost cache failed: {e}")
            return cache


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "DoctorOpsBoard/1.0"
    state = None  # 由 main 注入

    def log_message(self, fmt, *args):
        try:
            self.state.log("http " + (fmt % args))
        except Exception:
            pass

    # ---- 基础 ----
    def _cors(self):
        if getattr(self.state, "web", False):
            return  # 局域网 Web 模式为同源访问，不开放跨域
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")

    def _send_json(self, code, obj, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _session_token(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return None
        try:
            jar = SimpleCookie()
            jar.load(raw)
        except Exception:
            return None
        morsel = jar.get(WEB_SESSION_COOKIE)
        return morsel.value if morsel else None

    def _authed(self):
        h = self.headers.get("Authorization", "")
        expect = "Bearer " + self.state.token
        if hmac.compare_digest(h.encode("utf-8"), expect.encode("utf-8")):
            return True
        if getattr(self.state, "web", False):
            return self.state.check_session(self._session_token())
        return False

    def _read_body_json(self, limit=65536):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return None, "Content-Length 不合法"
        if length <= 0 or length > limit:
            return None, "请求体为空或过大"
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")), None
        except Exception:
            return None, "请求体不是合法 JSON"

    def _send_static(self, path):
        """局域网 Web 模式：按白名单从 src/ 读取静态文件（不接受任意路径）。"""
        item = WEB_STATIC.get(path)
        if not item:
            self._send_json(404, {"ok": False, "code": "not_found", "error": "not found"})
            return
        name, ctype = item
        try:
            with open(os.path.join(SRC_DIR, name), "rb") as f:
                body = f.read()
        except OSError:
            self._send_json(404, {"ok": False, "code": "not_found", "error": "not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _handle_login(self):
        st = self.state
        body, err = self._read_body_json(limit=4096)
        if err:
            self._send_json(400, {"ok": False, "code": "bad_request", "error": err})
            return
        passcode = str((body or {}).get("passcode", "")).strip()
        if not st.check_passcode(passcode):
            time.sleep(0.5)  # 放慢连续猜测
            self._send_json(401, {"ok": False, "code": "bad_passcode", "error": "访问口令不正确"})
            return
        token = st.create_session()
        cookie = "%s=%s; HttpOnly; SameSite=Lax; Path=/; Max-Age=%d" % (WEB_SESSION_COOKIE, token, WEB_SESSION_TTL)
        self._send_json(200, {"ok": True, "data": {"authenticated": True}}, [("Set-Cookie", cookie)])

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        try:
            self._handle("GET")
        except Exception as e:
            self.state.log(f"error GET {self.path}: {e!r}")
            self._send_json(500, {"ok": False, "code": "internal", "error": str(e)})

    def do_POST(self):
        try:
            self._handle("POST")
        except Exception as e:
            self.state.log(f"error POST {self.path}: {e!r}")
            self._send_json(500, {"ok": False, "code": "internal", "error": str(e)})

    # ---- 路由 ----
    def _handle(self, method):
        st = self.state
        u = urlparse(self.path)
        path = u.path.rstrip("/") or "/"
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}

        # 局域网 Web 模式（--web）：同源静态页面 + 登录会话。静态资源不含业务数据，登录前即可加载页面
        if getattr(st, "web", False):
            if method == "GET" and path in WEB_STATIC:
                self._send_static(path)
                return
            if path == "/api/session" and method == "GET":
                self._send_json(200, {"ok": True, "web": True, "authenticated": self._authed()})
                return
            if path == "/api/login" and method == "POST":
                self._handle_login()
                return
            if path == "/api/logout" and method == "POST":
                st.drop_session(self._session_token())
                self._send_json(200, {"ok": True}, [
                    ("Set-Cookie", WEB_SESSION_COOKIE + "=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"),
                ])
                return

        if not self._authed():
            self._send_json(401, {"ok": False, "code": "unauthorized", "error": "unauthorized"})
            return

        if path == "/health":
            self._send_json(200, {"ok": True, "data": {"appId": st.app_id, "pid": os.getpid()}})
            return

        if path == "/api/state" and method == "GET":
            self._send_json(200, {
                "ok": True,
                "web": st.web,
                "configured": bool(st.config),
                "db": st.public_config(),
                "cache": {
                    "efficiency": {"fetchedAt": st.eff_cache.get("fetchedAt")} if st.eff_cache else None,
                    "cost": {"fetchedAt": st.cost_cache.get("fetchedAt")} if st.cost_cache else None,
                },
                "pid": os.getpid(),
            })
            return

        if path == "/api/config" and method == "POST":
            if st.web:
                self._send_json(403, {"ok": False, "code": "read_only",
                                      "error": "局域网访问模式下请在运行服务的电脑上修改数据库连接"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 65536:
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "请求体为空或过大"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "请求体不是合法 JSON"})
                return
            cfg = {
                "host": str(body.get("host", "")).strip(),
                "port": int(body.get("port") or 3306),
                "user": str(body.get("user", "")).strip(),
                "password": str(body.get("password", "")),
                "database": str(body.get("database", "")).strip() or DEFAULT_DATABASE,
            }
            if not cfg["host"] or not cfg["user"]:
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "请填写主机和用户名"})
                return
            if not (1 <= cfg["port"] <= 65535):
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "端口不合法"})
                return
            try:
                version = test_db(cfg)
            except Exception as e:
                msg = str(e)
                if "Access denied" in msg:
                    msg = "账号或密码错误（Access denied）"
                elif "Unknown database" in msg:
                    msg = "数据库不存在（Unknown database）"
                elif "timed out" in msg or "Can't connect" in msg or "Connection refused" in msg:
                    msg = "无法连接数据库服务，请检查地址、端口和网络：" + msg[:160]
                self._send_json(400, {"ok": False, "code": "db", "error": msg})
                return
            old = st.public_config()
            st.save_config(cfg)
            if old != st.public_config():
                st.eff_cache = None
                st.cost_cache = None
                for p in (st.eff_path, st.cost_path):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            self._send_json(200, {"ok": True, "data": {"version": version, "db": st.public_config()}})
            return

        if path == "/api/efficiency" and method == "GET":
            refresh = q.get("refresh") in ("1", "true", "yes")
            try:
                cache = st.get_efficiency(refresh=refresh)
            except LookupError:
                self._send_json(200, {"ok": False, "code": "unconfigured", "error": "尚未配置数据库连接"})
                return
            except Exception as e:
                self._send_json(200, {"ok": False, "code": "db", "error": "拉取问诊数据失败：" + str(e)[:300]})
                return
            latest_day = (cache.get("dataMaxStart") or "")[:10]
            frm = q.get("from") or latest_day
            to = q.get("to") or latest_day
            if not DATE_RE.match(frm or "") or not DATE_RE.match(to or ""):
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "日期格式应为 YYYY-MM-DD"})
                return
            if frm > to:
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "开始日期不能晚于结束日期"})
                return
            org = q.get("org") or "ALL"
            mode = q.get("mode") or "ALL"
            ch = q.get("channel") or "ALL"
            res = compute_efficiency(cache, frm, to, org, mode, ch)
            res.update({
                "ok": True,
                "meta": {
                    "fetchedAt": cache.get("fetchedAt"),
                    "dataMaxStart": cache.get("dataMaxStart"),
                    "dataMaxCreated": cache.get("dataMaxCreated"),
                    "dataMinStart": cache.get("dataMinStart"),
                    "latestDay": latest_day,
                },
                "filters": {"from": frm, "to": to, "org": org, "mode": mode, "channel": ch},
                "note": "数据源：业务库 rz_health_inquiry.inquiry（问诊）+ inquiry_rx（处方订单状态）+ rz_health_order.orders（支付金额）实时聚合，排除名称含「测试」的渠道。问诊时长 = finish_date − gmt_created。漏斗口径：总单量 → 已开方（rx_status=1）→ 支付成功（已下单，inquiry_rx.order_status∈{1,2}）；已开方后订单状态含 待支付（order_status=0）/ 已取消（order_status=-1）（按问诊优先取支付成功状态，均计入未支付流失）。对比口径：≤7 天按上周同期（前移 7 天）、>7 天按上月同期（自然月对齐）；缓存未覆盖时不显示。口径：互联网医院按 inquiry.agency 与 SaaS 租户（rz_ih_hospital.sys_tenant）归一，仅含桃子、睿择、一线（固生堂及其他排除）；问诊模式按 consultation_mode 归一：1 问诊购药 / 2 带药问诊 → 先医后药，3 便捷购药 / 5 商城购药 → 便捷用药，4 组合购药 → 组合，0 其他不计入。"
            })
            self._send_json(200, res)
            return

        if path == "/api/cost" and method == "GET":
            refresh = q.get("refresh") in ("1", "true", "yes")
            try:
                cache = st.get_cost(refresh=refresh)
            except LookupError:
                self._send_json(200, {"ok": False, "code": "unconfigured", "error": "尚未配置数据库连接"})
                return
            except Exception as e:
                self._send_json(200, {"ok": False, "code": "db", "error": "拉取动销数据失败：" + str(e)[:300]})
                return
            month_s = q.get("month") or str(cache["latestMonth"])
            if not MONTH_RE.match(month_s):
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "月份格式应为 YYYYMM"})
                return
            month = int(month_s)
            if month not in cache["months"]:
                self._send_json(400, {"ok": False, "code": "bad_request", "error": f"该月份无数据，可选：{cache['months']}"})
                return
            ot = q.get("orderType") or "先医后药"
            try:
                threshold = float(q.get("threshold") or 0.6)
            except ValueError:
                threshold = 0.6
            threshold = min(0.99, max(0.0, threshold))
            res = compute_cost(cache, month, ot, threshold)
            res.update({
                "ok": True,
                "meta": {
                    "fetchedAt": cache.get("fetchedAt"),
                    "months": cache["months"],
                    "latestMonth": cache["latestMonth"],
                    "latestMinTime": cache.get("latestMinTime"),
                    "latestMaxTime": cache.get("latestMaxTime"),
                },
                "note": "数据源：业务库 rz_health_order.orders + order_item + rz_health_inquiry.inquiry 实时聚合（支付成功/已完成订单 order_status∈{1,2}，排除名称含「测试」的渠道）。成本率口径：Σ采购额（order_item.total_origin_amount）÷ Σ商品总金额（order_item.total_amount）；采购价为 0 的明细行按原值计入（可能拉低当日/当月成本率）。医生联动（doctorLink）固定取最新月 · 先医后药，医生取问诊处方医生 inquiry.doctor_name（与 order_rx.docker_name 一致）。风险类型取 rz_health_goods.formulary_goods.risk_label。月度趋势覆盖最近 6 个自然月；最新月份按有效业务日截止（当前 2026-12-09）。",
            })
            self._send_json(200, res)
            return

        if path == "/api/web/status" and method == "GET":
            # 仅 NewMax 窗口本地服务（Bearer）可用；局域网 Web 模式下禁止查看口令/控制开关
            if st.web:
                self._send_json(403, {"ok": False, "code": "read_only",
                                      "error": "局域网访问模式下不能控制服务开关"})
                return
            self._send_json(200, {"ok": True, "data": web_service_status(st.data_dir)})
            return

        if path in ("/api/web/start", "/api/web/stop") and method == "POST":
            if st.web:
                self._send_json(403, {"ok": False, "code": "read_only",
                                      "error": "局域网访问模式下不能控制服务开关"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                length = 0
            if length > 4096:
                self._send_json(400, {"ok": False, "code": "bad_request", "error": "请求体过大"})
                return
            with st.web_ctl_lock:
                try:
                    if path == "/api/web/start":
                        data = start_web_service(st.data_dir, log=st.log)
                    else:
                        data = stop_web_service(st.data_dir, log=st.log)
                except Exception as e:
                    self._send_json(500, {"ok": False, "code": "web_ctl",
                                          "error": str(e)[:300] or "局域网服务控制失败"})
                    return
            self._send_json(200, {"ok": True, "data": data})
            return

        if path == "/api/shutdown" and method == "POST":
            self._send_json(200, {"ok": True, "data": {"stopping": True, "pid": os.getpid()}})
            threading.Thread(target=_shutdown_later, args=(self.server,), daemon=True).start()
            return

        self._send_json(404, {"ok": False, "code": "not_found", "error": "not found"})


class _BoardHTTPServer(ThreadingHTTPServer):
    """本地服务 HTTP 服务器。

    在 Windows 上，SO_REUSEADDR 允许端口被重复绑定，会掩盖“端口已被占用”，
    因此 Windows 关闭 allow_reuse_address，让端口冲突可靠地报 EADDRINUSE。
    """
    daemon_threads = True
    allow_reuse_address = (os.name != "nt")


def _shutdown_later(server):
    time.sleep(0.2)
    try:
        server.shutdown()
    except Exception:
        pass


# ----------------------------------------------------------------------------
# 启动 / 停止
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# 局域网 Web 服务控制（供 NewMax 窗口内的「局域网访问」开关调用）
# ----------------------------------------------------------------------------
def _read_web_conn(web_dir):
    info = read_json(os.path.join(web_dir, "web_connection.json"))
    if not isinstance(info, dict) or not info.get("baseUrl") or not info.get("token"):
        return None
    return info


def _web_health(base_url, token, timeout=1.5):
    """用 Web 服务的 Bearer token 请求 /health；通过返回 True。"""
    if not base_url or not token:
        return False
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/health",
                                     headers={"Authorization": "Bearer " + token})
        with _LOCAL_OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return bool(data and data.get("ok"))
    except Exception:
        return False


def acquire_singleton_lock(lock_path, wait=3.0):
    """获取数据目录级单例文件锁（进程存活期间持有，退出时由操作系统释放）。

    POSIX 使用 fcntl.flock；Windows 没有 fcntl，使用 msvcrt.locking 锁定文件首字节。
    成功返回加锁的文件描述符；等待 wait 秒仍被占用则返回 None。
    """
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    if fcntl is None and os.fstat(fd).st_size == 0:
        os.write(fd, b" " * 16)  # msvcrt.locking 需要文件里存在可锁定的字节
    deadline = time.time() + wait
    while True:
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:  # pragma: no cover - Windows
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return fd
        except OSError:
            if time.time() >= deadline:
                try:
                    os.close(fd)
                except OSError:
                    pass
                return None
            time.sleep(0.1)


def write_lock_pid(lock_fd, pid):
    """把当前进程 pid 写入锁文件（尽力而为；Windows 不截断文件，避免影响首字节锁）。"""
    try:
        data = str(int(pid)).encode("ascii")
        if fcntl is not None:
            os.ftruncate(lock_fd, 0)
            os.lseek(lock_fd, 0, os.SEEK_SET)
            os.write(lock_fd, data)
        else:  # pragma: no cover - Windows
            os.lseek(lock_fd, 0, os.SEEK_SET)
            os.write(lock_fd, data.ljust(16, b" ")[:16])
    except OSError:
        pass


def _pid_alive(pid):
    """跨平台判断进程是否存活（Windows 上不能用 os.kill(pid, 0)：它会终止目标进程）。"""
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


def ensure_web_dir(app_data, log=None):
    """首次开启时初始化 <appData>/web：复制数据库连接与现有缓存、生成访问口令（不覆盖已有文件）。"""
    app_data = os.path.abspath(app_data)
    web_dir = os.path.join(app_data, "web")
    os.makedirs(web_dir, exist_ok=True)
    try:
        os.chmod(web_dir, 0o700)
    except OSError:
        pass
    inherited = []
    for name in ("config.json", "cache_efficiency.json.gz", "cache_cost.json.gz"):
        src = os.path.join(app_data, name)
        dst = os.path.join(web_dir, name)
        if os.path.exists(src) and not os.path.exists(dst):
            shutil.copy2(src, dst)
            if name == "config.json":
                try:
                    os.chmod(dst, 0o600)
                except OSError:
                    pass
            inherited.append(name)
    auth_path = os.path.join(web_dir, "web_auth.json")
    auth = read_json(auth_path) or {}
    passcode = str(auth.get("passcode") or "").strip()
    if not passcode:
        passcode = generate_passcode()
        write_json_atomic(auth_path, {"passcode": passcode, "updatedAt": int(time.time())}, 0o600)
    if inherited and log:
        log("web dir initialized: " + ", ".join(inherited))
    return web_dir, passcode


def web_service_status(app_data):
    """局域网 Web 服务状态（含局域网地址与访问口令；仅窗口模式本地接口调用）。"""
    web_dir = os.path.join(os.path.abspath(app_data), "web")
    info = _read_web_conn(web_dir)
    running = False
    port = WEB_DEFAULT_PORT
    if info:
        try:
            port = urlparse(info["baseUrl"]).port or WEB_DEFAULT_PORT
        except Exception:
            port = WEB_DEFAULT_PORT
        running = _web_health(info.get("baseUrl", ""), info.get("token", ""))
    auth = read_json(os.path.join(web_dir, "web_auth.json")) or {}
    lan = lan_ipv4()
    return {
        "running": running,
        "port": port,
        "localUrl": "http://127.0.0.1:%d/" % port,
        "lanIp": lan,
        "lanUrl": ("http://%s:%d/" % (lan, port)) if lan else None,
        "passcode": auth.get("passcode") or None,
        "pid": info.get("pid") if running else None,
    }


def start_web_service(app_data, port=WEB_DEFAULT_PORT, log=None):
    """在后台启动局域网 Web 服务（独立进程会话，不随窗口关闭而退出），等待健康检查通过后返回状态。"""
    app_data = os.path.abspath(app_data)
    web_dir, _passcode = ensure_web_dir(app_data, log)
    cur = web_service_status(app_data)
    if cur.get("running"):
        return cur
    # 清理陈旧连接文件（记录的进程已不存在）
    conn_path = os.path.join(web_dir, "web_connection.json")
    stale = read_json(conn_path)
    if stale and not _pid_alive(stale.get("pid", -1)):
        try:
            os.remove(conn_path)
        except OSError:
            pass
    server_py = os.path.join(ROOT_DIR, "backend", "server.py")
    log_path = os.path.join(web_dir, "server.log")
    if os.name == "nt":  # pragma: no cover - Windows：独立进程组并脱离控制台，关闭窗口后仍运行
        extra_kw = {"creationflags": (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                      | getattr(subprocess, "DETACHED_PROCESS", 0))}
    else:
        extra_kw = {"start_new_session": True}
    with open(log_path, "ab") as lf:
        proc = subprocess.Popen(
            [sys.executable, server_py, "--web", "--host", "0.0.0.0",
             "--port", str(int(port)), "--data-dir", web_dir],
            stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
            cwd=ROOT_DIR, close_fds=True, **extra_kw,
        )
    # 后台回收子进程退出码，避免僵尸进程与 Popen 资源告警
    threading.Thread(target=proc.wait, name="web-proc-reaper", daemon=True).start()
    deadline = time.time() + 10.0
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        info = _read_web_conn(web_dir)
        if info and _web_health(info.get("baseUrl", ""), info.get("token", "")):
            st = web_service_status(app_data)
            if st.get("running"):
                return st
        time.sleep(0.15)
    # 启动失败：读取日志尾部给出可读原因
    tail = ""
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 2000))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        pass
    if "已被占用" in tail:
        reason = "端口 %d 已被占用（可能已有另一个程序在使用），请关闭占用端口的程序后重试" % int(port)
    elif proc.poll() is not None:
        reason = "局域网服务启动后意外退出，请查看 %s" % log_path
    else:
        try:
            proc.terminate()
        except Exception:
            pass
        reason = "局域网服务启动超时，请查看 %s" % log_path
    if log:
        log("web start failed: " + reason)
    raise RuntimeError(reason)


def stop_web_service(app_data, log=None):
    """停止局域网 Web 服务并等待其退出。"""
    web_dir = os.path.join(os.path.abspath(app_data), "web")
    info = _read_web_conn(web_dir)
    if not info:
        return web_service_status(app_data)
    do_stop(web_dir, log or (lambda m: None), web=True)
    deadline = time.time() + 3.0
    while time.time() < deadline:
        st = web_service_status(app_data)
        if not st.get("running"):
            return st
        time.sleep(0.1)
    try:
        os.kill(int(info.get("pid")), signal.SIGTERM)
    except Exception:
        pass
    time.sleep(0.4)
    return web_service_status(app_data)


def do_stop(data_dir, log, web=False):
    conn_path = os.path.join(data_dir, "web_connection.json" if web else "connection.json")
    info = read_json(conn_path)
    if not info:
        log("no connection.json found; nothing to stop")
        return 0
    ok = False
    try:
        req = urllib.request.Request(
            info["baseUrl"] + "/api/shutdown", method="POST", data=b"{}",
            headers={"Authorization": "Bearer " + info["token"], "Content-Type": "application/json"})
        with _LOCAL_OPENER.open(req, timeout=5) as resp:
            resp.read()
            ok = True
    except Exception as e:
        log(f"shutdown request failed: {e}")
    if not ok:
        try:
            os.kill(int(info["pid"]), signal.SIGTERM)
            ok = True
        except Exception as e:
            log(f"kill failed: {e}")
    # 等连接文件被清理（最多 ~4 秒）
    for _ in range(40):
        if not os.path.exists(conn_path):
            break
        time.sleep(0.1)
    log("stopped" if ok else "stop failed")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description="医生运营看板本地数据服务")
    ap.add_argument("--data-dir", default=os.environ.get("NEWMAX_APP_DATA_DIR", ""))
    ap.add_argument("--stop", action="store_true", help="停止正在运行的服务")
    ap.add_argument("--web", action="store_true", help="局域网 Web 模式：同源托管页面并允许同网段浏览器经访问口令使用")
    ap.add_argument("--host", default="", help="监听地址（--web 默认 0.0.0.0，否则 127.0.0.1）")
    ap.add_argument("--port", type=int, default=0, help="监听端口（--web 默认 8765，否则系统随机）")
    ap.add_argument("--passcode", default="", help="局域网访问口令（--web 可选；否则读 <dataDir>/web_auth.json）")
    args, _unknown = ap.parse_known_args()

    data_dir = os.path.abspath(args.data_dir or os.environ.get("NEWMAX_APP_DATA_DIR", ""))
    if not data_dir:
        print("data-dir is required", file=sys.stderr)
        sys.exit(2)
    os.makedirs(data_dir, exist_ok=True)

    def log(msg):
        print(f"[{now_str()}] {msg}", flush=True)

    if args.stop:
        sys.exit(do_stop(data_dir, log, web=args.web))

    app_id = os.environ.get("NEWMAX_APP_ID") or APP_ID_FALLBACK

    # 单例锁（随进程存活持有文件锁）；Web 模式用独立的锁文件，可与 NewMax 窗口服务并行运行
    lock_path = os.path.join(data_dir, "service_web.lock" if args.web else "service.lock")
    lock_fd = acquire_singleton_lock(lock_path, wait=3.0)
    if lock_fd is None:
        log("another instance already holds the lock; exiting")
        sys.exit(0)
    write_lock_pid(lock_fd, os.getpid())

    state = AppState(data_dir, app_id, log, web=args.web)
    Handler.state = state

    if args.web:
        # 局域网访问口令：--passcode / 环境变量优先，否则读 <dataDir>/web_auth.json；首次自动生成并保存（0600）
        auth_path = os.path.join(data_dir, "web_auth.json")
        auth = read_json(auth_path) or {}
        passcode = str(args.passcode or os.environ.get("DOCTORBOARD_PASSCODE") or auth.get("passcode") or "").strip()
        if not passcode:
            passcode = generate_passcode()
        state.set_passcode(passcode)
        if auth.get("passcode") != passcode:
            try:
                write_json_atomic(auth_path, {"passcode": passcode, "updatedAt": int(time.time())}, 0o600)
            except OSError as e:
                log(f"warn: write web_auth.json failed: {e}")

    # NewMax 窗口模式：随机端口仅监听 127.0.0.1；--web 模式：默认 0.0.0.0:8765
    bind_host = args.host or ("0.0.0.0" if args.web else "127.0.0.1")
    bind_port = args.port or (WEB_DEFAULT_PORT if args.web else 0)
    if not (0 <= bind_port <= 65535):
        print("port must be between 0 and 65535", file=sys.stderr)
        sys.exit(2)
    try:
        server = _BoardHTTPServer((bind_host, bind_port), Handler)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            log(f"端口 {bind_port} 已被占用：可能已有另一个局域网服务在运行（可先执行 --stop，或用 --port 换端口）")
        else:
            log(f"无法监听 {bind_host}:{bind_port}：{e}")
        sys.exit(3)
    server.daemon_threads = True
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    conn_path = os.path.join(data_dir, "web_connection.json" if args.web else "connection.json")
    conn_info = {"appId": app_id, "pid": os.getpid(), "baseUrl": base_url, "token": state.token}
    write_json_atomic(conn_path, conn_info, 0o600)
    log(f"service listening on {bind_host}:{port} (pid={os.getpid()}, data_dir={data_dir}, web={bool(args.web)})")
    if args.web:
        lan = lan_ipv4()
        log(f"[web] 本机访问:   {base_url}/")
        if bind_host in ("0.0.0.0", "::") and lan:
            log(f"[web] 局域网访问: http://{lan}:{port}/")
        log(f"[web] 访问口令:   {state.passcode}（保存在 {os.path.join(data_dir, 'web_auth.json')}，0600）")

    stop_evt = threading.Event()

    def on_signal(signum, _frame):
        log(f"signal {signum} received, shutting down")
        stop_evt.set()
        threading.Thread(target=_shutdown_later, args=(server,), daemon=True).start()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    # 若配置已存在，后台预热缓存（失败仅记日志，不影响服务）
    def warmup():
        if not state.config:
            return
        try:
            state.get_efficiency()
        except Exception as e:
            log(f"warmup efficiency failed: {e}")
        try:
            state.get_cost()
        except Exception as e:
            log(f"warmup cost failed: {e}")

    if state.config:
        threading.Thread(target=warmup, daemon=True).start()

    try:
        server.serve_forever(poll_interval=0.3)
    finally:
        try:
            cur = read_json(conn_path)
            if cur and cur.get("pid") == os.getpid() and cur.get("token") == state.token:
                os.remove(conn_path)
        except OSError:
            pass
        log("service exited")


if __name__ == "__main__":
    main()
