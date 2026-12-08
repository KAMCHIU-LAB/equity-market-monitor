import gzip
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from evaluation import market_timing_check as timing
import market_status


class MarketTimingTests(unittest.TestCase):
    def test_protocol_guard_rejects_modified_bytes(self):
        self.assertEqual(timing.verify_protocol(), timing.FROZEN_PROTOCOL_SHA)
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "protocol.md"
            altered.write_bytes(timing.PROTOCOL.read_bytes() + b"\n")
            with patch.object(timing, "PROTOCOL", altered):
                with self.assertRaisesRegex(ValueError, "Frozen protocol SHA-256 mismatch"):
                    timing.verify_protocol()

    def test_archive_scales_ohlc_with_adjusted_close_and_preserves_bad_open(self):
        chart = {"meta": {"symbol": "BIL", "currency": "USD", "exchangeTimezoneName": "America/New_York",
                          "dataGranularity": "1d"},
                 "timestamp": [1704205800, 1704292200],
                 "indicators": {"quote": [{"open": [100, None], "high": [104, 108], "low": [95, 100],
                                           "close": [102, 106]}],
                                "adjclose": [{"adjclose": [51, 106]}]}}
        payload = gzip.compress(json.dumps({"chart": {"error": None, "result": [chart]}}).encode())
        bars = timing.read_chart(payload, "BIL")
        self.assertEqual(timing.labels(bars.index), ["2024-01-02", "2024-01-03"])
        self.assertEqual(bars.iloc[0].to_dict(), {"Open": 50, "High": 52, "Low": 47.5, "Close": 51})
        self.assertTrue(pd.isna(bars["Open"].iloc[1]))

    def test_production_window_needs_current_bar_and_excludes_exact_year_ago_and_future(self):
        dates = pd.bdate_range("2023-02-27", "2024-03-05")
        bars = pd.DataFrame({"Close": 100.0, "High": 101.0}, index=dates)
        bars.loc["2023-02-28", "High"] = 10_000
        bars.loc["2024-02-29", "Close"] = 100.004
        bars.loc["2024-03-04":, ["Close", "High"]] = 10_000
        sessions = pd.to_datetime(["2024-02-27", "2024-02-29", "2024-03-01"])
        qqq = bars.drop(sessions[[0, 2]])
        with patch.object(market_status, "_evaluate_status", wraps=market_status._evaluate_status) as score:
            replay = timing.historical_signals({"SPY": bars, "QQQ": qqq}, sessions)
        first, middle, last = replay.iloc[0], replay.iloc[1], replay.iloc[2]
        self.assertEqual(first["rule"], 0.0)
        self.assertTrue(pd.isna(first["position_pct"]))
        self.assertIn("QQQ", first["failure"])
        spy, _ = score.call_args_list[1].args
        self.assertEqual(spy["price"], spy["ma200"])  # Display rounding must not define the flag.
        self.assertTrue(middle["above200"])
        self.assertEqual(spy["drawdown_from_high"], -0.99)
        self.assertEqual(middle["rule"], market_status._evaluate_status(*score.call_args_list[1].args)[3] / 100)
        self.assertTrue(pd.isna(last["position_pct"]))
        self.assertEqual(last["rule"], middle["rule"])
        truncated = timing.historical_signals(
            {"SPY": bars.loc[:sessions[-1]], "QQQ": qqq.loc[:sessions[-1]]}, sessions)
        pd.testing.assert_frame_equal(replay, truncated)

    def test_train_targets_and_bil_complement(self):
        training = pd.DataFrame({"rule": [0.0, 0.85, 0.85], "above200": [None, True, False]})
        constant, p = timing.fit_training(training)
        self.assertAlmostEqual(constant, 1.7 / 3)
        self.assertEqual(p, 0.5)
        signals = pd.DataFrame({"rule": [0.3, 0.85], "trend_state": [False, True]})
        targets = timing.targets(signals, constant, p)
        np.testing.assert_allclose(targets["sma200"], [constant - 0.15, constant + 0.15])
        np.testing.assert_allclose(targets["bil"], [0, 0])
        np.testing.assert_allclose(timing.targets(signals, 0.99, p)["sma200"], [0.84, 1])
        np.testing.assert_allclose(timing.targets(signals, 0.01, p)["sma200"], [0, 0.16])
        sleeves = pd.DataFrame({"SPY": [0.5, -0.35], "BIL": [0.01, 0.02]})
        simulated = timing.simulate(sleeves, targets, 5)
        np.testing.assert_allclose(simulated.returns["bil"], [1.01 / 1.0005 - 1, 0.02])
        np.testing.assert_allclose(simulated.turnover["bil"], [1 / 1.0005, 0])

    def test_sma200_can_trade_when_production_rejects_high(self):
        index = pd.bdate_range("2023-01-03", "2024-01-02")
        bars = pd.DataFrame({"Close": np.arange(1, len(index) + 1), "High": np.nan}, index=index)
        replay = timing.historical_signals({"SPY": bars, "QQQ": bars}, index[-1:]).iloc[0]
        self.assertTrue(pd.isna(replay["position_pct"]))
        self.assertIn("最高价", replay["failure"])
        self.assertTrue(replay["above200"])
        self.assertTrue(replay["trend_state"])

    def test_open_alignment_discards_fold_edges_and_rejects_missing_execution_prices(self):
        dates = pd.bdate_range("2021-12-27", periods=10)
        spy = pd.DataFrame({"Open": [100, 110, 121, 120, 130, 131, 140, 150, 140, 130]}, index=dates)
        bil = pd.DataFrame({"Open": [np.nan, 10, 11, 10, 11, np.nan, 20, 21, 22, 20]}, index=dates)
        for start in (0, 5):
            signals = pd.DataFrame(index=dates[start:start + 5])
            result = timing.execution_intervals({"SPY": spy, "BIL": bil}, signals)
            self.assertEqual(list(result.index), list(dates[start:start + 3]))
            self.assertAlmostEqual(result["SPY"].iloc[0], spy["Open"].iloc[start + 2] / spy["Open"].iloc[start + 1] - 1)
            self.assertAlmostEqual(result["BIL"].iloc[-1], bil["Open"].iloc[start + 4] / bil["Open"].iloc[start + 3] - 1)
            for symbol, source in (("SPY", spy), ("BIL", bil)):
                broken = {"SPY": spy, "BIL": bil, symbol: source.drop(dates[start + 2])}
                with self.assertRaisesRegex(ValueError, f"Broken {symbol} execution-price continuity"):
                    timing.execution_intervals(broken, signals)

    def test_fees_use_actual_initial_purchases_and_two_drifted_legs(self):
        sleeves = pd.DataFrame({"SPY": [0.20, 0.00], "BIL": [0.00, 0.00]})
        targets = pd.DataFrame({"constant": [0.60, 0.60]})
        for rate in (5, 10):
            with self.subTest(rate=rate):
                fee = rate / 10_000
                simulation = timing.simulate(sleeves, targets, rate)
                stock_before = 0.60 * 1.2 / 1.12
                bil_before = 0.40 / 1.12
                second_capital = (1 - fee * (stock_before - bil_before)) / (1 - fee * 0.20)
                stock_sale = stock_before - 0.60 * second_capital
                bil_buy = 0.40 * second_capital - bil_before
                self.assertGreater(stock_sale, 0)
                self.assertGreater(bil_buy, 0)
                np.testing.assert_allclose(simulation.turnover["constant"], [1 / (1 + fee), stock_sale + bil_buy])
                np.testing.assert_allclose(simulation.returns["constant"],
                                           [1.12 / (1 + fee) - 1, -fee * (stock_sale + bil_buy)])

    def test_circular_sampling_and_paired_intervals_against_direct_draws(self):
        rng = np.random.default_rng(timing.SEED)
        generator = np.random.default_rng(timing.SEED)
        folds, moments = [], []
        for n in (23, 41):
            chosen = timing.circular_indices(n, rng, draws=9, block_size=20)
            starts = generator.integers(n, size=(9, (n + 19) // 20))
            expected = [[(start + step) % n for start in row for step in range(20)][:n] for row in starts]
            np.testing.assert_array_equal(chosen, expected)
            values = np.linspace(-0.03, 0.04, n)
            returns = pd.DataFrame({"rule": values, "constant": values[::-1] * 0.8, "sma200": values * -1.1})
            folds.append(returns.to_numpy()[expected])
            moments.append(timing.bootstrap_moments(returns, chosen))
        for selection in ([0], [1], [0, 1]):
            joined = np.concatenate([folds[i] for i in selection], axis=1)
            direct = 252 * (joined.mean(axis=1) - 1.5 * joined.var(axis=1, ddof=1))
            interval = timing.paired_intervals([moments[i] for i in selection])
            for col, name in enumerate(("constant", "sma200"), start=1):
                np.testing.assert_allclose(interval[name], np.quantile(100 * (direct[:, 0] - direct[:, col]),
                                                                      [0.025, 0.975]), atol=1e-12)


@unittest.skipUnless(os.environ.get("MARKET_TIMING_ARCHIVE"), "set MARKET_TIMING_ARCHIVE to the frozen snapshot")
class FrozenMarketTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Path(os.environ["MARKET_TIMING_ARCHIVE"])
        cls.result = timing.run(cls.archive)

    def test_real_history_matches_production_and_cannot_see_perturbed_future(self):
        histories = {symbol: timing.read_chart((self.archive / f"px_{symbol}.json.gz").read_bytes(), symbol)
                     for symbol in ("SPY", "QQQ")}
        dates = pd.to_datetime(["2017-12-29", "2018-01-02", "2020-03-16", "2020-07-06",
                                "2021-12-29", "2021-12-31", "2022-01-03", "2022-03-29",
                                "2024-02-29", "2026-12-02", "2026-12-04"])
        replay = timing.historical_signals(histories, dates)
        for date in dates:
            with self.subTest(date=date):
                windows = {symbol: frame.loc[(frame.index > date - pd.DateOffset(years=1)) & (frame.index <= date)]
                           for symbol, frame in histories.items()}
                with patch.object(market_status, "_fetch_with_retry", side_effect=lambda symbol, period: windows[symbol]):
                    spy = market_status._fetch_index_data("SPY", "SPY", date.date(), verbose=False)
                    qqq = market_status._fetch_index_data("QQQ", "QQQ", date.date(), verbose=False)
                self.assertEqual(replay.loc[date, "position_pct"], market_status._evaluate_status(spy, qqq)[3])
                self.assertEqual(replay.loc[date, "above200"], spy["above_ma200"])
                perturbed = {symbol: frame.copy() for symbol, frame in histories.items()}
                for frame in perturbed.values():
                    frame.loc[frame.index > date] *= 100
                changed = timing.historical_signals(perturbed, pd.DatetimeIndex([date]))
                pd.testing.assert_series_equal(replay.loc[date], changed.loc[date])

    def test_frozen_fold_bounds_coverage_metrics_and_seeded_intervals(self):
        self.assertEqual(self.result["training"]["observation_days"]["count"], 1259)
        self.assertAlmostEqual(self.result["training"]["mean_spy_target_pct"], 78.1096108022)
        self.assertAlmostEqual(self.result["training"]["spy_above_200_session_mean_pct"], 91.5011914218)
        scenarios = self.result["cost_scenarios"]
        primary = scenarios["5_bp"]
        for name, count, entry, exit_, end in (
            ("2018–2021", 1006, "2018-01-03", "2018-01-04", "2021-12-31"),
            ("2022–2026-12-04", 1234, "2022-01-04", "2022-01-05", "2026-12-04"),
        ):
            fold = primary["folds"][name]
            self.assertEqual(fold["signal_coverage_pct"], 100)
            self.assertEqual(fold["executable_signal_coverage_pct"], 100)
            self.assertEqual(fold["executable_signal_days"]["count"], count)
            self.assertEqual(fold["execution_entry_opens"]["first"], entry)
            self.assertEqual(fold["execution_exit_opens"], {"first": exit_, "last": end, "count": count})
            self.assertEqual(fold["boundary_excluded_signal_dates"][-1], end)
            self.assertGreater(fold["strategies"]["bil"]["net_ce_annual_pct"], 0)
            self.assertGreater(fold["strategies"]["rule"]["net_ce_annual_pct"],
                               scenarios["10_bp"]["folds"][name]["strategies"]["rule"]["net_ce_annual_pct"])
        expected = {
            ("5_bp", "2018–2021"): [
                (-1.8579741677, -7.4994104017, 5.0840581537), (-1.0125911495, -4.2186772116, 3.0051368023)
            ],
            ("5_bp", "2022–2026-12-04"): [
                (-0.6551917856, -4.8217059520, 3.6391196589), (-0.3855237863, -2.3884639925, 1.6726095658)
            ],
            ("5_bp", "pooled"): [
                (-1.1958114028, -4.7206611939, 2.5674151136), (-0.6672989542, -2.5639400449, 1.4699341969)
            ],
            ("10_bp", "2018–2021"): [
                (-2.3207590289, -7.9809296022, 4.5582887591), (-1.3257189776, -4.5965452488, 2.6894348905)
            ],
            ("10_bp", "2022–2026-12-04"): [
                (-1.2167609320, -5.4049544594, 3.0884059848), (-0.7499635627, -2.8146707069, 1.3521204985)
            ],
            ("10_bp", "pooled"): [
                (-1.7130249935, -5.2331393854, 2.0418185194), (-1.0086979323, -2.9658340724, 1.1879679573)
            ],
        }
        for (rate, group), benchmarks in expected.items():
            scenario = scenarios[rate]
            result = scenario["pooled"] if group == "pooled" else scenario["folds"][group]
            for name, expected_values in zip(("constant", "sma200"), benchmarks):
                comparison = result["rule_minus_comparator"][name]
                observed = [comparison["net_ce_annual_pp"], *comparison["paired_95_interval_pp"]]
                np.testing.assert_allclose(observed, expected_values, rtol=0, atol=1e-8)
        self.assertEqual(primary["pooled"]["execution_intervals"], 2240)
        self.assertAlmostEqual(primary["pooled"]["strategies"]["rule"]["mean_spy_exposure_pct"], 71.9196428571)
        self.assertFalse(self.result["historical_gate"]["passed"])


if __name__ == "__main__":
    unittest.main()
