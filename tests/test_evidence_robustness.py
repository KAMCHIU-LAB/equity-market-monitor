"""Exercise grouped leave-out checks and their offline production output."""

import io
import json
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
from rich.console import Console

import data_validator
import local_data
import main
import market_context
import signals
import report
from analyzer import full_analysis
from indicators import calc_all_indicators


def vote(name, side="bearish", weight=1, source=None):
    item = {"name": name, "type": side, "weight": weight}
    if source is not None:
        item["source_group"] = source
    return item


class RobustnessTests(TestCase):
    flat = pd.DataFrame({"close": [100.0]})
    down = pd.DataFrame({"close": [90.0], "MA50": [100.0], "DIF": [-1.0]})

    def test_joint_source_change_that_no_single_vote_or_dimension_reveals(self):
        a = full_analysis(
            "AAPL", self.flat,
            fundamental_data={"signals": [vote("PE threshold", source="trailingPE")]},
            valuation_data={"signals": [vote("PE percentile", source="trailingPE")]},
            technical_signals=[vote("technical rule")],
            sentiment_data={"signals": [vote("headline rule")]},
            context_data={"signals": [vote("benchmark rule", source="one_off")]},
        )
        result = a["evidence_robustness"]
        self.assertEqual(a["score"], 35)
        self.assertTrue(all(c["protocol_20d_band"] == "down" for c in a["score_sensitivity"]["changes"]))
        self.assertEqual(result["status"], "band_sensitive")
        self.assertEqual(result["protocol_20d_band"], "down")
        self.assertEqual(result["fixed_cap_score_range"], [35, 41])
        self.assertEqual(result["unannotated_votes"], 2)
        self.assertEqual(result["source_groups"], {"dominant": ["trailingPE"], "cases": [{
            "name": "trailingPE", "vote_indices": [2, 5], "raw_score": 41, "score": 41,
            "trend_capped": False, "protocol_20d_band": "neutral",
        }]})
        dimensions = result["dimensions"]
        self.assertEqual(len(dimensions["cases"]), 5)
        self.assertTrue(all(c["protocol_20d_band"] == "down" and c["score"] == 38 for c in dimensions["cases"]))

    def test_stock_bars_link_technical_and_relative_strength_votes_across_dimensions(self):
        df = pd.DataFrame({"open": [100.] * 60, "close": [100.] * 60, "low": [99.] * 60,
                           "high": [101.] * 60, "volume": [1000.] * 60})
        df = calc_all_indicators(df)
        df.loc[df.index[-1], ["pattern_name", "pattern_type", "pattern_weight"]] = ["example", "bullish", 2]
        technical = signals.detect_all_signals(df)
        context = market_context._generate_context_signals({}, {"vs_SPY_20d": {"excess_return": 12}},
                                                          {"label": "risk_on"})
        self.assertNotIn("source_group", context[0])
        analysis = full_analysis("AAPL", df, technical_signals=technical, context_data={"signals": context})
        votes = analysis["evidence_robustness"]["source_groups"]["cases"]
        group, = [case for case in votes if case["name"] == "stock.daily_bars"]
        self.assertGreaterEqual(len(group["vote_indices"]), 2)
        self.assertEqual(group["score"], 53)  # Only the benchmark's bullish vote remains.

    def test_single_vote_flip_inside_offsetting_dimension_reaches_summary(self):
        analysis = full_analysis("AAPL", self.flat, technical_signals=[
            vote("positive", "bullish", 4), vote("negative", "bearish", 4)])
        result = analysis["evidence_robustness"]
        self.assertEqual(result["single_vote_band_changes"], [1, 2])
        self.assertEqual(result["status"], "band_sensitive")
        self.assertEqual(result["fixed_cap_score_range"], [38, 62])
        self.assertEqual(result["dimensions"]["cases"][0]["score"], 50)

    def test_whole_dimension_is_recomputed_without_assigning_unannotated_sources(self):
        a = full_analysis("MSFT", self.flat, technical_signals=[vote("a"), vote("b")],
                          fundamental_data={"signals": [vote("c", weight=3)]})
        result = a["evidence_robustness"]
        self.assertEqual(result["source_groups"], {"cases": [], "dominant": []})
        self.assertEqual(result["unannotated_votes"], 3)
        technical, fundamental = result["dimensions"]["cases"]
        self.assertEqual((technical["vote_indices"], technical["score"], technical["protocol_20d_band"]),
                         ([1, 2], 41, "neutral"))
        self.assertEqual(fundamental["score"], 44)
        self.assertEqual(result["dimensions"]["dominant"], ["基本面"])

    def test_fixed_cap_is_separate_from_removing_the_cap_alone(self):
        signals = [vote("bullish", "bullish", 4)]
        analysis = full_analysis("CVX", self.down, technical_signals=signals)
        capped = analysis["evidence_robustness"]
        self.assertEqual(capped["status"], "band_sensitive")
        self.assertEqual(capped["fixed_cap_score_range"], [45, 45])
        self.assertEqual(capped["trend_cap"], {
            "condition": "强势下跌", "limit": 45, "applies": True, "binding": True, "uncapped_score": 62,
            "uncapped_protocol_20d_band": "up", "removal_changes_band": True,
        })
        case, = capped["dimensions"]["cases"]
        self.assertEqual((case["raw_score"], case["score"], case["trend_capped"]), (50, 45, True))
        self.assertEqual(case["protocol_20d_band"], "neutral")
        stream = io.StringIO()
        with patch.object(report, "console", Console(file=stream, width=165, color_system=None)):
            report.generate_report(analysis)
        self.assertIn("保留强势下跌 45 分封顶", stream.getvalue())
        self.assertIn("仅取消趋势封顶：45 → 62 分 · 无判断 → 看多", stream.getvalue())

        uncapped = full_analysis("CVX", self.flat, technical_signals=signals)["evidence_robustness"]
        self.assertEqual(uncapped["fixed_cap_score_range"], [50, 62])
        self.assertFalse(uncapped["trend_cap"]["applies"] or uncapped["trend_cap"]["removal_changes_band"])
        nonbinding = full_analysis("CVX", self.down, technical_signals=[vote("down", weight=4)])
        result = nonbinding["evidence_robustness"]
        self.assertTrue(result["trend_cap"]["applies"])
        self.assertFalse(result["trend_cap"]["binding"])
        self.assertEqual(result["fixed_cap_score_range"], [38, 45])
        self.assertTrue(result["dimensions"]["cases"][0]["trend_capped"])

    def test_neutral_threshold_and_opposing_votes_are_distinct_from_no_votes(self):
        for weight, score, band in ((3, 59, "neutral"), (4, 62, "up")):
            with self.subTest(weight=weight):
                a = full_analysis("CVX", self.down, technical_signals=[vote("up", "bullish", weight)])
                cap = a["evidence_robustness"]["trend_cap"]
                self.assertEqual((cap["uncapped_score"], cap["uncapped_protocol_20d_band"]), (score, band))
                self.assertEqual(cap["removal_changes_band"], band != "neutral")

        mixed = full_analysis("CVX", self.flat, technical_signals=[vote("bull", "bullish"), vote("bear")])
        result = mixed["evidence_robustness"]
        self.assertEqual(result["status"], "unchanged_in_tested_cases")
        self.assertTrue(result["opposing_votes"])
        self.assertFalse(result["strong_conflict"])
        strong = full_analysis("CVX", self.flat, technical_signals=[vote("bull", "bullish", 3), vote("bear", weight=3)])
        self.assertTrue(strong["evidence_robustness"]["strong_conflict"])
        no_votes = full_analysis("CVX", self.flat, technical_signals=[vote("neutral", "neutral", 3),
                                                                       vote("zero", weight=0)])
        result = no_votes["evidence_robustness"]
        self.assertEqual((result["status"], result["directional_votes"], result["protocol_20d_band"]),
                         ("no_votes", 0, "neutral"))
        self.assertEqual(result["dimensions"], {"cases": [], "dominant": []})


