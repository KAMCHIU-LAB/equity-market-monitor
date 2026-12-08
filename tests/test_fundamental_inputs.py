import unittest
from unittest.mock import patch

from fundamentals import get_fundamental_data


class FundamentalInputTests(unittest.TestCase):
    def evaluate(self, **fields):
        with patch("fundamentals.yf.Ticker") as ticker:
            ticker.return_value.info = {"sector": "Technology", **fields}
            return get_fundamental_data("ABC")

    def test_trailing_and_forward_pe_are_distinct(self):
        result = self.evaluate(forwardPE=8.)
        self.assertIsNone(result["valuation"]["PE"])
        self.assertEqual(result["valuation"]["ForwardPE"], 8.)
        self.assertFalse(any(s["type"] == "bullish" for s in result["signals"]))

    def test_nonpositive_multiples_do_not_become_bargain_or_growth_votes(self):
        for bad in (-12., 0.):
            with self.subTest(bad=bad):
                loss = self.evaluate(trailingPE=bad, forwardPE=8., pegRatio=bad,
                                     priceToSalesTrailing12Months=bad)
                self.assertEqual(loss["valuation"]["PE"], bad)
                self.assertFalse(any(s["type"] == "bullish" for s in loss["signals"]))
                forward_loss = self.evaluate(trailingPE=80., forwardPE=bad)
                self.assertEqual(forward_loss["valuation"]["ForwardPE"], bad)
                self.assertFalse(any(s["type"] == "bullish" for s in forward_loss["signals"]))

    def test_real_zero_growth_margins_and_return_on_equity_survive(self):
        r = self.evaluate(revenueGrowth=0., earningsGrowth=0., earningsQuarterlyGrowth=0.,
                          grossMargins=0., operatingMargins=0., profitMargins=0.,
                          returnOnAssets=0., returnOnEquity=0.)
        for value in r["growth"].values():
            self.assertEqual(value, 0.)
        for key in ("GrossMargin", "OperatingMargin", "NetMargin", "ROE", "ROA"):
            self.assertEqual(r["profitability"][key], 0.)
        self.assertTrue(any("营收" in s["name"] for s in r["signals"]))

    def test_nonfinite_values_and_placeholder_recommendations_are_absent(self):
        for missing in [None, "N/A", "  none  ", "unknown", 123]:
            with self.subTest(missing=missing):
                r = self.evaluate(trailingPE=float("nan"), forwardPE="Infinity",
                                  revenueGrowth="-inf", operatingMargins=float("nan"),
                                  recommendationKey=missing, numberOfAnalystOpinions=float("inf"))
                self.assertIsNone(r["valuation"]["PE"])
                self.assertIsNone(r["valuation"]["ForwardPE"])
                self.assertIsNone(r["growth"]["RevenueGrowth_YoY"])
                self.assertIsNone(r["profitability"]["OperatingMargin"])
                self.assertIsNone(r["analyst"]["Recommendation"])
                self.assertIsNone(r["analyst"]["AnalystCount"])
                self.assertFalse(any(s["type"] != "neutral" for s in r["signals"]))
        self.assertIsNone(self.evaluate()["analyst"]["Recommendation"])

    def test_positive_pe_rules_and_valid_recommendation(self):
        r = self.evaluate(trailingPE=14., forwardPE=5., recommendationKey=" BUY ")
        self.assertEqual(r["analyst"]["Recommendation"], "buy")
        self.assertTrue(any(s["name"].startswith("PE=14") and s["type"] == "bullish"
                            and s["weight"] == 2 for s in r["signals"]))
        self.assertTrue(any("预期盈利高增长" in s["name"] and s["weight"] == 1 for s in r["signals"]))
        self.assertTrue(any("分析师评级" in s["name"] and s["type"] == "bullish" for s in r["signals"]))
