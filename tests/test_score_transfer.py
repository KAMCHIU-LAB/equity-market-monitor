import unittest

import pandas as pd

from evaluation.score_transfer import HORIZON, REGISTRATION, label_windows, summary
from evaluation import replay_score as replay


class ScoreTransferTests(unittest.TestCase):
    def test_registration_physical_file(self):
        self.assertEqual(replay.sha(replay.ROOT / "evaluation/score_transfer_protocol.md"), REGISTRATION)

    def test_entry_ex_date_exit_ex_date_and_units(self):
        dates = pd.bdate_range("2019-01-01", periods=60)
        frame = pd.DataFrame({"score": 65, "r20": 0.1}, index=dates)
        report = label_windows(frame, [dates[26].date().isoformat()])
        self.assertEqual(report["disposition"].iloc[5], "called")  # exits before day 26
        self.assertEqual(report["disposition"].iloc[6], "spin_off")  # owns the parent before ex-date close
        self.assertEqual(report["disposition"].iloc[24], "spin_off")
        self.assertEqual(report["disposition"].iloc[25], "called")  # enters at ex-date open
        self.assertEqual(report["disposition"].value_counts()["spin_off"], HORIZON - 1)
        self.assertEqual(report["disposition"].value_counts()["right_censored"], HORIZON)
        self.assertTrue(report.loc[report["disposition"].eq("spin_off"), "r20"].isna().all())

    def test_same_rows_confusion_matrix_and_dispositions(self):
        dates = pd.bdate_range("2019-01-01", periods=28)
        scores = [60, 80, 39, 0, 40, 59, None, 80] + [50] * 20
        returns = [.02, -.02, .01, -.01, .03, -.01, .04, 0] + [None] * 20
        rows = label_windows(pd.DataFrame({"score": scores, "r20": returns}, index=dates), [])
        totals = summary(rows)
        self.assertEqual(totals["called"], 4)
        self.assertEqual(totals["eligible"], 6)
        self.assertEqual(totals["confusion_matrix"], {
            "called_up": {"actual_up": 1, "actual_down": 1},
            "called_down": {"actual_up": 1, "actual_down": 1}})
        self.assertEqual(totals["hit"], totals["always_up_same_rows"])
        self.assertEqual(totals["dispositions"]["quality_rejected"], 1)
        self.assertEqual(totals["dispositions"]["flat_outcome"], 1)
        self.assertEqual(totals["dispositions"]["neutral"], 2)
        self.assertEqual(totals["score_bands"]["bullish"]["n"], 3)
        self.assertAlmostEqual(totals["score_bands"]["bullish"]["up_share"], 1 / 3)
