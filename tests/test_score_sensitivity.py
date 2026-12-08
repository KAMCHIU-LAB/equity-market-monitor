"""Recompute individual votes and exercise both stock CLI output formats offline."""

import io
import json
import sys
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from rich.console import Console

import data_validator
import main
import report
from analyzer import full_analysis
from config import THRESHOLDS
from evaluation.forward_observations import validate_report
from index_market_sessions import session_hours


def vote(name, side, weight):
    return {"name": name, "type": side, "weight": weight}


class ScoreSensitivityTests(unittest.TestCase):
    def test_cvx_holds_trend_fixed_and_can_drop_below_its_cap(self):
        chart = pd.DataFrame({"close": [90.0], "MA50": [100.0], "DIF": [-1.0]})
        buying = vote("反弹", "bullish", 4)
        selling = vote("走弱", "bearish", 3)
        held_at_cap = full_analysis("CVX", chart, technical_signals=[
            buying, vote("资金回流", "bullish", 2), selling,
        ])
        self.assertEqual((held_at_cap["raw_score"], held_at_cap["score"]), (59, 45))
        self.assertEqual(held_at_cap["score_sensitivity"]["votes_tested"], 3)
        self.assertEqual(held_at_cap["score_sensitivity"]["changes"], [])

        released = full_analysis("CVX", chart, technical_signals=[
            vote("中性提示", "neutral", 3), buying, vote("零权重", "bearish", 0),
            selling, vote("相对走弱", "bearish", 1),
        ])
        self.assertTrue(released["trend_capped"])
        self.assertEqual((released["raw_score"], released["score"]), (50, 45))
        sensitivity = released["score_sensitivity"]
        self.assertEqual(sensitivity["votes_tested"], 3)
        self.assertEqual(sensitivity["protocol_20d_band"], "neutral")
        self.assertEqual(sensitivity["changes"], [{
            **buying, "dimension": "技术面", "vote_index": 1, "raw_score": 38, "score": 38,
            "trend_capped": False, "display_band": "BEARISH", "protocol_20d_band": "down",
        }])

    def test_display_only_changes_preserve_separate_equal_votes(self):
        chart = pd.DataFrame({"close": [100.0]})
        echo = vote("相同规则名称", "bullish", 1)
        votes = [vote("规则 A", "bullish", 4), vote("规则 B", "bullish", 4), echo, echo]
        analysis = full_analysis("MSFT", chart, technical_signals=votes)
        sensitivity = analysis["score_sensitivity"]
        self.assertEqual(analysis["score"], 80)
        self.assertEqual(sensitivity["display_band"], "STRONG_BULLISH")
        self.assertEqual(sensitivity["protocol_20d_band"], "up")
        self.assertEqual([row["vote_index"] for row in sensitivity["changes"]], [1, 2, 3, 4])
        for index, row in enumerate(sensitivity["changes"]):
            with self.subTest(vote_index=index):
                expected = full_analysis("MSFT", chart, technical_signals=votes[:index] + votes[index + 1:])
                self.assertEqual(row["score"], expected["score"])
                self.assertEqual(row["display_band"], "BULLISH")
                self.assertEqual(row["protocol_20d_band"], "up")

    def test_protocol_only_change_uses_frozen_cutoffs(self):
        chart = pd.DataFrame({"close": [100.0]})
        with patch.dict(THRESHOLDS, {"buy": 65}):
            analysis = full_analysis("MSFT", chart, technical_signals=[vote("强势", "bullish", 4)])
        self.assertEqual(analysis["score"], 62)
        sensitivity = analysis["score_sensitivity"]
        self.assertEqual((sensitivity["display_band"], sensitivity["protocol_20d_band"]), ("NEUTRAL", "up"))
        change, = sensitivity["changes"]
        self.assertEqual((change["score"], change["display_band"], change["protocol_20d_band"]),
                         (50, "NEUTRAL", "neutral"))


class ScoreSensitivityCliTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.now = datetime(2026, 12, 7, 23, tzinfo=timezone.utc)
        clock = stack.enter_context(patch.object(data_validator, "datetime", wraps=datetime))
        clock.now.return_value = self.now
        stack.enter_context(patch.object(main, "datetime", clock))
        dates = pd.bdate_range(end="2026-12-07", periods=180)
        dates = [day for day in dates if session_hours(day.date())]
        self.bars = pd.DataFrame({"open": 100.0, "close": 100.0, "low": 100.0,
                                  "high": 100.0, "volume": 10000}, index=dates)
        history = pd.DataFrame({"Close": 100.0}, index=pd.bdate_range("2021-12-07", "2026-12-07"))
        quote = {"exchange": "NMS", "currency": "USD", "quoteType": "EQUITY"}

        def ticker(symbol):
            info = {**quote, "sector": "Technology", "trailingPE": 36,
                    "priceToSalesTrailing12Months": 10, "pegRatio": 3} if symbol == "AAPL" else quote
            return SimpleNamespace(info=info, history=lambda **kwargs: history)

        def fetch(symbol):
            if symbol == "NVDA":
                raise OSError("日线源离线 [fixture]")
            return self.bars.tail(59) if symbol == "TSLA" else self.bars

        stack.enter_context(patch.object(main.yf, "Ticker", side_effect=ticker))
        stack.enter_context(patch.object(main, "fetch_stock_data_multi", side_effect=fetch))
        for getter in ("get_news_sentiment", "get_options_analysis", "get_market_context"):
            stack.enter_context(patch.object(main, getter, return_value={}))

    def cli(self, *symbols, machine=False):
        stream = io.StringIO()
        console = Console(file=stream, width=160, color_system=None)
        argv = ["main.py", "-s", *symbols, *(["--json"] if machine else [])]
        with (patch.object(sys, "argv", argv), patch.object(main, "console", console),
              patch.object(report, "console", console), redirect_stdout(stream)):
            main.main()
        return json.loads(stream.getvalue()) if machine else stream.getvalue()

    def test_aapl_38_to_41_exposes_both_pe_votes_on_the_actual_cli_path(self):
        reports = self.cli("AAPL", machine=True)
        self.assertEqual(list(reports), ["AAPL"])
        aapl = reports["AAPL"]
        self.assertEqual(aapl["score"], 38)
        self.assertEqual(aapl["score_evidence"]["forecast_status"], "unvalidated")
        self.assertEqual(validate_report("AAPL", aapl, self.now)[6], 38)
        sensitivity = aapl["score_sensitivity"]
        self.assertEqual(sensitivity["interpretation"], "sensitivity_not_win_probability")
        self.assertEqual((sensitivity["votes_tested"], sensitivity["protocol_20d_band"]), (4, "down"))
        changes = sensitivity["changes"]
        self.assertEqual(len(changes), 4)
        pe_changes = [item for item in changes if "source_group" in item]
        self.assertEqual({item["dimension"] for item in pe_changes}, {"基本面", "历史估值"})
        for item in changes:
            original = aapl["signal_votes"][item["vote_index"] - 1]
            self.assertEqual({k: item[k] for k in original}, original)
            self.assertEqual((item["score"], item["raw_score"], item["weight"], item["type"]), (41, 41, 1, "bearish"))
            self.assertEqual((item["display_band"], item["protocol_20d_band"]), ("NEUTRAL", "neutral"))
        self.assertEqual({item["source_group"] for item in pe_changes}, {"yfinance.info.trailingPE"})

        terminal = self.cli("AAPL")
        self.assertIn("38 → 41 分", terminal)
        self.assertIn("20 日协议 看空 → 无判断", terminal)
        self.assertIn("此演算不提供胜率", terminal)
        self.assertGreaterEqual(terminal.count("共同来源 yfinance.info.trailingPE"), 2)
        self.assertNotIn("自选股方向对比", terminal)

    def test_multi_stock_overview_excludes_failures_and_keeps_requested_coverage(self):
        for symbols, expected in [(("AAPL", "NVDA", "TSLA"), "1/3"),
                                  (("AAPL", "MSFT", "NVDA"), "2/3"), (("NVDA", "TSLA"), "0/2")]:
            with self.subTest(symbols=symbols):
                terminal = self.cli(*symbols)
                self.assertIn(f"自选股方向对比 · 已评分 {expected}", terminal)
                self.assertIn("未纳入对比 · NVDA：", terminal)
                self.assertIn("日线源离线 [fixture]", terminal)
                self.assertNotRegex(terminal, r"(?m)^│\s*(NVDA|TSLA)\s*│")
                if "TSLA" in symbols:
                    self.assertIn("未纳入对比 · TSLA：有效日线 59 根", terminal)

        reports = self.cli("AAPL", "NVDA", "TSLA", machine=True)
        self.assertEqual(list(reports), ["AAPL", "NVDA", "TSLA"])
        self.assertEqual(reports["AAPL"]["score"], 38)
        self.assertIn("日线源离线", reports["NVDA"]["error"])
        self.assertEqual(reports["TSLA"]["score_status"], "insufficient_history")
        for symbol in ("NVDA", "TSLA"):
            self.assertNotIn("score", reports[symbol])
            self.assertNotIn("score_sensitivity", reports[symbol])

    def test_single_failure_and_scored_neutral_keep_distinct_outputs(self):
        failure = self.cli("NVDA")
        self.assertIn("NVDA: 无法获取", failure)
        self.assertEqual(failure.count("日线源离线"), 1)
        self.assertNotIn("自选股方向对比", failure)
        self.assertNotIn("逐票敏感性演算", failure)
        neutral = self.cli("MSFT", machine=True)["MSFT"]
        self.assertEqual(neutral["score"], 50)
        self.assertEqual(neutral["score_sensitivity"]["votes_tested"], 0)
        self.assertEqual(neutral["score_sensitivity"]["changes"], [])
