import csv
import gzip
import io
import json
from contextlib import redirect_stdout
from unittest.mock import patch
import unittest

import numpy as np
import pandas as pd

from evaluation import probability_validation as validation
from evaluation import verify_probability_result as audit


class ProbabilityValidationTests(unittest.TestCase):
    def test_scores_at_the_four_edges_use_the_fixed_three_bands(self):
        scores = pd.Series([39, 40, 59, 60])
        self.assertEqual(validation.score_bands(scores).tolist(), [
            "<40", "40–59", "40–59", ">=60",
        ])

    def test_target_compares_next_open_to_twentieth_close(self):
        dates = pd.bdate_range("2020-01-01", periods=22)
        prices = pd.DataFrame({"open": 200.0, "close": 90.0}, index=dates)
        prices.loc[dates[1], "open"] = 100
        prices.loc[dates[20], "close"] = 150
        rows = validation.price_outcomes(prices, ())
        self.assertEqual(rows.loc[dates[0], "up"], 1.0)

    def test_training_origins_without_an_in_period_exit_are_censored(self):
        cutoff = pd.Timestamp(validation.PERIODS["train"][1])
        dates = pd.bdate_range(start=cutoff - pd.offsets.BDay(20), periods=42)
        prices = pd.DataFrame({"open": 100.0, "close": 101.0}, index=dates)
        rows = validation.price_outcomes(prices.loc[:cutoff], ())
        self.assertEqual(rows["state"].tolist(), ["eligible"] + ["right_censored"] * 20)

    def test_flat_price_window_is_excluded_from_binary_outcomes(self):
        dates = pd.bdate_range("2020-01-01", periods=21)
        prices = pd.DataFrame({"open": 100.0, "close": 100.0}, index=dates)
        self.assertTrue(pd.isna(validation.price_outcomes(prices, ())["up"].iat[0]))

    def test_calibration_rejects_training_origin_with_holdout_exit(self):
        origin = pd.Timestamp(validation.PERIODS["train"][1])
        rows = pd.DataFrame({"symbol": ["GE"], "band": ["<40"], "up": [1.0],
                             "exit": [pd.Timestamp(validation.PERIODS["2021–23"][0])]},
                            index=[origin])
        with self.assertRaisesRegex(ValueError, "training period"):
            validation.fit_calibration(rows)

    def test_calibration_rejects_holdout_symbol_in_the_training_period(self):
        rows = pd.DataFrame({"symbol": ["AAPL"], "band": ["<40"], "up": [0.0],
                             "exit": [pd.Timestamp("2020-02-20")]},
                            index=[pd.Timestamp("2020-01-21")])
        with self.assertRaisesRegex(ValueError, "training equities"):
            validation.fit_calibration(rows)

    def test_prior_shrinks_each_band_toward_the_pooled_training_rate(self):
        rows = pd.DataFrame({"symbol": ["GE", "IBM", "KO", "T"],
                             "band": ["<40", "<40", ">=60", ">=60"],
                             "up": [0.0, 0.0, 1.0, 0.0],
                             "exit": [pd.Timestamp("2020-02-20")] * 4},
                            index=[pd.Timestamp("2020-01-21")] * 4)
        rate, bands = validation.fit_calibration(rows)
        self.assertEqual(rate, .25)
        self.assertEqual([bands[band]["probability"] for band in validation.BANDS],
                         [12.5 / 52, .25, 13.5 / 52])

    def test_spin_off_window_reaches_ex_date_close_or_enters_on_ex_date(self):
        dates = pd.bdate_range("2020-01-01", periods=43)
        prices = pd.DataFrame({"open": 100.0, "close": 101.0}, index=dates)
        results = validation.price_outcomes(prices, (dates[20],))
        self.assertEqual(results.loc[[dates[0], dates[19]], "state"].tolist(),
                         ["spin_off", "eligible"])

    def test_trailing_rate_waits_for_exit_and_only_uses_latest_252_nonzero_outcomes(self):
        origins = pd.bdate_range("2019-01-01", periods=274)
        # The oldest positive drops out when the last negative matures. Flat or
        # disqualified rows are represented by missing labels.
        up = [1.0] + [0.0] * 251 + [np.nan] + [0.0]
        exits = origins[20:]
        outcomes = pd.DataFrame({"exit": exits, "up": up}, index=origins[:254])
        signals = exits[[-4, -3, -2, -1]]
        rate = validation.trailing_up_rate(outcomes, signals)
        self.assertTrue(pd.isna(rate.iloc[0]))
        np.testing.assert_allclose(rate.iloc[1:], [1 / 252, 1 / 252, 0])

    def test_trailing_rate_can_use_prior_period_exits_on_first_holdout_signal(self):
        end = pd.Timestamp(validation.PERIODS["train"][1])
        exits = pd.bdate_range(end=end, periods=252)
        history = pd.DataFrame({"exit": exits, "up": 1.0})
        first_holdout = pd.DatetimeIndex([validation.PERIODS["2021–23"][0]])
        self.assertEqual(validation.trailing_up_rate(history, first_holdout).iat[0], 1.0)

    def test_brier_comparisons_use_the_same_rows_for_all_three_models(self):
        dates = pd.bdate_range("2021-01-04", periods=22)
        rows = pd.DataFrame({"band": ">=60", "up": [1.0] * 22, "state": "eligible",
                             "trailing": [np.nan] + [.5] * 21}, index=dates)
        fitted = {band: {"probability": .75} for band in validation.BANDS}
        report = validation.holdout_summary({"AAPL": rows}, dates, .25, fitted)
        self.assertEqual(report["counts"]["paired"], 21)
        self.assertEqual(report["brier"]["calibrated"], .0625)
        self.assertEqual(report["brier"]["constant_training"]["gain"], .5)
        self.assertEqual(report["brier"]["trailing_same_stock"]["gain"], .1875)
        self.assertEqual(report["brier"]["constant_training"]["paired_95_interval"], [.5, .5])

    def test_published_panel_reproduces_historical_metrics(self):
        output = io.StringIO()
        with redirect_stdout(output):
            audit.verify()
        self.assertIn("four paired comparisons", output.getvalue())

    def test_offline_verifier_rejects_a_date_assigned_to_a_different_session(self):
        with gzip.open(audit.HERE / "probability_evidence.csv.gz", "rt") as handle:
            row = next(csv.DictReader(handle))
        row["signal_date"] = "2021-01-05"  # The first session index represents January 4.
        data = io.StringIO()
        writer = csv.DictWriter(data, fieldnames=row)
        writer.writeheader()
        writer.writerow(row)
        data.seek(0)
        with patch.object(audit.gzip, "open", return_value=data):
            with self.assertRaisesRegex(ValueError, "evidence row"):
                audit.verify()

    def test_scorer_pins_match_the_archived_direction_replay(self):
        archive = json.loads((validation.ROOT / "evaluation/score_replay.json").read_text())
        expected = {**archive["runtime_code_sha256"],
                    "evaluation/replay_score.py": archive["evaluator_sha256"]}
        self.assertEqual(validation.SCORER_HASHES, expected)

    def test_quote_pins_match_the_archived_ten_equity_panel(self):
        archive = json.loads((validation.ROOT / "evaluation/volatility_result.json").read_text())
        self.assertEqual(validation.QUOTE_HASHES, archive["archive_sha256"])


if __name__ == "__main__":
    unittest.main()
