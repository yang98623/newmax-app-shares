# -*- coding: utf-8 -*-
"""医生运营看板 · 离线单元测试。

- 只用 Python 标准库 unittest + 合成缓存，不连接 MySQL、不依赖 NewMax 运行时。
- 被测对象：backend/server.py 中的纯函数（compute_efficiency / compute_cost /
  _prev_range / _build_eff_actions / cost_cache_is_current / build_cost_cache / AppState 缓存校验）。

运行（在应用根目录；macOS 用应用自带运行时，Windows/Linux 先执行 scripts/setup_runtime.py 后用 backend/.venv）：
    backend/runtime/python/bin/python3 -m unittest discover -s tests -v
"""

import datetime
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(ROOT, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import server  # noqa: E402


# ---------------------------------------------------------------------------
# 合成数据构造
# ---------------------------------------------------------------------------
def eff_row(day, org, channel, mode, doc, n, rx, od, abn=0, fdone=None, dur_s=None, amt=0.0,
            paid=None, waitpay=None, cancel=None):
    """构造一行问诊缓存。

    paid 为 None → 旧 12 列行 [d, org, ch, mode, doc, n, rx, od, abn, fdone, dur, amt]；
    paid 非 None → 新 15 列行，追加 [paid, waitpay, cancel]（来自 order_status）。
    """
    if fdone is None:
        fdone = n
    if dur_s is None:
        dur_s = fdone * 600
    row = [day, org, channel, mode, doc, n, rx, od, abn, fdone, dur_s, amt]
    if paid is not None:
        row += [paid, waitpay or 0, cancel or 0]
    return row


def eff_cache(rows, hour_rows=None):
    return {
        "schema": server.EFF_SCHEMA,
        "fetchedAt": 1_700_000_000.0,
        "fromMonth": 202612,
        "dataMaxStart": "2026-12-12 10:00:00",
        "dataMaxCreated": "2026-12-12 10:00:00",
        "dataMinStart": "2026-12-09 00:00:00",
        "rows": rows,
        "hourRows": hour_rows or [],
    }


def base_rows(with_paid=False):
    """当前期 2026-12-11~12（2 天）两人：张三 100 单 / 李四 50 单；上周同期 2026-12-04~05：张三 80 / 李四 40。

    当前期合计：总单 150、已开方 85、已下单 63、超时 2；上周同期合计：总单 120、已开方 64、已下单 50。
    新 15 列下当前期：支付成功 61、待支付 18、已取消 6。
    """
    def extra(paid, waitpay, cancel):
        return dict(paid=paid, waitpay=waitpay, cancel=cancel) if with_paid else {}

    return [
        eff_row("2026-12-11", "睿择", "人保财", "先医后药", "张三", 100, 60, 45, 0, 100, 60000, 9000,
                **extra(44, 12, 4)),
        eff_row("2026-12-12", "桃子", "大地保险", "先医后药", "李四", 50, 25, 18, 2, 48, 28800, 4000,
                **extra(17, 6, 2)),
        eff_row("2026-12-04", "睿择", "人保财", "先医后药", "张三", 80, 40, 30, 0, 80, 48000, 7200,
                **extra(29, 10, 5)),
        eff_row("2026-12-05", "桃子", "大地保险", "先医后药", "李四", 40, 24, 20, 0, 40, 24000, 3600,
                **extra(20, 3, 1)),
    ]


def cost_cache():
    """合成动销缓存（2026-10）：
    - 先医后药：渠道A 销售额 1000 / 采购 500（50%），渠道B 销售额 1000 / 采购 700（70%），整体 60%。
    - 组合商品：渠道A 销售额 500 / 采购 150（30%）。
    """
    facts = [
        # [month, ot, date, channel, project, hospital, n, sales, qty, purchase, gt1n, gt1sales]
        [202610, "先医后药", "2026-10-01", "渠道A", "项目A", "医院A", 10, 1000.0, 10.0, 500.0, 0, 0.0],
        [202610, "先医后药", "2026-10-02", "渠道B", "项目B", "医院B", 10, 1000.0, 10.0, 700.0, 1, 100.0],
        [202610, "组合商品", "2026-10-01", "渠道A", "项目A", "医院A", 5, 500.0, 5.0, 150.0, 0, 0.0],
    ]
    prods = [
        # [month, code, name, spec, risk, ot, n, sales, qty, purchase, gt1n, gt1sales]
        [202610, "P1", "品规一", "10片", "非风险品", "先医后药", 10, 1000.0, 10.0, 500.0, 0, 0.0],
        [202610, "P2", "品规二", "20片", "一级风险品", "先医后药", 10, 1000.0, 10.0, 700.0, 1, 100.0],
        [202610, "P3", "品规三", "5片", "非风险品", "组合商品", 5, 500.0, 5.0, 150.0, 0, 0.0],
    ]
    return {
        "schema": server.COST_SCHEMA,
        "fetchedAt": 1_700_000_000.0,
        "months": [202607, 202610],
        "latestMonth": 202610,
        "latestMinTime": "2026-10-01 00:00:00",
        "latestMaxTime": "2026-10-02 23:59:59",
        "salesFacts": facts,
        "byProduct": prods,
    }


def _doc(res, name):
    for d in res["doctors"]:
        if d["doc"] == name:
            return d
    raise AssertionError("doctor not found: " + name)


# ---------------------------------------------------------------------------
# 1. 上一等长周期
# ---------------------------------------------------------------------------
class TestPrevRange(unittest.TestCase):
    """对比基准规则（v5）：≤7 天按上周同期（前移 7 天）；>7 天按上月同期（自然月对齐、月末夹紧）。"""

    def test_seven_days_is_week_over_week(self):
        self.assertEqual(server._prev_range("2026-12-11", "2026-12-17"),
                         ("2026-12-04", "2026-12-10", "week"))

    def test_single_day_is_same_day_last_week(self):
        self.assertEqual(server._prev_range("2026-12-17", "2026-12-17"),
                         ("2026-12-10", "2026-12-10", "week"))

    def test_cross_month_week(self):
        self.assertEqual(server._prev_range("2026-12-01", "2026-12-07"),
                         ("2026-11-24", "2026-11-30", "week"))

    def test_cross_year_week(self):
        self.assertEqual(server._prev_range("2027-01-01", "2027-01-07"),
                         ("2026-12-25", "2026-12-31", "week"))

    def test_more_than_7_days_is_month_over_month(self):
        self.assertEqual(server._prev_range("2026-11-18", "2026-12-17"),   # 近 30 天
                         ("2026-10-18", "2026-11-17", "month"))
        self.assertEqual(server._prev_range("2026-12-01", "2026-12-17"),   # 本月
                         ("2026-11-01", "2026-11-17", "month"))

    def test_month_shift_clamps_month_end_and_cross_year(self):
        self.assertEqual(server._prev_range("2026-03-01", "2026-03-31"),
                         ("2026-02-01", "2026-02-28", "month"))
        self.assertEqual(server._prev_range("2026-10-31", "2026-11-30"),
                         ("2026-09-30", "2026-10-30", "month"))
        self.assertEqual(server._prev_range("2027-01-10", "2027-01-25"),
                         ("2026-12-10", "2026-12-25", "month"))

    def test_invalid_or_reversed(self):
        self.assertIsNone(server._prev_range("2026-13-01", "2026-12-01"))
        self.assertIsNone(server._prev_range("bad", "x"))
        self.assertIsNone(server._prev_range("2026-12-11", "2026-12-10"))


# ---------------------------------------------------------------------------
# 2. 漏斗：旧 12 列 / 新 15 列 / 空数据
# ---------------------------------------------------------------------------
class TestEfficiencyFunnel(unittest.TestCase):
    def test_legacy_12_columns_three_steps(self):
        res = server.compute_efficiency(eff_cache(base_rows(with_paid=False)),
                                        "2026-12-11", "2026-12-12", "ALL", "先医后药", "ALL")
        f = res["funnel"]
        self.assertFalse(f["hasPaid"])
        self.assertIsNone(f["extra"])
        self.assertEqual([s["key"] for s in f["steps"]], ["n", "rx", "ord"])
        self.assertEqual([s["value"] for s in f["steps"]], [150, 85, 63])
        self.assertEqual(f["steps"][1]["rate"], 56.7)
        self.assertEqual(f["steps"][1]["stepRate"], 56.7)
        self.assertEqual(f["steps"][1]["drop"], 65)
        self.assertEqual(f["steps"][2]["rate"], 42.0)
        self.assertEqual(f["steps"][2]["stepRate"], 74.1)
        self.assertEqual(f["steps"][2]["drop"], 22)

    def test_new_15_columns_paid_step_with_order_status_split(self):
        # v5 口径：总单量 → 已开方 → 支付成功（已下单）；已开方后订单状态含 待支付 / 已取消
        res = server.compute_efficiency(eff_cache(base_rows(with_paid=True)),
                                        "2026-12-11", "2026-12-12", "ALL", "先医后药", "ALL")
        f = res["funnel"]
        self.assertTrue(f["hasPaid"])
        self.assertEqual([s["key"] for s in f["steps"]], ["n", "rx", "paid"])
        self.assertEqual([s["value"] for s in f["steps"]], [150, 85, 61])
        self.assertEqual(f["steps"][2]["label"], "支付成功（已下单）")
        paid = f["steps"][2]
        self.assertEqual(paid["rate"], 40.7)      # 61 / 150
        self.assertEqual(paid["stepRate"], 71.8)  # 61 / 85（已开方 → 支付成功）
        self.assertEqual(paid["drop"], 24)        # 已开方未支付 = 待支付 18 + 已取消 6
        self.assertEqual(f["extra"], {
            "ord": 63, "paid": 61, "waitpay": 18, "cancel": 6,
            "paidRate": 71.8, "waitpayRate": 21.2, "cancelRate": 7.1,
        })

    def test_thresholds_exposed(self):
        res = server.compute_efficiency(eff_cache(base_rows()), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        self.assertEqual(res["thresholds"], server.THRESHOLDS)
        self.assertEqual(res["thresholds"]["slipPp"], 8.0)
        self.assertEqual(res["thresholds"]["minDoctorN"], 10)

    def test_kpi_values(self):
        res = server.compute_efficiency(eff_cache(base_rows()), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        self.assertEqual(res["kpi"], {
            "total": 150, "docs": 2, "avgDur": 600.0, "rxRate": 56.7,
            "orderRate": 42.0, "avgAmt": 86.7, "abnormal": 2,
        })

    def test_empty_filter_result(self):
        res = server.compute_efficiency(eff_cache(base_rows()), "2026-12-11", "2026-12-12",
                                        "ALL", "便捷用药", "ALL")
        self.assertEqual(res["kpi"]["total"], 0)
        self.assertIsNone(res["funnel"])
        self.assertEqual(res["actions"], [])
        self.assertEqual(res["doctors"], [])
        self.assertEqual(res["daily"], [])
        self.assertEqual(res["abnormalDetail"], [])

    def test_modes_and_orgs_filter(self):
        cache = eff_cache(base_rows())
        self.assertEqual(server.compute_efficiency(cache, "2026-12-11", "2026-12-12",
                                                   "桃子", "先医后药", "ALL")["kpi"]["total"], 50)
        self.assertEqual(server.compute_efficiency(cache, "2026-12-11", "2026-12-12",
                                                   "ALL", "先医后药", "人保财")["kpi"]["total"], 100)


# ---------------------------------------------------------------------------
# 3. 上期对比 / 边界 / M2 回归
# ---------------------------------------------------------------------------
class TestEfficiencyCompare(unittest.TestCase):
    def test_compare_within_coverage(self):
        res = server.compute_efficiency(eff_cache(base_rows()), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        self.assertEqual(res["compare"]["from"], "2026-12-04")   # 2 天 → 上周同期（前移 7 天）
        self.assertEqual(res["compare"]["to"], "2026-12-05")
        self.assertEqual(res["compare"]["kind"], "week")
        self.assertEqual(res["compare"]["kpi"]["total"], 120)
        self.assertEqual(res["compare"]["kpi"]["rxRate"], 53.3)
        self.assertEqual(res["kpiDelta"], {
            "dTotal": 30, "dTotalPct": 25.0, "dDocs": 0, "dAvgDur": 0.0,
            "dRxRate": 3.4, "dOrderRate": 0.3, "dAvgAmt": -3.3, "dAbnormal": 2,
        })

    def test_month_over_month_compare(self):
        # 当前范围 2026-12-01~12-12（12 天 > 7）→ 上月同期 2026-11-01~11-12
        rows = base_rows() + [
            eff_row("2026-11-01", "睿择", "人保财", "先医后药", "张三", 10, 5, 3, 0, 10, 6000, 900),
        ]
        res = server.compute_efficiency(eff_cache(rows), "2026-12-01", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        self.assertEqual(res["compare"]["kind"], "month")
        self.assertEqual((res["compare"]["from"], res["compare"]["to"]), ("2026-11-01", "2026-11-12"))
        self.assertEqual(res["compare"]["kpi"]["total"], 10)
        self.assertEqual(res["kpi"]["total"], 270)          # 12-01~12-12 含 base 四行（150 + 120）
        self.assertEqual(res["kpiDelta"]["dTotal"], 260)


    def test_compare_not_covered(self):
        rows = [r for r in base_rows() if r[0] >= "2026-12-11"]  # 只有当前期
        res = server.compute_efficiency(eff_cache(rows), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        self.assertIsNone(res["compare"])
        self.assertIsNone(res["kpiDelta"])
        for d in res["doctors"]:
            self.assertIsNone(d["isNew"])
            self.assertIsNone(d["prevN"])
            self.assertIsNone(d["dN"])
            self.assertIsNone(d["dRxRate"])

    def test_doctor_level_prev_and_new_doctor(self):
        rows = base_rows() + [
            eff_row("2026-12-11", "睿择", "人保财", "先医后药", "新人", 20, 10, 5, 0, 20, 12000, 1800),
        ]
        res = server.compute_efficiency(eff_cache(rows), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        zs = _doc(res, "张三")
        self.assertEqual((zs["n"], zs["prevN"], zs["dN"], zs["isNew"]), (100, 80, 20, False))
        self.assertEqual((zs["rxRate"], zs["prevRxRate"], zs["dRxRate"]), (60.0, 50.0, 10.0))
        self.assertEqual((zs["dAvgDur"], zs["dOrderRate"], zs["dAbnormal"]), (0.0, 7.5, 0))
        ls = _doc(res, "李四")
        self.assertEqual((ls["n"], ls["prevN"], ls["dRxRate"]), (50, 40, -10.0))
        self.assertEqual((ls["dOrderRate"], ls["prevAbnormal"], ls["dAbnormal"]), (-14.0, 0, 2))
        newbie = _doc(res, "新人")
        self.assertTrue(newbie["isNew"])
        self.assertEqual((newbie["prevN"], newbie["dN"], newbie["dRxRate"]), (0, 20, None))

    def test_m2_reversed_rows_give_identical_result(self):
        rows = base_rows(with_paid=True)
        normal = server.compute_efficiency(eff_cache(rows), "2026-12-11", "2026-12-12",
                                           "ALL", "先医后药", "ALL")
        reversed_res = server.compute_efficiency(eff_cache(list(reversed(rows))), "2026-12-11", "2026-12-12",
                                                 "ALL", "先医后药", "ALL")
        for key in ("compare", "kpi", "kpiDelta", "funnel", "actions", "byOrg", "doctors"):
            self.assertEqual(reversed_res[key], normal[key], "reversed rows changed: " + key)

    def test_empty_rows_do_not_crash(self):
        res = server.compute_efficiency(eff_cache([]), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        self.assertEqual(res["kpi"]["total"], 0)
        self.assertIsNone(res["funnel"])
        self.assertIsNone(res["compare"])
        self.assertEqual(res["actions"], [])


# ---------------------------------------------------------------------------
# 4. 运营抓手
# ---------------------------------------------------------------------------
class TestEfficiencyActions(unittest.TestCase):
    def test_base_actions_rx_and_slip_no_abnormal_threshold(self):
        # 基础数据超时 2 单（<3 不输出超时抓手）；李四开方率 50.0% 低于整体 56.7%，且较上周同期 -10.0pp（≤ -8pp）
        res = server.compute_efficiency(eff_cache(base_rows()), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        acts = res["actions"]
        self.assertEqual([a["kind"] for a in acts], ["rx", "slip"])
        self.assertEqual(acts[0]["title"], "1 名医生开方率低于整体（56.7%）5 个百分点以上")
        self.assertIn("李四 50.0%（-6.7pp，50 单）", acts[0]["detail"])
        self.assertEqual(acts[1]["title"], "1 名医生开方率较上周同期下滑 ≥8pp")
        self.assertIn("李四 50.0%（-10.0pp，上周同期 40 单 → 本期 50 单）", acts[1]["detail"])
        for a in acts:
            self.assertTrue(a["suggestion"])

    def test_abnormal_action_requires_at_least_3(self):
        rows = base_rows()
        rows[1][8] = 5  # 李四行超时未接诊改为 5 单
        res = server.compute_efficiency(eff_cache(rows), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        first = res["actions"][0]
        self.assertEqual(first["kind"], "abnormal")
        self.assertEqual(first["level"], "medium")  # 占 100% 但仅 5 单（<10）
        self.assertEqual(first["title"], "超时未接诊集中在「桃子 · 大地保险」")
        self.assertIn("5 单，占全部超时未接诊 100.0%（共 5 单）", first["detail"])

    def test_fast_mode_has_no_doctor_coaching_actions(self):
        # 便捷用药：平均 30 秒（<300 秒）→ 即使乙开方率 60% 明显低于整体，也不输出 rx/slip
        rows = [
            eff_row("2026-12-11", "桃子", "人保财", "便捷用药", "甲", 200, 190, 150, 0, 200, 6000, 10000),
            eff_row("2026-12-11", "桃子", "人保财", "便捷用药", "乙", 100, 60, 40, 0, 100, 3000, 5000),
        ]
        res = server.compute_efficiency(eff_cache(rows), "2026-12-11", "2026-12-12",
                                        "ALL", "便捷用药", "ALL")
        self.assertEqual(res["kpi"]["avgDur"], 30.0)
        self.assertEqual(res["actions"], [])

    def test_manual_mode_all_four_action_kinds(self):
        # 当前期（12-11~12）：甲 200 单/88%/15 分、乙 100 单/30%/15 分、丙 20 单/50%/45 分（整体 67.5%、16.9 分）
        # 上周同期（12-04~05）：甲 200 单/80%、乙 200 单/60%（上期总单 400 → 本期 320，-20.0%）
        rows = [
            eff_row("2026-12-11", "睿择", "人保财", "先医后药", "甲", 200, 176, 100, 0, 200, 180000, 20000),
            eff_row("2026-12-11", "睿择", "人保财", "先医后药", "乙", 100, 30, 20, 0, 100, 90000, 10000),
            eff_row("2026-12-12", "桃子", "大地保险", "先医后药", "丙", 20, 10, 4, 0, 20, 54000, 2000),
            eff_row("2026-12-04", "睿择", "人保财", "先医后药", "甲", 200, 160, 90, 0, 200, 180000, 20000),
            eff_row("2026-12-05", "睿择", "人保财", "先医后药", "乙", 200, 120, 80, 0, 200, 180000, 20000),
        ]
        res = server.compute_efficiency(eff_cache(rows), "2026-12-11", "2026-12-12",
                                        "ALL", "先医后药", "ALL")
        self.assertEqual(res["kpi"]["rxRate"], 67.5)
        self.assertEqual(res["kpi"]["avgDur"], 1012.5)
        self.assertEqual((res["compare"]["from"], res["compare"]["to"], res["compare"]["kind"]),
                         ("2026-12-04", "2026-12-05", "week"))
        acts = res["actions"]
        self.assertEqual([a["kind"] for a in acts], ["rx", "dur", "slip", "volume"])

        self.assertEqual(acts[0]["title"], "2 名医生开方率低于整体（67.5%）5 个百分点以上")
        self.assertIn("乙 30.0%（-37.5pp，100 单）", acts[0]["detail"])
        self.assertIn("丙 50.0%（-17.5pp，20 单）", acts[0]["detail"])

        self.assertEqual(acts[1]["title"], "1 名医生平均问诊时长高于整体（16.9 分）的 1.5 倍")
        self.assertIn("丙 45.0 分（+28.1 分，20 单）", acts[1]["detail"])

        self.assertEqual(acts[2]["title"], "1 名医生开方率较上周同期下滑 ≥8pp")
        self.assertIn("乙 30.0%（-30.0pp，上周同期 200 单 → 本期 100 单）", acts[2]["detail"])

        self.assertEqual(acts[3]["title"], "总单量较上周同期下降 20.0%")
        self.assertEqual(acts[3]["level"], "medium")
        self.assertIn("本期 320 单 vs 上周同期 400 单（2026-12-04 ~ 2026-12-05）", acts[3]["detail"])


# ---------------------------------------------------------------------------
# 5. 成本率：贡献度、阈值、抓手
# ---------------------------------------------------------------------------
class TestCostContributions(unittest.TestCase):
    def test_kpi_and_contributions_sum_to_zero(self):
        res = server.compute_cost(cost_cache(), 202610, "先医后药", 0.6)
        k = res["kpi"]
        self.assertEqual((k["sales"], k["purchase"], k["cost"]), (2000.0, 1200.0, 60.0))
        self.assertEqual((k["products"], k["highCount"], k["highSalesShare"], k["gt1n"]), (2, 1, 50.0, 1))

        for key in ("byChannel", "byProject", "byHospital", "byRisk"):
            rows = res[key]
            self.assertEqual(len(rows), 2, key)
            total = round(sum(r["contrib"] for r in rows), 6)
            self.assertAlmostEqual(total, 0.0, places=6, msg=key + " contributions must sum to 0")

        ch = {r["name"]: r for r in res["byChannel"]}
        self.assertEqual((ch["渠道A"]["cost"], ch["渠道A"]["contrib"]), (50.0, -5.0))
        self.assertEqual((ch["渠道B"]["cost"], ch["渠道B"]["contrib"]), (70.0, 5.0))

        risk = {r["name"]: r for r in res["byRisk"]}
        self.assertEqual((risk["非风险品"]["contrib"], risk["一级风险品"]["contrib"]), (-5.0, 5.0))

    def test_threshold_changes_high_products(self):
        cache = cost_cache()
        at_60 = server.compute_cost(cache, 202610, "先医后药", 0.6)
        self.assertEqual([p["name"] for p in at_60["highProducts"]], ["品规二"])
        at_80 = server.compute_cost(cache, 202610, "先医后药", 0.8)
        self.assertEqual(at_80["highTotal"], 0)
        self.assertEqual(at_80["highProducts"], [])
        at_50 = server.compute_cost(cache, 202610, "先医后药", 0.5)
        # 销售额并列 1000 时按缓存内品规顺序排列，这里只断言集合
        self.assertEqual(sorted(p["name"] for p in at_50["highProducts"]), ["品规一", "品规二"])

    def test_cost_actions(self):
        res = server.compute_cost(cost_cache(), 202610, "先医后药", 0.6)
        acts = res["actions"]
        self.assertEqual([a["kind"] for a in acts], ["contrib", "product", "anomaly"])

        self.assertEqual(acts[0]["title"], "「渠道B」是拉高成本率的首要渠道（+5.00pp）")
        self.assertEqual(acts[0]["level"], "high")  # +5pp >= 1pp
        self.assertIn("成本率 70.0%（整体 60.0%）", acts[0]["detail"])
        self.assertIn("销售额 0.1 万（占 50.0%）", acts[0]["detail"])
        self.assertIn("整体约降 0.50pp", acts[0]["detail"])

        self.assertEqual(acts[1]["title"], "1 个高成本品规（≥60%）可纳入调价/替换清单")
        self.assertIn("品规二 70.0%（0.1 万）", acts[1]["detail"])

        self.assertEqual(acts[2]["level"], "high")
        self.assertEqual(acts[2]["title"], "1 个品规存在行级成本率 >100% 异常")
        self.assertIn("共 1 行、0.0 万元", acts[2]["detail"])

    def test_single_group_and_no_actions(self):
        # 组合商品：仅渠道A（贡献 0）、品规三成本率 30% < 60%、无异常行 → 无抓手
        res = server.compute_cost(cost_cache(), 202610, "组合商品", 0.6)
        self.assertEqual(res["kpi"]["cost"], 30.0)
        self.assertEqual([r["contrib"] for r in res["byChannel"]], [0.0])
        self.assertEqual(res["actions"], [])


# ---------------------------------------------------------------------------
# 6. M3：缓存 schema 版本
# ---------------------------------------------------------------------------
class TestCostCacheSchema(unittest.TestCase):
    def test_cost_cache_is_current(self):
        good = cost_cache()
        self.assertTrue(server.cost_cache_is_current(good))
        legacy = {k: v for k, v in good.items() if k != "schema"}
        self.assertFalse(server.cost_cache_is_current(legacy), "无 schema 的旧 v1 缓存与业务库 v2 不兼容，应失效")
        self.assertFalse(server.cost_cache_is_current(dict(good, schema=1)))

        invalid = [
            None, [], {}, "x",
            dict(good, schema=server.COST_SCHEMA + 1),
            dict(good, schema=0),
            dict(good, schema="abc"),
            dict(good, schema=None),
            {k: v for k, v in good.items() if k != "months"},
            {k: v for k, v in good.items() if k != "salesFacts"},
            {k: v for k, v in good.items() if k != "byProduct"},
            dict(good, salesFacts={}),
            dict(good, byProduct={}),
        ]
        for bad in invalid:
            self.assertFalse(server.cost_cache_is_current(bad), "should be invalid: %r" % (bad,))

    def test_build_cost_cache_writes_schema_without_db(self):
        class _Cur:
            def execute(self, sql, params=None):
                pass

            def fetchall(self):
                return []

            def fetchone(self):
                return ("2026-07-01 00:00:00", "2026-08-31 23:59:59")

        class _Conn:
            def cursor(self):
                return _Cur()

            def close(self):
                pass

        real_connect, real_job = server.db_connect, server._cost_month_job
        real_tm, real_rm = server.load_tenant_map, server.load_risk_map
        server.db_connect = lambda cfg: _Conn()
        server.load_tenant_map = lambda cfg: {}
        server.load_risk_map = lambda cfg: {}
        server._cost_month_job = lambda cfg, m, tm=None, rm=None, end=None: (
            [[m, "先医后药", "2026-07-01", "人保财", "p", "h", 1, 100.0, 1.0, 50.0, 0, 0.0]], [],
            [[m, "先医后药", "张三", 1, 100.0, 1.0, 50.0, 0]])
        try:
            built = server.build_cost_cache({"host": "mock"}, lambda m: None)
        finally:
            server.db_connect, server._cost_month_job = real_connect, real_job
            server.load_tenant_map, server.load_risk_map = real_tm, real_rm
        self.assertEqual(built["schema"], server.COST_SCHEMA)
        self.assertEqual(built["months"], server.recent_months(server.COST_MONTHS_KEEP))
        latest = built["months"][-1]
        self.assertTrue(server.cost_cache_is_current(built))
        self.assertEqual(len(built["byDoctor"]), len(built["months"]))  # 每月一条医生联动数据
        # 新构建的缓存可被 compute_cost 正常消费
        res = server.compute_cost(built, latest, "先医后药", 0.6)
        self.assertEqual((res["kpi"]["sales"], res["kpi"]["cost"]), (100.0, 50.0))
        # 医生联动固定最新月 · 先医后药
        dl = res["doctorLink"]
        self.assertTrue(dl["available"])
        self.assertEqual([d["doc"] for d in dl["doctors"]], ["张三"])
        self.assertEqual((dl["doctors"][0]["cost"], dl["doctors"][0]["sales"]), (50.0, 100.0))

    def test_appstate_drops_legacy_and_mismatched_cost_cache(self):
        with tempfile.TemporaryDirectory() as td:
            legacy = {k: v for k, v in cost_cache().items() if k != "schema"}
            server.write_gz_atomic(os.path.join(td, "cache_cost.json.gz"), legacy)
            st = server.AppState(td, "app-test", lambda m: None)
            self.assertIsNone(st.cost_cache, "无 schema 的旧 v1 缓存应被丢弃（业务库口径）")

        with tempfile.TemporaryDirectory() as td:
            bad = dict(cost_cache(), schema=server.COST_SCHEMA + 1)
            server.write_gz_atomic(os.path.join(td, "cache_cost.json.gz"), bad)
            st = server.AppState(td, "app-test", lambda m: None)
            self.assertIsNone(st.cost_cache, "schema 不匹配必须丢弃成本缓存")

    def test_appstate_efficiency_cache_schema(self):
        with tempfile.TemporaryDirectory() as td:
            server.write_gz_atomic(os.path.join(td, "cache_efficiency.json.gz"),
                                   {"schema": server.EFF_SCHEMA, "rows": [], "hourRows": []})
            st = server.AppState(td, "app-test", lambda m: None)
            self.assertIsNotNone(st.eff_cache)
            self.assertIsNone(st.cost_cache)

        with tempfile.TemporaryDirectory() as td:
            server.write_gz_atomic(os.path.join(td, "cache_efficiency.json.gz"),
                                   {"schema": server.EFF_SCHEMA + 1, "rows": [], "hourRows": []})
            st = server.AppState(td, "app-test", lambda m: None)
            self.assertIsNone(st.eff_cache, "EFF_SCHEMA 不匹配必须丢弃效率缓存")


# ---------------------------------------------------------------------------
# 7. 医生 × 成本率联动（v5）
# ---------------------------------------------------------------------------
class TestDoctorCostLink(unittest.TestCase):
    def test_legacy_cache_without_bydoctor_is_not_available(self):
        res = server.compute_cost(cost_cache(), 202610, "先医后药", 0.6)
        dl = res["doctorLink"]
        self.assertFalse(dl["available"], "旧缓存无 byDoctor → available=False")
        self.assertEqual(dl["doctors"], [])
        self.assertEqual((dl["month"], dl["orderType"]), (202610, "先医后药"))

    def test_bydoctor_fixed_to_latest_month_and_first_drug(self):
        cache = cost_cache()
        cache["byDoctor"] = [
            # [month, ot, doctor, n, sales, qty, purchase, gt1n]
            [202610, "先医后药", "张三", 10, 1000.0, 10.0, 500.0, 0],
            [202610, "先医后药", "李四", 5, 500.0, 5.0, 400.0, 1],
            [202610, "组合商品", "张三", 5, 500.0, 5.0, 150.0, 0],   # 非先医后药 → 忽略
            [202607, "先医后药", "张三", 1, 100.0, 1.0, 50.0, 0],    # 非最新月 → 忽略
        ]
        res = server.compute_cost(cache, 202610, "先医后药", 0.6)
        dl = res["doctorLink"]
        self.assertTrue(dl["available"])
        self.assertEqual([d["doc"] for d in dl["doctors"]], ["张三", "李四"])  # 按销售额降序
        z = dl["doctors"][0]
        self.assertEqual((z["cost"], z["sales"], z["n"], z["gt1n"]), (50.0, 1000.0, 10, 0))
        l = dl["doctors"][1]
        self.assertEqual((l["cost"], l["sales"], l["gt1n"]), (80.0, 500.0, 1))
        # 切换页面订单类型/月份不影响 doctorLink（固定最新月 · 先医后药）
        res2 = server.compute_cost(cache, 202610, "组合商品", 0.6)
        self.assertEqual([d["doc"] for d in res2["doctorLink"]["doctors"]], ["张三", "李四"])
        res3 = server.compute_cost(cache, 202607, "先医后药", 0.6)
        self.assertEqual([d["doc"] for d in res3["doctorLink"]["doctors"]], ["张三", "李四"])


# ---------------------------------------------------------------------------
# 8. 自动判断日期重拉（每日 10:45 日更切点）
# ---------------------------------------------------------------------------
class TestEfficiencyFreshness(unittest.TestCase):
    @staticmethod
    def ts(y, mo, d, h, mi=0):
        return datetime.datetime(y, mo, d, h, mi).timestamp()

    @staticmethod
    def cache(fetched):
        return {"fetchedAt": fetched}

    def test_ttl_expired(self):
        f = self.ts(2026, 12, 18, 11, 0)
        self.assertFalse(server.eff_cache_is_fresh(self.cache(f), now=f + 3 * 3600 + 1))

    def test_within_ttl_before_cutoff_is_fresh(self):
        f = self.ts(2026, 12, 18, 9, 0)
        self.assertTrue(server.eff_cache_is_fresh(self.cache(f), now=self.ts(2026, 12, 18, 9, 40)))
        self.assertTrue(server.eff_cache_is_fresh(self.cache(f), now=self.ts(2026, 12, 18, 10, 44)))

    def test_crossing_cutoff_forces_refresh(self):
        # 09:00 拉取的缓存在 11:00 打开：仍在 TTL 内（2h）但跨过 10:45 日更切点 → 过期，自动重拉
        f = self.ts(2026, 12, 18, 9, 0)
        self.assertFalse(server.eff_cache_is_fresh(self.cache(f), now=self.ts(2026, 12, 18, 11, 0)))

    def test_refreshed_after_cutoff_is_fresh(self):
        f = self.ts(2026, 12, 18, 11, 0)
        self.assertTrue(server.eff_cache_is_fresh(self.cache(f), now=self.ts(2026, 12, 18, 12, 0)))

    def test_before_cutoff_uses_yesterdays_cutoff(self):
        # 凌晨 01:00：最近切点是昨天 10:45；昨晚 23:00 拉取（2h 前）→ 仍新鲜
        self.assertTrue(server.eff_cache_is_fresh(
            self.cache(self.ts(2026, 12, 17, 23, 0)), now=self.ts(2026, 12, 18, 1, 0)))
        # 昨天 09:00 拉取，今天 01:00 打开：早于昨日 10:45 切点 → 过期
        self.assertFalse(server.eff_cache_is_fresh(
            self.cache(self.ts(2026, 12, 17, 9, 0)), now=self.ts(2026, 12, 18, 1, 0)))

    def test_invalid_cache(self):
        self.assertFalse(server.eff_cache_is_fresh(None))
        self.assertFalse(server.eff_cache_is_fresh({}))
        self.assertFalse(server.eff_cache_is_fresh({"fetchedAt": "bad"}, now=self.ts(2026, 12, 18, 11, 0)))


# ---------------------------------------------------------------------------
# 9. 业务库口径归一（2026-12-21 数据源变更）
# ---------------------------------------------------------------------------
class TestBusinessMapping(unittest.TestCase):
    def test_consult_mode_mapping(self):
        self.assertEqual(server.norm_consult_mode(1), "先医后药")
        self.assertEqual(server.norm_consult_mode(2), "先医后药")
        self.assertEqual(server.norm_consult_mode(3), "便捷用药")
        self.assertEqual(server.norm_consult_mode(4), "组合")
        self.assertEqual(server.norm_consult_mode(5), "便捷用药")
        self.assertIsNone(server.norm_consult_mode(0))
        self.assertIsNone(server.norm_consult_mode(None))

    def test_hospital_mapping(self):
        tmap = {"1": "睿择", "2056647": "桃子", "2057376": "一线", "2065": None}
        self.assertEqual(server.hospital_name_of(1, "", tmap), "桃子")
        self.assertEqual(server.hospital_name_of(3, "", tmap), "固生堂")
        self.assertEqual(server.hospital_name_of(4, "", tmap), "睿择")
        self.assertEqual(server.hospital_name_of(5, "1", tmap), "睿择")
        self.assertEqual(server.hospital_name_of(5, "2056647", tmap), "桃子")
        self.assertEqual(server.hospital_name_of(5, "2057376", tmap), "一线")
        self.assertEqual(server.hospital_name_of(5, "2065", tmap), "其他")
        self.assertEqual(server.hospital_name_of(5, "missing", tmap), "其他")
        self.assertEqual(server.hospital_name_of(-1, "", tmap), "其他")

    def test_tenant_hospital(self):
        self.assertEqual(server.tenant_hospital("睿择", "成都双流睿择互联网医院"), "睿择")
        self.assertEqual(server.tenant_hospital("桃子", "成都双流桃子互联网医院"), "桃子")
        self.assertEqual(server.tenant_hospital("一线", "成都温江大医睐互联网医院"), "一线")
        self.assertEqual(server.tenant_hospital("", "固生堂中医"), "固生堂")
        self.assertIsNone(server.tenant_hospital("87788", "互医测试医院"))

    def test_order_type_name(self):
        self.assertEqual(server.order_type_name(1), "先医后药")
        self.assertEqual(server.order_type_name(3), "组合商品")
        self.assertEqual(server.order_type_name(12), "新福利商城")
        self.assertEqual(server.order_type_name(99), "订单类型99")
        self.assertEqual(server.order_type_name(None), "未分类")

    def test_month_helpers(self):
        self.assertEqual(server.month_bounds(202612), ("2026-12-01", "2027-01-01"))
        self.assertEqual(server.month_bounds(202601), ("2026-01-01", "2026-02-01"))
        self.assertEqual(server.recent_months(3, datetime.date(2026, 12, 21)), [202610, 202611, 202612])
        self.assertEqual(server.recent_months(3, datetime.date(2026, 1, 5)), [202511, 202512, 202601])


if __name__ == "__main__":
    unittest.main()