class RobustnessOutputTests(TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.folder = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(patch.object(local_data, "FIXTURE_DIR", self.folder))
        clock = self.stack.enter_context(patch.object(data_validator, "datetime", wraps=datetime))
        clock.now.return_value = datetime(2026, 12, 7, 23, tzinfo=timezone.utc)
        self.stack.enter_context(patch.object(main, "datetime", clock))
        self.bars = pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 10000},
                                 index=pd.bdate_range(end="2026-12-07", periods=124))

    def run_stocks(self, symbols, *, machine=False, local=False):
        stream = io.StringIO()
        console = Console(file=stream, width=165, color_system=None)
        with (patch.object(main, "console", console), patch.object(report, "console", console),
              redirect_stdout(stream), redirect_stderr(io.StringIO())):
            main.run(symbols, verbose=False, json_output=machine, use_local=local)
        return json.loads(stream.getvalue()) if machine else stream.getvalue()

    def test_provider_scope_grouped_report_failure_and_legacy_snapshots(self):
        def fetch(symbol):
            if symbol == "NVDA":
                raise OSError("fixture provider unavailable")
            return self.bars.copy()

        self.stack.enter_context(patch.object(main, "fetch_stock_data_multi", side_effect=fetch))
        self.stack.enter_context(patch.object(main.yf, "Ticker", return_value=SimpleNamespace(info={"exchange": "NMS"})))
        for name, response in {
            "get_fundamental_data": {"valuation": {"PE": 35}, "signals": [vote("expensive", source="trailingPE")]},
            "get_historical_valuation": {"current_pe": 35, "signals": [vote("high percentile", source="trailingPE")]},
            "get_options_analysis": {}, "get_news_sentiment": {}, "get_market_context": {},
            "get_fundamental_data_cn": {}, "get_historical_valuation_cn_hk": {}, "get_market_context_cn_hk": {},
        }.items():
            self.stack.enter_context(patch.object(main, name, return_value=response))
        self.stack.enter_context(patch.object(main, "detect_technical_signals", return_value=[vote("weak", weight=3)]))
        symbols = ["AAPL", "NVDA", "0700.HK"]
        outputs = self.run_stocks(symbols, machine=True)
        result = outputs["AAPL"]["evidence_robustness"]
        self.assertEqual(result["scope"]["data_mode"], "provider")
        self.assertEqual(result["scope"]["field_coverage"], outputs["AAPL"]["score_evidence"]["field_coverage"])
        self.assertEqual(result["scope"]["field_coverage"]["新闻情绪"], "no_data")
        self.assertEqual(result["source_groups"]["cases"][0]["score"], 41)
        self.assertIsNone(result["forecast_probability"])
        self.assertEqual(result["forecast_status"], "unvalidated")
        coverage = outputs["0700.HK"]["evidence_robustness"]["scope"]["field_coverage"]
        self.assertEqual((coverage["期权资金"], coverage["新闻情绪"]), ("unsupported", "unsupported"))
        self.assertIn("fixture provider unavailable", outputs["NVDA"]["error"])
        self.assertNotIn("evidence_robustness", outputs["NVDA"])
        terminal = self.run_stocks(symbols)
        self.assertIn("trailingPE（看空 → 无判断, 35 → 41 分）", terminal)
        self.assertIn("档位有变化", terminal)
        self.assertIn("自选股方向对比 · 已评分 2/3", terminal)
        self.assertIn("暂不支持：新闻情绪、期权资金", terminal)

        previous = main.analyze_symbol("AAPL", verbose=False)
        previous.pop("evidence_robustness")
        self.assertNotIn("evidence_robustness", main._to_json({"AAPL": previous})["AAPL"])
        stream = io.StringIO()
        with patch.object(report, "console", Console(file=stream, width=165, color_system=None)):
            report.generate_report(previous)
            report.generate_summary_table({"AAPL": previous})
        self.assertIn("逐票敏感性演算", stream.getvalue())
        self.assertNotIn("20 日档位检验：", stream.getvalue())

    def test_local_warning_synthetic_and_invalid_data_stay_distinct(self):
        self.stack.enter_context(patch.object(main, "fetch_stock_data_multi", side_effect=AssertionError("offline")))
        self.bars.assign(volume=0).to_csv(self.folder / "MSFT.csv")
        self.bars.head(0).to_csv(self.folder / "NVDA.csv")
        symbols = ["MSFT", "NVDA", "AAPL"]
        outputs = self.run_stocks(symbols, machine=True, local=True)
        result = outputs["MSFT"]["evidence_robustness"]
        self.assertEqual(result["status"], "no_votes")
        self.assertEqual(result["scope"]["data_mode"], "local_csv")
        self.assertEqual(result["scope"]["data_quality_status"], "warning")
        self.assertEqual(result["scope"]["field_coverage"]["基本面"], "not_requested")
        self.assertEqual(outputs["NVDA"]["score_status"], "invalid_data")
        self.assertNotIn("evidence_robustness", outputs["NVDA"])
        self.assertEqual(outputs["AAPL"]["evidence_robustness"]["scope"]["data_mode"], "synthetic")
        terminal = self.run_stocks(symbols, local=True)
        for text in ("无方向票", "质量告警", "未请求：", "模拟行情"):
            self.assertIn(text, terminal)
