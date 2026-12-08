import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

import market_context as context


def history(values, dates=None):
    if dates is None:
        dates = pd.bdate_range("2026-01-05", periods=len(values))
    return pd.DataFrame({"Close": values}, index=dates)


def quote_source(frames):
    def ticker(symbol):
        return SimpleNamespace(info={}, history=lambda **kwargs: frames.get(symbol, pd.DataFrame()))
    return patch.object(context.yf, "Ticker", side_effect=ticker)


class MarketContextTests(unittest.TestCase):
    def test_actual_5_and_20_session_windows(self):
        for market, fetch, key in [("us", lambda: context.get_market_context("TEST"), "SPY"),
                                   ("hk", lambda: context.get_market_context_cn_hk("0700.HK", "hk"), "^HSI"),
                                   ("cn", lambda: context.get_market_context_cn_hk("600000.SS", "cn"), "000001.SS")]:
            for count in [2, 5, 6, 20, 21]:
                with self.subTest(market=market, count=count):
                    with quote_source({key: history(range(100, 100+count))}):
                        result = fetch()
                    observed = result["benchmarks"][key]
                    self.assertEqual(observed["change_5d"], round((count + 99) / (count + 94)*100-100, 2)
                                     if count >= 6 else None)
                    self.assertEqual(observed["change_20d"], 20.0 if count >= 21 else None)

    def test_asia_benchmarks_are_observations_without_a_us_regime(self):
        for market, key in [("cn", "000001.SS"), ("hk", "^HSI")]:
            for frames in [{}, {key: history(range(100, 170))}]:
                with self.subTest(market=market, observed=bool(frames)), quote_source(frames):
                    result = context.get_market_context_cn_hk("TEST", market)
                    self.assertEqual(result["market_regime"]["label"], "unknown")
                    self.assertIsNone(result["market_regime"]["score"])
                    self.assertFalse(any(v["weight"] for v in result["signals"]))
                    self.assertEqual(bool(result["benchmarks"]), bool(frames))

    def test_us_missing_and_flat_benchmarks_are_distinct(self):
        flat = history([100.]*60)
        down = history(range(159,99,-1))
        for frames, label in [({}, "unknown"), ({"SPY": flat}, "unknown"),
                              ({"SPY": flat, "QQQ": flat}, "neutral"),
                              ({"SPY": flat, "QQQ": down}, "neutral"),
                              ({"SPY": down, "QQQ": down}, "risk_off")]:
            with self.subTest(label=label), quote_source(frames):
                data = context.get_market_context("TEST")
                self.assertEqual(data["market_regime"]["label"], label)
                if label == "unknown":
                    self.assertIsNone(data["market_regime"]["score"])
                    self.assertFalse(any(v["weight"] for v in data["signals"]))

    def test_dates_cannot_be_mixed_or_extended_past_the_stock_close(self):
        dates = pd.bdate_range("2026-01-05", periods=61)
        stock = history([100.]*61, dates)
        spy = history([100.]*60+[200.], dates)
        qqq = history([100.]*60, dates[:-1])
        with quote_source({"SPY": spy, "QQQ": qqq}):
            report = context.get_market_context("TEST", as_of=dates[-2], stock_history=stock)
        self.assertEqual(report["benchmarks"]["SPY"]["price"], 100.)
        self.assertEqual(report["relative_strength"]["vs_SPY_20d"]["excess_return"], 0.)
        with quote_source({"SPY": spy, "QQQ": qqq}):
            report = context.get_market_context("TEST", as_of=dates[-1], stock_history=stock)
        self.assertNotIn("QQQ", report["benchmarks"])
        self.assertEqual(report["market_regime"]["label"], "unknown")
        self.assertNotIn("vs_QQQ_5d", report["relative_strength"])

    def test_incomplete_or_misaligned_history_does_not_generate_relative_vote(self):
        dates = pd.bdate_range("2026-01-05", periods=55)
        stock = history(range(100,155), dates)
        for spy in [history([100.]*54, dates.delete(-10)),
                    history([100.]*48 + [float("nan")] + [100.]*6, dates)]:
            with self.subTest(rows=len(spy)), quote_source({"SPY": spy, "QQQ": stock, "TEST": stock}):
                report = context.get_market_context("TEST")
                self.assertNotIn("vs_SPY_20d", report["relative_strength"])
                self.assertFalse(any("标普" in s["name"] for s in report["signals"]))

    def test_relative_return_names_give_size_in_percentage_points(self):
        flat = history([100.] * 60)
        for final, expected, direction in [(108., "跑赢标普 8 个百分点", "bullish"),
                                           (92., "跑输标普 8 个百分点", "bearish")]:
            stock = history([100.] * 59 + [final])
            with self.subTest(final=final), quote_source({"SPY": flat, "QQQ": flat}):
                result = context.get_market_context("TEST", stock_history=stock)
                self.assertEqual(len(result["signals"]), 1)
                self.assertEqual(result["signals"][0]["type"], direction)
                self.assertIn(expected, result["signals"][0]["name"])
