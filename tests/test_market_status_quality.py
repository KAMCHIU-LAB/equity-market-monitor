import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest.mock import patch

import pandas as pd

import main
import market_status
from index_market_sessions import CALENDAR_START, EASTERN, published_sessions


class MarketStatusQualityTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 8, 17, tzinfo=EASTERN)
        self.spy = self.history(self.now, 220)
        self.qqq = self.history(self.now, 200)

    @staticmethod
    def history(as_of, count):
        days = list(published_sessions(CALENDAR_START, as_of))[-count:]
        dates = pd.DatetimeIndex(days, tz=EASTERN)
        closes = pd.Series(range(100, 100 + count), index=dates, dtype=float)
        return pd.DataFrame({"Close": closes, "High": closes + 1})

    def run_cli(self, *, json_output):
        args = ["main.py", "--market-status"] + (["--json"] if json_output else [])
        histories = {"SPY": self.spy, "QQQ": self.qqq}
        output = io.StringIO()
        with (
            patch.object(main, "load_watchlist", return_value=[]),
            patch.object(sys, "argv", args),
            patch.object(market_status, "datetime", wraps=datetime) as clock,
            patch.object(market_status.time, "sleep"),
            patch.object(market_status, "_fetch_with_retry", side_effect=lambda symbol, **_: histories[symbol]),
            redirect_stdout(output),
        ):
            clock.now.side_effect = self.now.astimezone
            main.main()
        return json.loads(output.getvalue()) if json_output else output.getvalue()

    def assert_unknown(self, symbol, reason):
        status = self.run_cli(json_output=True)
        self.assertEqual(status["light"], "unknown")
        self.assertEqual(status["regime"], "unknown")
        self.assertIsNone(status["position_advice"])
        self.assertIsNone(status["position_advice_label"])
        self.assertEqual(status["checklist"], [])
        self.assertEqual(status["signals"], [])
        self.assertIn(reason, status[symbol.lower()]["error"])

        report = self.run_cli(json_output=False)
        self.assertIn("数据不足以判断", report)
        self.assertIn(symbol, report)
        self.assertIn(reason, report)
        for text in ("%", "操作清单", "仓位规则参考", "做多", "加仓", "清仓"):
            self.assertNotIn(text, report)
        return status

    def test_complete_history_keeps_rule_position(self):
        self.qqq.index = self.qqq.index.tz_convert("UTC")
        status = self.run_cli(json_output=True)
        self.assertEqual(status["light"], "green")
        self.assertEqual(status["position_advice"], 85)
        self.assertEqual(status["position_advice_label"], "规则参考")
        self.assertEqual(status["spy"]["latest_bar_date"], "2026-12-08")
        self.assertEqual(status["qqq"]["latest_bar_date"], "2026-12-08")
        allocations = [item for item in status["checklist"] if "仓位" in item]
        self.assertTrue(allocations)
        self.assertTrue(all("%" not in item for item in allocations))

        report = self.run_cli(json_output=False)
        self.assertIn("股票仓位（规则参考）", report)
        self.assertIn("85%", report)
        self.assertIn("日线日期", report)

    def test_insufficient_history_or_empty_index_blocks_position(self):
        for symbol, count, reason in (
            ("SPY", 219, "历史不足"),
            ("QQQ", 199, "历史不足"),
            ("QQQ", 0, "数据获取失败"),
        ):
            with self.subTest(symbol=symbol, count=count):
                history = getattr(self, symbol.lower())
                with patch.object(self, symbol.lower(), history.tail(count)):
                    self.assert_unknown(symbol, reason)

    def test_stale_index_blocks_position(self):
        self.qqq = self.qqq.iloc[:-1]
        status = self.assert_unknown("QQQ", "日线陈旧")
        self.assertEqual(status["qqq"]["latest_bar_date"], "2026-12-07")
        self.assertEqual(status["qqq"]["expected_session"], "2026-12-08")

    def test_intraday_bar_blocks_position_but_prior_closed_bars_remain_usable(self):
        self.now = self.now.replace(hour=12)
        self.spy = self.history(self.now, 220)
        status = self.assert_unknown("QQQ", "日线未确认")
        self.assertEqual(status["qqq"]["expected_session"], "2026-12-07")
        self.qqq = self.history(self.now, 200)
        status = self.run_cli(json_output=True)
        self.assertEqual(status["position_advice"], 85)
        self.assertEqual(status["qqq"]["latest_bar_date"], "2026-12-07")

    def test_early_close_obeys_bar_publication_delay(self):
        close_ready = datetime(2026, 11, 27, 13, 30, tzinfo=EASTERN)
        self.spy = self.history(close_ready, 220)
        self.qqq = self.history(close_ready, 200)
        self.now = close_ready.replace(minute=29)
        status = self.assert_unknown("SPY", "日线未确认")
        self.assertEqual(status["spy"]["expected_session"], "2026-11-25")
        self.now = close_ready
        self.assertEqual(self.run_cli(json_output=True)["position_advice"], 85)

    def test_missing_or_invalid_required_prices_block_position(self):
        with patch.object(self, "spy", self.spy.drop(columns="High")):
            self.assert_unknown("SPY", "缺少有效最高价")
        for value, reason in ((float("nan"), "缺少最新交易日收盘价"), (float("inf"), "收盘价无效")):
            with self.subTest(value=value):
                self.spy.loc[self.spy.index[-1], "Close"] = value
                self.assert_unknown("SPY", reason)
