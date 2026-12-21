#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""业务库真实数据核对（只读，2026-12-21 数据源变更后）。

数据源：业务库 rz_health_inquiry / rz_health_order / rz_ih_hospital（替代原 bi_analysis 聚合表）。
核对两项：
  1. 接诊效率漏斗：业务库 SQL 直查 vs 本地效率缓存 compute_efficiency（15 列缓存）；
  2. 成本率与医生联动：业务库 SQL 直查（最新月 · 先医后药）vs 本地成本缓存 compute_cost，
     并统计成本侧医生（doctorLink）与问诊侧医生（医生榜）的姓名匹配率。

用法（应用根目录；macOS 用自带运行时 backend/runtime/python/bin/python3.13，或系统 python3）：
    backend/runtime/python/bin/python3.13 scripts/verify_real_data.py
    backend/runtime/python/bin/python3.13 scripts/verify_real_data.py --from 2026-12-03 --to 2026-12-09
    backend/runtime/python/bin/python3.13 scripts/verify_real_data.py --data-dir /path/to/appData

默认 data-dir：~/.newmax/app-data/app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de-528f959c-6a7a-44db-83c6-f74f9e7033c4
只读：不写库、不改缓存（连接配置从 <data-dir>/config.json 读取，脚本内不含凭据）。
退出码：0 全部一致；1 有差异/待刷新；2 数据库不可达或未配置。
"""
import argparse
import datetime
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
if str(ROOT / "backend" / "vendor") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend" / "vendor"))
import server  # noqa: E402

DEFAULT_DATA_DIR = os.path.expanduser(
    "~/.newmax/app-data/app-4b00ea76-2f43-48dc-96dd-e2ecd5c542de-528f959c-6a7a-44db-83c6-f74f9e7033c4")


def _pct(a, b):
    return round(100.0 * a / b, 1) if b else None


EFF_DIRECT_BASE = (
    "SELECT DATE_FORMAT(s.gmt_created, '%%Y-%%m-%%d'), s.agency, COALESCE(s.saas_hospital_tenant_id, ''), "
    "COALESCE(s.consultation_mode, 0), COUNT(*), SUM(s.rx_status = 1) "
    "FROM rz_health_inquiry.inquiry s FORCE INDEX (idx_gmt_created) "
    "WHERE s.gmt_created >= %s AND s.gmt_created < %s "
    "AND COALESCE(s.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY 1, 2, 3, 4"
)
EFF_DIRECT_RX = (
    "SELECT DATE_FORMAT(x.gmt_created, '%%Y-%%m-%%d'), x.agency, x.tenant, x.cmode, "
    "SUM(x.paid), SUM(x.waitpay), SUM(x.cancel) FROM ("
    "SELECT s.inquiry_no, s.gmt_created, s.agency, COALESCE(s.saas_hospital_tenant_id, '') tenant, "
    "COALESCE(s.consultation_mode, 0) cmode, "
    "CASE WHEN MAX(r.order_status IN (1, 2)) = 1 THEN 1 ELSE 0 END paid, "
    "CASE WHEN MAX(r.order_status IN (1, 2)) = 0 AND MAX(r.order_status = 0) = 1 THEN 1 ELSE 0 END waitpay, "
    "CASE WHEN MAX(r.order_status IN (1, 2)) = 0 AND MAX(r.order_status = 0) = 0 "
    "AND MAX(r.order_status = -1) = 1 THEN 1 ELSE 0 END cancel "
    "FROM rz_health_inquiry.inquiry s FORCE INDEX (idx_gmt_created) "
    "JOIN rz_health_inquiry.inquiry_rx r ON r.inquiry_no = s.inquiry_no "
    "WHERE s.gmt_created >= %s AND s.gmt_created < %s "
    "AND COALESCE(s.channel_name, '') NOT LIKE '%%测试%%' "
    "GROUP BY 1, 2, 3, 4, 5) x "
    "GROUP BY 1, 2, 3, 4"
)
COST_DIRECT = (
    "SELECT COUNT(*), COALESCE(SUM(i.total_amount), 0), COALESCE(SUM(i.total_origin_amount), 0), "
    "SUM(CASE WHEN i.total_origin_amount > i.total_amount AND i.total_amount > 0 THEN 1 ELSE 0 END) "
    "FROM rz_health_order.orders o FORCE INDEX (idx_gmt_created) "
    "JOIN rz_health_order.order_item i ON i.order_no = o.order_no "
    "WHERE o.gmt_created >= %s AND o.gmt_created < %s "
    "AND o.order_status IN (1, 2) AND o.order_type = 1 "
    "AND COALESCE(o.channel_name, '') NOT LIKE '%%测试%%'"
)


def main():
    ap = argparse.ArgumentParser(description="医生运营看板 · 业务库真实数据核对（只读）")
    ap.add_argument("--data-dir", default=DEFAULT_DATA_DIR)
    ap.add_argument("--from", dest="frm", default=None)
    ap.add_argument("--to", dest="to", default=None)
    args = ap.parse_args()

    cfg_path = os.path.join(args.data_dir, "config.json")
    cfg = server.read_json(cfg_path)
    if not cfg:
        print("未找到数据库连接配置：%s（请先在应用内完成连接设置）" % cfg_path)
        return 2
    try:
        conn = server.db_connect(cfg)
        cur = conn.cursor()
        cur.execute("SELECT VERSION()")
        print("数据库连接成功：%s:%s / %s（MySQL %s）" % (cfg.get("host"), cfg.get("port"), cfg.get("database"), cur.fetchone()[0]))
    except Exception as e:
        print("数据库不可达（%s:%s）：%s" % (cfg.get("host"), cfg.get("port"), e))
        return 2

    ok = True
    try:
        eff_path = os.path.join(args.data_dir, "cache_efficiency.json.gz")
        cost_path = os.path.join(args.data_dir, "cache_cost.json.gz")
        eff_cache = server.read_gz(eff_path) if os.path.exists(eff_path) else None
        cost_cache = server.read_gz(cost_path) if os.path.exists(cost_path) else None

        if args.frm and args.to:
            frm, to = args.frm, args.to
        else:
            latest = None
            if eff_cache and eff_cache.get("dataMaxStart"):
                latest = str(eff_cache["dataMaxStart"])[:10]
            else:
                cur.execute("SELECT MAX(gmt_created) FROM rz_health_inquiry.inquiry")
                mx = cur.fetchone()[0]
                latest = str(mx)[:10] if mx else datetime.date.today().isoformat()
            to = latest
            frm = (datetime.date.fromisoformat(to) - datetime.timedelta(days=6)).isoformat()
        end_excl = (datetime.date.fromisoformat(to) + datetime.timedelta(days=1)).isoformat()

        # ---------- 1. 接诊效率（先医后药 · 互联网医院口径） ----------
        print("\n== 1. 接诊效率漏斗核对（先医后药 · 互联网医院口径）：%s ~ %s ==" % (frm, to))
        tenant_map = server.load_tenant_map(cfg)
        cur.execute(EFF_DIRECT_BASE, (frm, end_excl))
        sql_days = {}
        for r in cur.fetchall():
            org = server.hospital_name_of(r[1], r[2], tenant_map)
            mode = server.norm_consult_mode(r[3])
            if org not in server.EFF_HOSPITALS or mode != "先医后药":
                continue
            key = (str(r[0]), org)
            t = sql_days.setdefault(key, [0, 0])
            t[0] += int(r[4] or 0); t[1] += int(r[5] or 0)
        cur.execute(EFF_DIRECT_RX, (frm, end_excl))
        sql_rx = {}
        for r in cur.fetchall():
            org = server.hospital_name_of(r[1], r[2], tenant_map)
            mode = server.norm_consult_mode(r[3])
            if org not in server.EFF_HOSPITALS or mode != "先医后药":
                continue
            key = (str(r[0]), org)
            t = sql_rx.setdefault(key, [0, 0, 0])
            t[0] += int(r[4] or 0); t[1] += int(r[5] or 0); t[2] += int(r[6] or 0)
        sql_f = {"total": 0, "rx": 0, "paid": 0, "waitpay": 0, "cancel": 0}
        sql_org = {}
        for key, (n, rx) in sql_days.items():
            org = key[1]
            p, w, c = sql_rx.get(key, (0, 0, 0))
            sql_f["total"] += n; sql_f["rx"] += rx; sql_f["paid"] += p
            sql_f["waitpay"] += w; sql_f["cancel"] += c
            so = sql_org.setdefault(org, 0)
            sql_org[org] = so + n
        print("SQL 直查：", sql_f, " 按互联网医院：", dict(sorted(sql_org.items(), key=lambda kv: -kv[1])))
        print("  SQL 拆分（占已开方）：支付成功 %s%% · 待支付 %s%% · 已取消 %s%%" % (
            _pct(sql_f["paid"], sql_f["rx"]), _pct(sql_f["waitpay"], sql_f["rx"]), _pct(sql_f["cancel"], sql_f["rx"])))

        if not eff_cache or not eff_cache.get("rows"):
            print("  [缓存] 未找到效率缓存，请先在应用窗口点「刷新数据」")
            ok = False
        elif eff_cache.get("schema") != server.EFF_SCHEMA:
            print("  [待刷新] 效率缓存 schema=%s ≠ 当前 %s → 请在接诊效率页点「刷新数据」重建后重跑" % (
                eff_cache.get("schema"), server.EFF_SCHEMA))
            ok = False
        else:
            res = server.compute_efficiency(eff_cache, frm, to, "ALL", "先医后药", "ALL")
            f = res.get("funnel") or {}
            steps = {x["key"]: x["value"] for x in f.get("steps", [])}
            ex = f.get("extra") or {}
            print("  缓存（schema=%s，fetchedAt=%s）compute_efficiency：" % (
                eff_cache.get("schema"),
                datetime.datetime.fromtimestamp(eff_cache["fetchedAt"]).strftime("%m-%d %H:%M:%S")))
            print("    kpi.total=%s rx=%s funnel.steps=%s extra=%s" % (
                res["kpi"]["total"], steps.get("rx"), steps, ex))
            checks = [
                ("总单量", res["kpi"]["total"], sql_f["total"]),
                ("已开方", steps.get("rx"), sql_f["rx"]),
                ("支付成功", steps.get("paid"), sql_f["paid"]),
                ("待支付", ex.get("waitpay"), sql_f["waitpay"]),
                ("已取消", ex.get("cancel"), sql_f["cancel"]),
            ]
            if not f.get("hasPaid"):
                checks = [x for x in checks if x[0] in ("总单量", "已开方")]
            for name, got, want in checks:
                flag = "OK" if got == want else "MISMATCH"
                if got != want:
                    ok = False
                print("    %-22s %s（缓存=%s，SQL=%s）" % (name, flag, got, want))
            org_cache = {x["org"]: x["n"] for x in res.get("byOrg", [])}
            for org in sorted(set(org_cache) | set(sql_org)):
                got, want = org_cache.get(org, 0), sql_org.get(org, 0)
                if got != want:
                    ok = False
                    print("    医院 %-8s MISMATCH（缓存=%s，SQL=%s）" % (org, got, want))
                else:
                    print("    医院 %-8s OK（%s 单）" % (org, got))

        # ---------- 2. 成本率 + 医生联动 ----------
        print("\n== 2. 成本率核对（最新月 · 先医后药）与医生 × 成本率匹配 ==")
        if not cost_cache or not cost_cache.get("salesFacts"):
            print("  [缓存] 未找到成本率缓存，请先在「先医后药成本率」页点「刷新数据」")
            ok = False
        elif cost_cache.get("schema") != server.COST_SCHEMA:
            print("  [待刷新] 成本缓存 schema=%s ≠ 当前 %s → 请在成本率页点「刷新数据」重建后重跑" % (
                cost_cache.get("schema"), server.COST_SCHEMA))
            ok = False
        else:
            latest = int(cost_cache["latestMonth"])
            start, end = server.month_bounds(latest)
            eff_day = cost_cache.get("latestEffectiveDay")
            if eff_day:
                try:
                    end = (datetime.date.fromisoformat(str(eff_day)[:10]) + datetime.timedelta(days=1)).isoformat()
                except ValueError:
                    pass
            cur.execute(COST_DIRECT, (start, end))
            c = cur.fetchone()
            sql_c = {"n": int(c[0] or 0), "sales": round(float(c[1] or 0), 2),
                     "purchase": round(float(c[2] or 0), 2),
                     "cost": round(100.0 * float(c[2] or 0) / float(c[1]), 1) if c[1] else None,
                     "gt1n": int(c[3] or 0)}
            res = server.compute_cost(cost_cache, latest, "先医后药", 0.6)
            k = res["kpi"]
            print("  月份 %s；SQL 直查：%s" % (latest, sql_c))
            print("  缓存 KPI：sales=%s purchase=%s cost=%s n=%s gt1n=%s" % (
                k["sales"], k["purchase"], k["cost"], k["n"], k["gt1n"]))
            for name, got, want in [
                ("销售额", k["sales"], sql_c["sales"]),
                ("采购额", k["purchase"], sql_c["purchase"]),
                ("成本率", k["cost"], sql_c["cost"]),
                ("行数", k["n"], sql_c["n"]),
                (">100% 异常行", k["gt1n"], sql_c["gt1n"]),
            ]:
                flag = "OK" if got == want else "MISMATCH"
                if got != want:
                    ok = False
                print("    %-16s %s（缓存=%s，SQL=%s）" % (name, flag, got, want))

            dl = res.get("doctorLink") or {}
            dl_docs = {x["doc"] for x in dl.get("doctors", []) if x.get("doc")}
            print("  doctorLink：available=%s month=%s orderType=%s 医生数=%d" % (
                dl.get("available"), dl.get("month"), dl.get("orderType"), len(dl_docs)))
            eff_docs = set()
            if eff_cache and eff_cache.get("rows"):
                for r in eff_cache["rows"]:
                    if frm <= r[0] <= to and r[3] == "先医后药" and r[4]:
                        eff_docs.add(r[4])
            matched = eff_docs & dl_docs
            print("  医生匹配率（问诊侧近 7 天先医后药 vs 成本侧最新月先医后药）：%d/%d = %s%%" % (
                len(matched), len(eff_docs), _pct(len(matched), len(eff_docs))))
            only_eff = sorted(eff_docs - dl_docs)
            only_cost = sorted(dl_docs - eff_docs)
            print("    问诊侧未匹配（%d）：%s" % (len(only_eff), "、".join(only_eff[:30]) or "无"))
            print("    成本侧未匹配（%d）：%s" % (len(only_cost), "、".join(only_cost[:30]) or "无"))
            if not dl.get("available"):
                ok = False
                print("    [待刷新] 成本缓存缺少 byDoctor（医生联动数据）")
    finally:
        try:
            conn.close()
        except Exception:
            pass

    print("\n核对结果：%s" % ("全部一致 OK" if ok else "存在差异 / 待刷新（见上方 MISMATCH 或 [待刷新]）"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
