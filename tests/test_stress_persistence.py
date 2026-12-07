import gzip
import json
import os
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from statistics import covariance, mean, stdev, variance
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from evaluation import stress_persistence as persistence


class StressPersistenceTest(unittest.TestCase):
    def setUp(self):
        dates = pd.bdate_range("2013-01-02", periods=483)
        self.returns = pd.DataFrame(np.random.default_rng(61).normal(0, 0.02, (483, 11)),
                                    index=dates, columns=("SPY", *persistence.SYMBOLS))

    def test_windows_event_ties_and_future_returns_do_not_change_training_scores(self):
        self.returns.loc[self.returns.index[114:120], "SPY"] = -0.2
        self.returns.loc[self.returns.index[120], "SPY"] = -0.3
        result = persistence.summarize(self.returns)
        first, second = result["blocks"]
        self.assertEqual(first["training"]["end"], str(self.returns.index[119].date()))
        self.assertEqual(first["test"]["start"], str(self.returns.index[120].date()))
        self.assertEqual(first["test"]["end"], str(self.returns.index[239].date()))
        self.assertEqual(second["training"]["start"], str(self.returns.index[240].date()))
        self.assertEqual(second["test"]["end"], str(self.returns.index[479].date()))
        self.assertEqual(result["discarded_tail"]["return_count"], 3)
        self.assertEqual([row["date"] for row in first["training"]["events"]],
                         self.returns.index[114:119].strftime("%Y-%m-%d").tolist())
        self.assertEqual(first["test"]["events"][0]["date"], str(self.returns.index[120].date()))

        self.returns.iloc[120:240] *= -1
        self.returns.iloc[240:] *= 2
        changed_first = persistence.summarize(self.returns)["blocks"][0]
        self.assertNotEqual(first["test"]["events"], changed_first["test"]["events"])
        for name, scores in first["scores"].items():
            for metric in ("five_day", "beta", "volatility"):
                self.assertEqual(scores[metric], changed_first["scores"][name][metric])

    def test_missing_return_rules_preserve_all_stocks_and_the_block_denominator(self):
        initial = persistence.summarize(self.returns)["blocks"][0]
        future_event_dates = [row["date"] for row in initial["test"]["events"]]
        future_other = next(d for d in self.returns.index[120:240].strftime("%Y-%m-%d")
                            if d not in future_event_dates)
        self.returns.loc[future_other, "T"] = np.nan
        self.assertEqual(persistence.summarize(self.returns)["evaluable_pairs"], 2)

        self.returns.loc[future_event_dates[0], "XOM"] = np.nan
        self.returns.loc[self.returns.index[240], "AAPL"] = np.nan
        result = persistence.summarize(self.returns)
        self.assertEqual(result["complete_pairs"], 2)
        self.assertEqual(result["evaluable_pairs"], 0)
        self.assertEqual(result["missing_blocks"], [1, 2])
        self.assertEqual(result["missing_block_share"], 1)
        self.assertEqual(result["blocks"][0]["missing_returns"]["test_events"], {"XOM": future_event_dates[:1]})
        self.assertEqual(result["blocks"][1]["missing_returns"]["training"],
                         {"AAPL": [str(self.returns.index[240].date())]})
        self.assertFalse(result["persistence_gate_passed"])

    def test_insufficient_events_and_undefined_ranks_exclude_blocks(self):
        spy_column = self.returns.columns.get_loc("SPY")
        self.returns.iloc[4:120, spy_column] = 0.01
        self.returns.iloc[:4, spy_column] = -0.01
        for symbol in persistence.SYMBOLS[1:]:
            self.returns[symbol] = self.returns[persistence.SYMBOLS[0]]
        result = persistence.summarize(self.returns)
        first, second = result["blocks"]
        self.assertEqual(first["exclusion_reasons"], ["insufficient_training_negative_market_days"])
        self.assertEqual(second["exclusion_reasons"], ["undefined_ranks"])
        self.assertEqual(second["undefined_rank_metrics"], ["five_day", "beta", "volatility", "realized_loss"])
        self.assertNotIn("spearman", first)
        self.assertNotIn("scores", second)

    def test_reindexing_invalidates_both_returns_adjacent_to_a_missing_close(self):
        spy = pd.DataFrame({"close": 100.0}, index=pd.to_datetime(
            ["2012-12-31", "2013-01-02", "2013-01-03", "2013-01-04", "2013-01-07", "2026-12-04"]))
        missing_day = pd.Timestamp("2013-01-03")

        def chart(_path, symbol):
            return spy.drop(index=missing_day) if symbol == "AAPL" else spy

        with patch.object(persistence, "chart_frame", side_effect=chart), \
             patch.object(persistence, "published_sessions", return_value=[date(2026, 12, 4)]):
            paths = dict.fromkeys(("SPY", *persistence.SYMBOLS))
            returns, prior = persistence.load_returns(paths)
        self.assertEqual(prior, "2012-12-31")
        self.assertEqual(returns.index[returns.AAPL.isna()].strftime("%Y-%m-%d").tolist(),
                         ["2013-01-03", "2013-01-04"])
        self.assertEqual(returns.index[returns.SPY.isna()].tolist(), [])

    def test_calendar_breaks_and_duplicate_archive_dates_are_rejected(self):
        paths = dict.fromkeys(("SPY", *persistence.SYMBOLS))
        spy = pd.DataFrame({"close": 100.0}, index=pd.to_datetime(
            ["2012-12-31", "2013-01-02", "2026-12-04"]))
        with patch.object(persistence, "chart_frame", return_value=spy), \
             patch.object(persistence, "published_sessions", return_value=[date(2026, 12, 3), date(2026, 12, 4)]):
            with self.assertRaisesRegex(ValueError, "checked US calendar"):
                persistence.load_returns(paths)

        chart = {"meta": {"symbol": "SPY", "currency": "USD", "exchangeTimezoneName": "America/New_York"},
                 "timestamp": [1483372800, 1483372801]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "px_SPY.json.gz"
            with gzip.open(path, "wt") as stream:
                json.dump({"chart": {"result": [chart]}}, stream)
            with self.assertRaisesRegex(ValueError, "Duplicate or unordered archive dates"):
                persistence.load_returns({"SPY": path})

    def test_protocol_mismatch_fails_before_loading_prices(self):
        with patch.object(persistence, "sha", return_value="unexpected"), \
             patch.object(persistence, "load_returns") as load:
            with self.assertRaisesRegex(ValueError, "Frozen protocol SHA mismatch"):
                persistence.evaluate(Path("unused"))
            load.assert_not_called()


@unittest.skipUnless(os.environ.get("STRESS_PERSISTENCE_ARCHIVE"), "set STRESS_PERSISTENCE_ARCHIVE for the real-data audit")
class ArchivedStressPersistenceTest(unittest.TestCase):
    def test_real_result_matches_independent_price_window_rank_and_bootstrap_recalculation(self):
        archive = Path(os.environ["STRESS_PERSISTENCE_ARCHIVE"])
        report_path = Path(__file__).resolve().parents[1] / "evaluation/stress_persistence_result.json"
        report = json.loads(report_path.read_bytes())
        manifest = {"evaluation/investment_use_protocol.md": report["protocol_sha256"], **report["code_sha256"]}
        for name, digest in manifest.items():
            self.assertEqual(sha256((report_path.parents[1] / name).read_bytes()).hexdigest(), digest)

        stocks = "AAPL CVX GE IBM JNJ KO MSFT PG T XOM".split()
        eastern = ZoneInfo("America/New_York")
        closes = {}
        for symbol in ["SPY", *stocks]:
            path = archive / f"px_{symbol}.json.gz"
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), report["archive_sha256"][path.name])
            with gzip.open(path) as stream:
                chart = json.load(stream)["chart"]["result"][0]
            days = [datetime.fromtimestamp(t, timezone.utc).astimezone(eastern).date().isoformat()
                    for t in chart["timestamp"]]
            self.assertEqual(days, sorted(set(days)))
            closes[symbol] = dict(zip(days, chart["indicators"]["adjclose"][0]["adjclose"], strict=True))
        spy_dates = list(closes["SPY"])
        pairs = [(prior, day) for prior, day in zip(spy_dates, spy_dates[1:])
                 if "2013-01-01" <= day <= "2026-12-04"]
        self.assertEqual(report["return_count"], len(pairs))
        self.assertEqual(report["prior_close_date"], pairs[0][0])
        self.assertEqual(report["first_return"], pairs[0][1])
        self.assertEqual(report["last_return"], pairs[-1][1])

        def returns(symbol, window):
            return [closes[symbol][day] / closes[symbol][prior] - 1 for prior, day in window]

        def losses(window, market):
            selected = sorted((r, i) for i, r in enumerate(market) if r < 0)[:5]
            return [window[i][1] for _, i in selected], [
                mean(r - (closes[s][window[i][1]] / closes[s][window[i][0]] - 1) for r, i in selected)
                for s in stocks]

        metrics = ("five_day", "beta", "volatility")
        reference = {metric: [] for metric in metrics}
        total, trailing = divmod(len(pairs), 240)
        self.assertEqual(len(report["blocks"]), total)
        self.assertEqual(report["discarded_tail"]["return_count"], trailing)
        self.assertEqual(report["discarded_tail"]["start"], pairs[total * 240][1])
        self.assertEqual(report["complete_pairs"], total)
        self.assertEqual(report["evaluable_pairs"], total)
        self.assertEqual(report["coverage"], 1)
        self.assertEqual(report["missing_blocks"], [])
        for n, block in enumerate(report["blocks"]):
            train = pairs[240 * n:240 * n + 120]
            test = pairs[240 * n + 120:240 * (n + 1)]
            spy = returns("SPY", train)
            train_days, risk = losses(train, spy)
            test_days, actual = losses(test, returns("SPY", test))
            for name, window, events in (("training", train, train_days), ("test", test, test_days)):
                self.assertEqual(block[name]["start"], window[0][1])
                self.assertEqual(block[name]["end"], window[-1][1])
                self.assertEqual([row["date"] for row in block[name]["events"]], events)
            histories = [returns(symbol, train) for symbol in stocks]
            beta = [covariance(history, spy) / variance(spy) for history in histories]
            volatility = [stdev(history) for history in histories]
            for metric, estimated in zip(metrics, (risk, beta, volatility), strict=True):
                rho = spearmanr(estimated, actual).statistic
                reference[metric].append(rho)
                self.assertAlmostEqual(block["spearman"][metric], rho, places=13)
                for symbol, estimate in zip(stocks, estimated, strict=True):
                    self.assertAlmostEqual(block["scores"][symbol][metric], estimate, places=13)

        for metric, corrs in reference.items():
            self.assertAlmostEqual(report["mean_spearman"][metric], mean(corrs), places=13)
        resamples = np.random.default_rng(8311).choice(total, size=(10_000, total), replace=True)
        checks = {"evaluable_blocks": total >= 12, "coverage": True}
        for comparator in ("beta", "volatility"):
            deltas = [a - b for a, b in zip(reference["five_day"], reference[comparator], strict=True)]
            means = sorted(mean(deltas[i] for i in sample) for sample in resamples)
            interval = np.interp(np.array([.025, .975]) * (len(means) - 1), np.arange(len(means)), means).tolist()
            reported = report["five_day_minus_comparators"][comparator]
            self.assertAlmostEqual(reported["mean_difference"], mean(deltas), places=13)
            np.testing.assert_allclose(reported["paired_95_interval"], interval, rtol=0, atol=1e-13)
            if comparator == "beta":
                checks.update(primary_difference=mean(deltas) >= .05, primary_ci_lower=interval[0] > 0)
        self.assertEqual(report["gate_checks"], checks)
        self.assertEqual(report["persistence_gate_passed"], all(checks.values()))


if __name__ == "__main__":
    unittest.main()
