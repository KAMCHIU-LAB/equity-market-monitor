import unittest

import pandas as pd

from analyzer import full_analysis, get_recommendation
from fundamentals import _evaluate_fundamentals
from indicators import calc_all_indicators
from levels import find_support_resistance
from options_flow import _calc_put_call_ratio, _detect_unusual_activity, _generate_options_signals
from patterns import detect_all_patterns
from signals import check_volume_signals, detect_all_signals


def signal(kind, weight):
    return {"name": kind, "type": kind, "weight": weight}


class ScoreRulesTests(unittest.TestCase):
    def test_flat_series_is_neutral_through_indicators_patterns_and_levels(self):
        for price, wick, days in [(100., 0., 124), (100., 1., 124), (123.45, 0.01, 240),
                                  (0.10, 0.01, 240), (16.13, 0.1, 240)]:
            with self.subTest(price=price, wick=wick, days=days):
                bars = pd.DataFrame({"open": price, "high": price + wick, "low": price - wick,
                                     "close": price, "volume": 10000},
                                    index=pd.bdate_range("2024-01-02", periods=days))
                chart = detect_all_patterns(calc_all_indicators(bars))
                levels = find_support_resistance(chart)
                result = full_analysis("TEST", chart, technical_signals=detect_all_signals(chart),
                                       levels_data=levels)
                self.assertEqual(result["trend"]["direction"], "横盘震荡")
                self.assertEqual(result["score"], 50)
                self.assertEqual(result["recommendation"][0], "NEUTRAL")
                self.assertEqual(result["score_evidence"]["directional_dimensions"], [])
                self.assertTrue(all(row["price"] > 0 for row in levels["supports"] + levels["resistances"]))

    def test_conflict_strength_cannot_reverse_direction(self):
        chart = pd.DataFrame({"close": [100.]})
        for n in range(0, 12):
            for kind, other, sign in [("bullish", "bearish", 1), ("bearish", "bullish", -1)]:
                with self.subTest(n=n, kind=kind):
                    votes = [signal(kind, 2) for _ in range(n)] + [signal(other, 3)]
                    old = full_analysis("TEST", chart, technical_signals=votes)
                    new = full_analysis("TEST", chart, technical_signals=votes + [signal(kind, 3)])
                    self.assertGreaterEqual(sign * (new["score"] - old["score"]), 0)
                    self.assertTrue(new["conflicts"])
                    self.assertEqual(new["score"], new["raw_score"])

    def test_sell_downgrade_preserves_the_extra_bearish_vote(self):
        chart = pd.DataFrame({"close": [100.]})
        data = {"sector": "Technology", "valuation": {"PEG": .8, "PE": 80, "PS": 20},
                "growth": {"RevenueGrowth_YoY": 1}, "profitability": {"GrossMargin": 15, "NetMargin": 1}}
        scores = []
        for recommendation in ["hold", "sell"]:
            votes = _evaluate_fundamentals({**data, "analyst": {"Recommendation": recommendation}})
            result = full_analysis("TEST", chart, fundamental_data={"signals": votes})
            scores.append(result["score"])
        self.assertEqual(scores, [35, 26])
        self.assertTrue(result["score_evidence"]["strong_conflict"])

    def test_directional_evidence_and_cap(self):
        chart = pd.DataFrame({"close": [90.], "MA50": [100.], "DIF": [-1.]})
        result = full_analysis("TEST", chart, technical_signals=[signal("bullish", 4)],
                               valuation_data={"signals": [signal("bullish", 0), signal("neutral", 3)]},
                               options_data={"signals": [signal("bearish", 1)]})
        self.assertEqual(result["score"], 45)
        self.assertEqual(result["score_evidence"], {
            "version": "direction-v2", "interpretation": "descriptive", "forecast_status": "unvalidated",
            "strong_conflict": False, "directional_dimensions": ["技术面", "期权资金"],
            "bullish_weight": 4, "bearish_weight": 1, "raw_score": 59, "trend_capped": True})

    def test_volume_event_counts_once(self):
        for close, ratio, weights in [(97, 3.1, [4]), (97, 2, [3]), (100, 3.1, []),
                                      (103, 3.1, [2])]:
            with self.subTest(close=close, ratio=ratio):
                chart = pd.DataFrame({"close": [100., close], "VOL_RATIO": [1, ratio]})
                votes = check_volume_signals(chart, 1)
                self.assertEqual([v["weight"] for v in votes if v["type"] != "neutral"], weights)

    def test_high_volume_ma20_crossing_is_evidence_for_the_same_event(self):
        for previous_ma, crossed in [(101., False), (99., True), (100., True)]:
            with self.subTest(previous_ma=previous_ma):
                chart = pd.DataFrame({"close": [100., 97.], "MA20": [previous_ma, 100.],
                                      "VOL_RATIO": [1., 3.1]})
                result = full_analysis("TEST", chart, technical_signals=detect_all_signals(chart))
                self.assertEqual(result["score"], 38)
                self.assertEqual(result["score_evidence"]["bearish_weight"], 4)
                notes = [item for item in result["all_signals"] if "跌破 MA20" in item["name"]]
                self.assertEqual(bool(notes), crossed)
                if notes:
                    self.assertEqual(notes[0]["weight"], 0)

    def test_extreme_put_call_ratio_reaches_its_intended_band(self):
        for ratio, expected in [(1.5, 0), (1.6, 2), (2, 2), (2.01, 3)]:
            with self.subTest(ratio=ratio):
                items = _generate_options_signals({"volume_pcr": ratio}, None, None, [])
                self.assertEqual(sum(s["weight"] for s in items if s["type"] == "bearish"), expected)

    def test_option_missing_counts_are_unknown_while_observed_zero_remains_zero(self):
        calls = pd.DataFrame({"volume": [1000.], "openInterest": [150.]})
        for quantity, expected in [([float("nan")], None), ([100., float("nan")], None),
                                   ([], None), ([0.], 0.), ([100.], .1)]:
            with self.subTest(quantity=quantity):
                puts = pd.DataFrame({"volume": quantity, "openInterest": [150.] * len(quantity)})
                ratio = _calc_put_call_ratio(calls, puts)
                self.assertEqual(ratio["volume_pcr"], expected)
                self.assertEqual(ratio["total_call_volume"], 1000)
                if expected is None:
                    self.assertIsNone(ratio["total_put_volume"])
                    votes = _generate_options_signals(ratio, None, None, [])
                    self.assertFalse(any("成交量比" in v["name"] and v["weight"] for v in votes))
        missing_cols = _calc_put_call_ratio(calls, pd.DataFrame({"strike": [100.]}))
        self.assertIsNone(missing_cols["volume_pcr"])
        self.assertIsNone(missing_cols["oi_pcr"])

    def test_call_and_put_activity_retain_volume_without_inferring_trade_side(self):
        calls = pd.DataFrame({"volume": [1000.], "openInterest": [150.], "strike": [100.],
                              "lastPrice": [1.]})
        unusual = _detect_unusual_activity(calls, calls, "TEST")
        self.assertEqual({row["type"] for row in unusual}, {"CALL", "PUT"})
        for row in unusual:
            self.assertNotIn("新建", row["signal"])
        votes = _generate_options_signals(None, None, None, unusual)
        self.assertEqual(len(votes), 2)
        self.assertTrue(all(v["type"] == "neutral" and v["weight"] == 0 for v in votes))

    def test_band_edges(self):
        for score, expected in [(0,"STRONG_BEARISH"), (19,"STRONG_BEARISH"), (20,"BEARISH"),
                                (39,"BEARISH"), (40,"NEUTRAL"), (59,"NEUTRAL"), (60,"BULLISH"),
                                (79,"BULLISH"), (80,"STRONG_BULLISH"), (100,"STRONG_BULLISH")]:
            with self.subTest(score=score):
                self.assertEqual(get_recommendation(score)[0], expected)
