import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from valuation_history import get_historical_valuation, get_historical_valuation_cn_hk


class ValuationHistoryCoverageTests(unittest.TestCase):
    def test_nonfinite_snapshot_cannot_create_extreme_pe_vote(self):
        with patch("valuation_history.yf.Ticker") as ticker:
            ticker.return_value.info = {"trailingPE": float("inf"), "forwardPE": float("nan")}
            ticker.return_value.history.return_value = self.frame(2).rename(columns={"close": "Close"})
            report = get_historical_valuation("ABC")
        self.assertIsNone(report["current_pe"])
        self.assertIsNone(report["forward_pe"])
        self.assertFalse(any("PE=" in vote["name"] for vote in report["signals"]))

    def frame(self, years, end="2017-12-29"):
        end = pd.Timestamp(end)
        dates = pd.bdate_range(start=end - pd.DateOffset(years=years), end=end)
        return pd.DataFrame({"close": np.linspace(100, 90, len(dates))}, index=dates)

    def results(self, frame):
        with patch("valuation_history.yf.Ticker") as ticker:
            ticker.return_value.info = {"regularMarketPrice": 500}
            ticker.return_value.history.return_value = frame.rename(columns={"close": "Close"})
            us = get_historical_valuation("ABC")
        asia = get_historical_valuation_cn_hk("0700.HK", "hk", frame)
        return us, asia

    def test_new_listing_cannot_claim_multi_year_coverage(self):
        frame = self.frame(1, end=pd.Timestamp.today().normalize()).tail(125)
        for result in self.results(frame):
            for horizon in (1, 3, 5):
                self.assertIsNone(result[f"price_percentile_{horizon}y"])
            self.assertFalse(any(s["type"] in {"bullish", "bearish"}
                                 for s in result["signals"]))

    def test_historical_replay_anchored_to_observed_close_and_calendar_span(self):
        history = self.frame(1).iloc[6:]  # year opened with a holiday
        for result in self.results(history):
            self.assertEqual(result["history_as_of"], "2017-12-29")
            self.assertEqual(result["price_percentile_1y"], 0.0)
            self.assertIsNone(result["price_percentile_3y"])
            self.assertIsNone(result["price_percentile_5y"])

    def test_minimum_zero_can_vote_and_flat_prices_are_midrank(self):
        for length, index in [(3, 1), (5, 0)]:
            with self.subTest(length=length):
                frame = self.frame(length)
                low = self.results(frame)[index]
                self.assertEqual(low[f"price_percentile_{length}y"], 0.0)
                self.assertTrue(any(f"{length}年价格分位" in s["name"] and s["type"] == "bullish"
                                    for s in low["signals"]))
                flat = self.results(frame.assign(close=100.0))[index]
                self.assertEqual(flat[f"price_percentile_{length}y"], 50.0)
                self.assertFalse(any(s["type"] != "neutral" for s in flat["signals"]))

    def test_sparse_calendar_gap_density_and_duplicate_dates_withhold_percentile(self):
        frame = self.frame(3)
        # The full years around the gap make the aggregate sample look sufficient.
        gap = frame.drop(frame.loc["2016-04-01":"2016-05-30"].index)
        sparse = frame.drop(frame.loc["2016-01-01":"2016-12-31"].index[::3])
        fake = frame.iloc[-130:].loc[frame.iloc[-130:].index.repeat(5)]
        for case in [gap, sparse, fake]:
            for result in self.results(case):
                self.assertIsNone(result["price_percentile_3y"])
                self.assertIsNone(result["price_percentile_5y"])

    def test_minimum_start_coverage_is_checked_independently_of_bar_count(self):
        frame = self.frame(1).iloc[17:]  # more than 200 sessions but missing 3+ weeks
        for result in self.results(frame):
            self.assertIsNone(result["price_percentile_1y"])

    def test_anchor_excludes_unconfirmed_large_move(self):
        frame = self.frame(5, end="2026-12-07")
        later = frame.index[-1] + pd.offsets.BDay(1)
        with patch("valuation_history.yf.Ticker") as ticker:
            ticker.return_value.info = {"regularMarketPrice": 10000., "trailingPE": 25.}
            provider = frame.rename(columns={"close": "Close"})
            ticker.return_value.history.return_value = provider
            measured = get_historical_valuation("ABC", as_of="2026-12-07")
            provider = provider.copy()
            provider.loc[later] = [10000.]
            provider.index = provider.index.tz_localize("America/New_York")
            ticker.return_value.history.return_value = provider
            new = get_historical_valuation("ABC", as_of=pd.Timestamp("2026-12-07"))
        self.assertEqual(new, measured)
        self.assertEqual(new["history_as_of"], "2026-12-07")
        self.assertEqual(new["current_price"], 90.)
        self.assertEqual(new["price_percentile_5y"], 0.)

    def test_missing_exact_completed_day_withholds_price_history_votes(self):
        history = self.frame(5, end="2026-12-04").rename(columns={"close": "Close"})
        for last in ["2026-12-04", "2026-12-08"]:
            with self.subTest(last=last), patch("valuation_history.yf.Ticker") as ticker:
                ticker.return_value.info = {"trailingPE": 25., "forwardPE": 19.}
                provider = history.copy()
                provider.loc[pd.Timestamp(last)] = [55.]
                ticker.return_value.history.return_value = provider
                result = get_historical_valuation("ABC", as_of="2026-12-07")
                self.assertEqual(result["current_pe"], 25.)
                self.assertEqual(result["forward_pe"], 19.)
                self.assertIsNone(result["price_vs_ma200"])
                self.assertIsNone(result["price_percentile_1y"])
                self.assertIsNone(result["price_percentile_3y"])
                self.assertIsNone(result["price_percentile_5y"])
                self.assertFalse(any(s["type"] != "neutral" for s in result["signals"]))
                self.assertIn("2026-12-07", " ".join(s["name"] for s in result["signals"]))
