"""Exercise the individual-stock command line, with offline CSVs and a fixed clock."""

import io
import json
import socket
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

import data_validator
import local_data
import main
import watchlist_loader


class ScoreCliTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(local_data, "FIXTURE_DIR", self.folder))
        stack.enter_context(patch.object(watchlist_loader, "_project_root", return_value=self.folder))
        self.clock = stack.enter_context(patch.object(data_validator, "datetime", wraps=datetime))
        self.clock.now.return_value = datetime(2026, 12, 7, 23, tzinfo=timezone.utc)
        stack.enter_context(patch.object(main, "datetime", self.clock))
        # curl-backed clients bypass Python sockets, so also block provider entry points.
        for obj, name in [
            (main, "get_market_status"), (main, "get_sector_rotation"), (main, "fetch_stock_data_multi"),
            (main.yf, "Ticker"), (socket, "getaddrinfo"), (socket.socket, "connect"), (socket.socket, "connect_ex"),
        ]:
            call = stack.enter_context(patch.object(obj, name, side_effect=AssertionError("offline only")))
            self.addCleanup(call.assert_not_called)

    def bars(self, end="2026-12-07", periods=124):
        return pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0,
                             "close": 100.0, "volume": 10000},
                            index=pd.bdate_range(end=end, periods=periods))

    def cli(self, *symbols, machine=False, local=True):
        argv = ["main.py", *(["--local"] if local else []), "-s", *symbols]
        if machine:
            argv.append("--json")
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()) as out:
            main.main()
        return json.loads(out.getvalue()) if machine else out.getvalue()

    def test_flat_price_discloses_scope_and_no_directional_evidence(self):
        self.bars().to_csv(self.folder / "AAPL.csv")
        a = self.cli("AAPL", machine=True)["AAPL"]
        self.assertEqual(a["data_quality"]["status"], "ok")
        self.assertEqual(a["score"], 50)
        self.assertEqual(a["data_mode"], "local_csv")
        self.assertEqual(a["bar_date"], "2026-12-07")
        self.assertEqual(datetime.fromisoformat(a["observed_at"]), self.clock.now.return_value)
        self.assertIn("中性", a["recommendation"])
        self.assertFalse(any(word in a["recommendation"] for word in ["买入", "卖出", "观望", "减仓", "持有"]))
        ev = a["score_evidence"]
        self.assertEqual(ev["version"], "direction-v2")
        self.assertEqual(ev["interpretation"], "descriptive")
        self.assertEqual(ev["forecast_status"], "unvalidated")
        self.assertEqual(ev["directional_dimensions"], [])
        self.assertEqual(set(ev["field_coverage"]),
                         {"技术面", "基本面", "历史估值", "新闻情绪", "期权资金", "市场背景", "关键价位"})
        self.assertTrue(set(ev["field_coverage"].values()) <= {"observed", "no_data", "not_requested", "unsupported"})
        self.assertEqual(ev["field_coverage"]["技术面"], "observed")
        self.assertEqual(ev["field_coverage"]["基本面"], "not_requested")
        self.assertEqual((ev["bullish_weight"], ev["bearish_weight"], ev["raw_score"]), (0, 0, 50))
        self.assertFalse(ev["strong_conflict"] or ev["trend_capped"])
        terminal = self.cli("AAPL")
        self.assertIn("预测", terminal)
        self.assertIn("验证", terminal)
        self.assertNotIn("操作建议", terminal)
        self.assertNotIn("数据是实时回填", terminal)

    def test_generated_fixture_keeps_its_source_on_second_read(self):
        for attempt in range(2):
            with self.subTest(attempt=attempt), redirect_stderr(io.StringIO()):
                a = self.cli("AAPL", machine=True)["AAPL"]
                self.assertEqual(a["data_mode"], "synthetic")
                self.assertEqual(a["score_evidence"]["forecast_status"], "unvalidated")
                self.assertTrue((self.folder / "AAPL.csv").is_file())
        self.assertIn("模拟行情", self.cli("AAPL"))

    def test_offline_unsupported_combination_fails_before_fetch(self):
        for flag in ["--sector", "--market-status", "--all"]:
            with self.subTest(flag=flag):
                with patch.object(sys, "argv", ["main.py", "--local", "--json", flag, "-s", "AAPL"]), \
                        redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as exit_status:
                    main.main()
                self.assertNotEqual(exit_status.exception.code, 0)
                self.assertIn("--local", err.getvalue())

    def test_batch_quarantines_unusable_rows_and_keeps_independent_warning(self):
        good = self.bars()
        good.to_csv(self.folder / "AAPL.csv")
        bad = good.copy()
        bad.iloc[-2, bad.columns.get_loc("open")] = 150.0
        bad.to_csv(self.folder / "MSFT.csv")
        zero = good.copy()
        zero.loc[zero.index[-1], "volume"] = 0
        zero.to_csv(self.folder / "TSLA.csv")
        results = self.cli("MSFT", "TSLA", "AAPL", machine=True)
        self.assertEqual(set(results), {"MSFT", "TSLA", "AAPL"})
        for symbol, expected in [("AAPL", "ok"), ("TSLA", "warning"), ("MSFT", "error")]:
            with self.subTest(symbol=symbol):
                a = results[symbol]
                self.assertEqual(a["data_quality"]["status"], expected)
                self.assertEqual("score" in a, expected != "error")
                if expected == "error":
                    self.assertEqual(a["score_status"], "invalid_data")
                self.assertEqual("recommendation" in a, expected != "error")
                if expected != "error":
                    self.assertEqual(a["score_evidence"]["forecast_status"], "unvalidated")
        terminal = self.cli("MSFT", "TSLA", "AAPL")
        self.assertIn("MSFT", terminal)
        self.assertIn("交易日", terminal)
        self.assertNotIn("操作建议", terminal)

    def test_minimum_history_and_flat_neutral_have_distinct_outcomes(self):
        for symbol, periods in [("AAPL", 1), ("MSFT", 59), ("TSLA", 60)]:
            self.bars(periods=periods).to_csv(self.folder / f"{symbol}.csv")
        results = self.cli("AAPL", "MSFT", "TSLA", machine=True)
        for symbol in ["AAPL", "MSFT"]:
            a = results[symbol]
            self.assertEqual(a["score_status"], "insufficient_history")
            self.assertNotIn("score", a)
            self.assertNotIn("recommendation", a)
        self.assertEqual(results["TSLA"]["score"], 50)
        self.assertEqual(results["TSLA"]["score_evidence"]["directional_dimensions"], [])
        terminal = self.cli("MSFT")
        self.assertIn("60", terminal)
        self.assertNotRegex(terminal, r"\b\d{1,3}/100\b")

    def test_out_of_date_and_future_records_cannot_publish_current_score(self):
        for end, reason in [("2026-11-02", "过期|陈旧|时效|交易日|缺少"),
                            ("2026-12-11", "未来|晚于|时效|交易日")]:
            with self.subTest(end=end):
                self.bars(end).to_csv(self.folder / "AAPL.csv")
                a = self.cli("AAPL", machine=True)["AAPL"]
                self.assertNotIn("score", a)
                self.assertNotIn("recommendation", a)
                self.assertEqual(a["data_quality"]["status"], "error")
                self.assertRegex(a["error"], reason)
                self.assertNotRegex(self.cli("AAPL"), r"\b\d{1,3}/100\b")

    def test_friday_close_is_current_on_sunday(self):
        self.clock.now.return_value = datetime(2026, 12, 6, 23, tzinfo=timezone.utc)
        self.bars("2026-12-04").to_csv(self.folder / "AAPL.csv")
        a = self.cli("AAPL", machine=True)["AAPL"]
        self.assertEqual(a["data_quality"]["status"], "ok")
        self.assertEqual(a["score"], 50)

    def test_realized_volatility_is_descriptive_and_requires_verified_sessions(self):
        from index_market_sessions import session_hours
        bars = self.bars()
        bars = bars.loc[[bool(session_hours(d.date())) for d in bars.index]]
        with ExitStack() as stack:
            info = {"exchange": "NMS", "currency": "USD", "quoteType": "EQUITY"}
            stack.enter_context(patch.object(main.yf, "Ticker", return_value=SimpleNamespace(info=info)))
            for getter in ("get_fundamental_data", "get_news_sentiment", "get_options_analysis",
                           "get_market_context", "get_historical_valuation"):
                stack.enter_context(patch.object(main, getter, return_value={}))
            fetch = stack.enter_context(patch.object(main, "fetch_stock_data_multi", return_value=bars))
            live = self.cli("AAPL", machine=True, local=False)["AAPL"]
            self.assertEqual(live["snapshot"]["realized_volatility_20d_annualized_pct"], 0.0)
            self.assertEqual(live["score"], 50)
            self.assertIn("已实现波动率", self.cli("AAPL", local=False))
            info["quoteType"] = "ETF"
            etf = self.cli("AAPL", machine=True, local=False)["AAPL"]
            self.assertIsNone(etf["snapshot"]["realized_volatility_20d_annualized_pct"])
            info["quoteType"] = "EQUITY"
            fetch.return_value = bars.drop(bars.index[-5])
            gap = self.cli("AAPL", machine=True, local=False)["AAPL"]
            self.assertIsNone(gap["snapshot"]["realized_volatility_20d_annualized_pct"])
        bars.to_csv(self.folder / "AAPL.csv")
        local = self.cli("AAPL", machine=True)["AAPL"]
        self.assertIsNone(local["snapshot"]["realized_volatility_20d_annualized_pct"])

    def test_provider_intraday_uses_previous_completed_session_only(self):
        self.clock.now.return_value = datetime(2026, 12, 7, 15, 30, tzinfo=timezone.utc)
        bars = self.bars()
        bars.loc[bars.index[-1], ["open", "high", "low", "close"]] = [100, 108, 100, 108]
        quote = {"exchange": "NMS", "currency": "USD", "regularMarketPrice": 108}
        with ExitStack() as stack:
            stack.enter_context(patch.object(main.yf, "Ticker", return_value=SimpleNamespace(info=quote)))
            for getter in ["get_fundamental_data", "get_news_sentiment", "get_options_analysis",
                           "get_market_context", "get_historical_valuation"]:
                stack.enter_context(patch.object(main, getter, return_value={}))
            fetch = stack.enter_context(patch.object(main, "fetch_stock_data_multi"))

            fetch.return_value = bars.copy()
            a = self.cli("AAPL", machine=True, local=False)["AAPL"]
            self.assertEqual(a["data_mode"], "provider")
            self.assertEqual(a["bar_date"], "2026-12-04")
            self.assertEqual(a["ignored_partial_bar"], "2026-12-07")
            self.assertEqual(a["price"], 100)
            self.assertEqual(a["score"], 50)
            self.assertEqual(a["data_quality"]["status"], "warning")
            self.assertIn("2026-12-07", " ".join(a["data_quality"]["warnings"]))

            incomplete = bars.drop(index=pd.Timestamp("2026-12-04"))
            future = bars.rename(index={pd.Timestamp("2026-12-07"): pd.Timestamp("2026-12-08")})
            duplicate = pd.concat([bars, bars.tail(1)])
            for name, malformed in [("no prior close", incomplete), ("future date", future),
                                    ("repeated date", duplicate), ("unsorted dates", bars.iloc[::-1])]:
                with self.subTest(name=name):
                    fetch.return_value = malformed
                    blocked = self.cli("AAPL", machine=True, local=False)["AAPL"]
                    self.assertEqual(blocked["score_status"], "invalid_data")
                    self.assertNotIn("score", blocked)

        bars.to_csv(self.folder / "AAPL.csv")
        local = self.cli("AAPL", machine=True)["AAPL"]
        self.assertEqual(local["score_status"], "invalid_data")
        self.assertNotIn("score", local)

    def test_requested_source_exclusions_are_honored_by_provider_cli(self):
        with ExitStack() as stack:
            stack.enter_context(patch.object(main, "fetch_stock_data_multi", return_value=self.bars()))
            stack.enter_context(patch.object(main.yf, "Ticker", return_value=SimpleNamespace(info={})))
            providers = {name: stack.enter_context(patch.object(main, name, return_value={}))
                         for name in ("get_fundamental_data", "get_options_analysis", "get_news_sentiment",
                                      "get_market_context", "get_historical_valuation")}
            report = self.cli("AAPL", "--no-fundamentals", "--no-options", machine=True, local=False)["AAPL"]
            for name in ("get_fundamental_data", "get_options_analysis"):
                providers[name].assert_not_called()
            for field in ("基本面", "期权资金"):
                self.assertEqual(report["score_evidence"]["field_coverage"][field], "not_requested")
            providers["get_historical_valuation"].assert_called_once()

    def test_empty_analyst_fields_do_not_count_as_coverage(self):
        example = {"snapshot": {}, "fundamental_data": {"analyst": {"Recommendation": "N/A"}}}
        self.assertEqual(main._field_coverage(example, False, "us")["基本面"], "no_data")
        example["fundamental_data"]["growth"] = {"RevenueGrowth_YoY": 0.0}
        self.assertEqual(main._field_coverage(example, False, "us")["基本面"], "observed")

    def test_conflict_is_disclosed_without_reversing_evidence(self):
        # The last day has RSI/DIF bullish divergence and downside MA breaks.
        rng = np.random.default_rng(1)
        returns = np.clip(rng.normal(0.0005, 0.025, 124), -0.12, 0.12)
        close = 100 * np.cumprod(1 + returns)
        opening = np.r_[100.0, close[:-1]]
        bars = pd.DataFrame({"open": opening, "close": close,
                             "low": np.minimum(opening, close) * 0.99,
                             "high": np.maximum(opening, close) * 1.01,
                             "volume": rng.integers(100, 10000, len(close))}, index=self.bars().index)
        bars.to_csv(self.folder / "AAPL.csv")
        a = self.cli("AAPL", machine=True)["AAPL"]
        ev = a["score_evidence"]
        self.assertTrue(ev["strong_conflict"])
        raw = min(100, max(0, 50 + 3 * (ev["bullish_weight"] - ev["bearish_weight"])))
        self.assertEqual(ev["raw_score"], raw)
        self.assertEqual(a["score"], min(raw, 45) if ev["trend_capped"] else raw)
        self.assertIn("技术面", ev["directional_dimensions"])
        terminal = self.cli("AAPL")
        self.assertIn("冲突", terminal)
        for inaccurate in ["因多空冲突向中性调整", "建议减仓", "操作建议", "强烈买入 / 坚定持有"]:
            self.assertNotIn(inaccurate, terminal)
