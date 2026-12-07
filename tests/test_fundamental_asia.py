import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd

import fundamentals_cn as asia


AS_OF = date(2026, 11, 1)
END = "20260930"
ANNUAL = "20251231"
PRIOR = "20250930"


def metric(name, now, annual, prior, **extra):
    # The provider's column order is not part of the financial period contract.
    return {"指标": name, "选项": "常用指标", PRIOR: prior, END: now, ANNUAL: annual, **extra}


def finance(rows):
    return asia._cn_data("600519.SS", {"info": {"总市值": 1200, "最新": 10}, "rows": rows}, AS_OF)


class AsiaFundamentalTests(unittest.TestCase):
    def test_actual_filed_revenue_and_trailing_cash_flows(self):
        revenue = metric("营业总收入", 133283652508.95, 172054171890.91, 130903889634.88)
        payload = finance([revenue, metric("归母净利润", 75, 100, 55),
                           metric("扣非净利润", 65, 90, 47), metric("每股净资产", 20, 15, 10),
                           metric("归属于母公司股东权益合计", 1100, 1050, 900),
                           metric("净资产收益率(ROE)", 24.47, 30, 15)])
        self.assertEqual(payload["report_period"], "2026-09-30")
        self.assertAlmostEqual(payload["ttm"]["revenue"], 174433934764.98, places=2)
        self.assertEqual(payload["ttm"]["parent_net_profit"], 120)
        self.assertEqual(payload["ttm"]["deducted_net_profit"], 108)
        self.assertEqual(payload["valuation"]["PE"], 10)
        self.assertEqual(payload["valuation"]["PB"], 0.5)
        self.assertEqual(payload["growth"]["EarningsGrowth_YoY"], 36.4)
        self.assertEqual(payload["profitability"]["ROE"], 12)
        self.assertEqual(payload["roe_basis"], "ttm_profit_over_average_parent_equity")

    def test_period_order_missing_legs_future_nonquarter_and_conflicting_duplicate(self):
        first = metric("营业总收入", 40, 100, 40, **{"20261231": 9999, "2026-10-31": 500, "20260631": 600})
        cur_e = metric("归母净利润", 0, 20, 10)
        for missing in (PRIOR, ANNUAL, END):
            row = dict(first)
            row[missing] = None if missing != PRIOR else float("nan")
            with self.subTest(missing=missing):
                result = finance([row, cur_e])
                self.assertEqual(result["report_period"], "2026-09-30")
                self.assertIsNone(result["ttm"]["revenue"])
                self.assertIsNone(result["valuation"]["PS"])
                self.assertEqual(result["growth"]["RevenueGrowth_YoY"], 0.0 if missing == ANNUAL else None)
        inconsistent = finance([first, {**first, END: 45}])
        self.assertIsNone(inconsistent["ttm"]["revenue"])
        self.assertIsNone(inconsistent["growth"]["RevenueGrowth_YoY"])
        year = asia._cn_data("x", {"rows": [first, cur_e, metric("净资产收益率(ROE)", 80, 25, 20)]}, date(2026, 2, 4))
        self.assertEqual(year["report_period"], "2025-12-31")
        self.assertEqual(year["ttm"]["revenue"], 100)
        self.assertEqual(year["profitability"]["ROE"], 25)
        self.assertEqual(year["roe_basis"], "reported_full_year_pct")

    def test_zero_metrics_survive_but_create_no_nonpositive_valuation_bargain(self):
        result = finance([metric("归母净利润", 0, 0, 0), metric("营业总收入", 0, 30, 30),
                          metric("扣非净利润", 0, 0, 0), metric("每股净资产", -20, 10, 10),
                          metric("净资产收益率(ROE)", 80, 70, 60),
                          metric("股东权益合计(净资产)", 90, 80, 70)])
        self.assertEqual(result["ttm"], {"parent_net_profit": 0, "revenue": 0, "deducted_net_profit": 0})
        self.assertEqual(result["profitability"]["Revenue"], "¥0")
        self.assertIsNone(result["profitability"]["ROE"])
        self.assertIsNone(result["valuation"]["PE"])
        self.assertIsNone(result["valuation"]["PS"])
        self.assertEqual(result["valuation"]["PB"], -0.5)
        self.assertIsNone(result["growth"]["EarningsGrowth_YoY"])
        self.assertFalse(any("破净" in s["name"] for s in result["signals"]))

    def test_hk_exact_columns_zero_loss_and_no_guessed_currency_or_yoy(self):
        row = {"总市值(港元)": 500, "市盈率": 0, "市净率": 0, "销售净利率(%)": 0,
               "股东权益回报率(%)": -3.5, "营业总收入": 88, "营业总收入滚动环比增长(%)": 10}
        parsed = asia._hk_data("0700.HK", [row])
        self.assertEqual(parsed["valuation"]["PE"], 0)
        self.assertEqual(parsed["valuation"]["PB"], 0)
        self.assertEqual(parsed["profitability"]["NetMargin"], 0)
        self.assertEqual(parsed["profitability"]["ROE"], -3.5)
        self.assertIsNone(parsed["profitability"]["Revenue"])
        self.assertIsNone(parsed["growth"]["RevenueGrowth_YoY"])
        self.assertFalse(any(s["type"] == "bullish" for s in parsed["signals"]))
        for rows in ([], [row, row], [{"wrong": "field", "股东权益回报率(%)": float("inf")}]):
            missing = asia._hk_data("0700.HK", rows)
            self.assertFalse(any(s["weight"] for s in missing["signals"]))
            self.assertIsNone(missing["valuation"]["PE"])

    def test_child_entry_point_reads_provider_table_offline(self):
        with tempfile.TemporaryDirectory() as fake:
            (Path(fake) / "akshare.py").write_text(
                "import pandas as pd\n"
                "def stock_hk_financial_indicator_em(*, symbol):\n"
                "    assert symbol == '00700'\n"
                "    return pd.DataFrame([{'市盈率': 17.1, '股东权益回报率(%)': -2}])\n")
            with patch.dict(os.environ, {"PYTHONPATH": fake, "PYTHONDONTWRITEBYTECODE": "1"}):
                hk = asia.get_fundamental_data_cn("0700.HK", "hk")
        self.assertEqual(hk["valuation"]["PE"], 17.1)
        self.assertEqual(hk["profitability"]["ROE"], -2)

    def test_actual_adapter_boundary_five_digit_code_and_portable_process(self):
        ak = Mock()
        ak.stock_hk_financial_indicator_em.return_value = pd.DataFrame([{"市盈率": 15.5, "市净率": 1.02}])
        ak.stock_individual_info_em.side_effect = RuntimeError("upstream timeout")
        ak.stock_financial_abstract.return_value = pd.DataFrame([metric("归母净利润", 60, 85, 40)])
        called = []
        def subprocess_without_network(args, **kwargs):
            self.assertEqual(args[:2], [sys.executable, asia.__file__])
            self.assertEqual(kwargs["env"]["NO_PROXY"], "*")
            self.assertNotIn("HTTPS_PROXY", kwargs["env"])
            called.append(args[2:])
            payload = asia._provider_payload(ak, *args[2:])
            return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        with patch.object(asia, "datetime", wraps=datetime) as clock, patch.dict(
                os.environ, {"HTTPS_PROXY": "http://unused"}), patch.object(
                asia.subprocess, "run", side_effect=subprocess_without_network):
            clock.now.return_value = datetime(2026, 11, 1, 14)
            hk = asia.get_fundamental_data_cn("0700.HK", "hk")
            cn = asia.get_fundamental_data_cn("600519.SS", "cn")
            invalid = asia.get_fundamental_data_cn("0700.HK;invalid", "hk")
        self.assertEqual(called, [["hk", "00700"], ["cn", "600519"]])
        ak.stock_hk_financial_indicator_em.assert_called_once_with(symbol="00700")
        ak.stock_financial_abstract.assert_called_once_with(symbol="600519")
        self.assertEqual(hk["valuation"]["PE"], 15.5)
        self.assertIsNone(cn["valuation"]["PE"])
        self.assertEqual(cn["ttm"]["parent_net_profit"], 105)
        self.assertTrue(cn["report_notes"])
        self.assertIn("无效股票代码", invalid["signals"][0]["name"])
        with patch.object(asia.subprocess, "run", side_effect=subprocess.TimeoutExpired([], 30)):
            self.assertIn("超时", asia.get_fundamental_data_cn("700", "hk")["signals"][0]["name"])


if __name__ == "__main__":
    unittest.main()
