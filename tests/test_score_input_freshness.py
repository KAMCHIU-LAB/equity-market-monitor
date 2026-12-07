import unittest
from datetime import date, datetime, timezone

import pandas as pd

from data_validator import validate_all


def history(*days, prices=None):
    close = prices if prices is not None else [100.0] * len(days)
    return pd.DataFrame({"open": close, "high": close, "low": close, "close": close,
                         "volume": [10000] * len(days)}, index=pd.to_datetime(list(days)))


def check(symbol, frame, at, info=None, live_price=None):
    now = datetime.fromisoformat(at)
    return validate_all(symbol, frame, info or {}, live_price, as_of=now)


class ScoreInputFreshnessTests(unittest.TestCase):
    def test_latest_published_session_and_prior_close(self):
        from data_validator import latest_published_session
        cases = [
            ("AAPL", "2026-12-07T14:10:00+00:00", "2026-12-04"),  # Monday, preopen
            ("AAPL", "2026-11-27T18:20:00+00:00", "2026-11-25"),  # early close + publication buffer
            ("AAPL", "2026-11-27T18:30:00+00:00", "2026-11-27"),
            ("600519.SS", "2026-10-07T12:00:00+00:00", "2026-09-30"),
            ("000001.SZ", "2026-10-08T08:00:00+00:00", "2026-10-08"),
            ("0700.HK", "2026-12-24T04:39:00+00:00", "2026-12-23"),
            ("0700.HK", "2026-12-24T04:40:00+00:00", "2026-12-24"),
        ]
        for symbol, at, expected in cases:
            with self.subTest(symbol=symbol, at=at):
                self.assertEqual(latest_published_session(symbol, datetime.fromisoformat(at)),
                                 date.fromisoformat(expected))
                report = check(symbol, history(expected), at)
                self.assertTrue(report.can_analyze, report.errors)
                self.assertEqual(report.metrics["expected_session"], expected)
                self.assertFalse(report.errors)

    def test_same_day_partial_or_premature_bar_does_not_score(self):
        for at in ["2026-12-07T14:10:00+00:00", "2026-12-07T20:00:00+00:00",
                   "2026-12-07T21:29:00+00:00"]:
            with self.subTest(at=at):
                report = check("AAPL", history("2026-12-04", "2026-12-07"), at)
                self.assertFalse(report.can_analyze)
                self.assertIn("未到日线确认时间", " ".join(report.errors))

    def test_missing_expected_or_future_session(self):
        at = "2026-12-08T01:00:00+00:00"  # still Monday in New York
        for days, match in [(("2026-12-04",), "缺少"), (("2026-12-08",), "未来")]:
            with self.subTest(days=days):
                report = check("AAPL", history(*days), at)
                self.assertFalse(report.can_analyze)
                self.assertIn(match, " ".join(report.errors))
        utc_bars = history("2026-12-08T00:00:00Z")  # 19:00 EST on Dec 7
        self.assertTrue(check("AAPL", utc_bars, at).can_analyze)

    def test_closed_placeholder_cannot_disguise_missing_last_session(self):
        frame = history("2026-12-03", "2026-12-06")
        frame.iloc[-1, frame.columns.get_loc("volume")] = 0
        report = check("AAPL", frame, "2026-12-06T23:00:00+00:00")
        self.assertFalse(report.can_analyze)
        self.assertIn("2026-12-04", " ".join(report.errors))

    def test_date_index_must_be_parseable_unique_and_ordered(self):
        for dates in [["2026-12-03", "oops"], ["2026-12-03", None],
                      ["2026-12-03", "2026-12-03"], ["2026-12-03 16:00", "2026-12-03 17:00"],
                      ["2026-12-03", "2026-12-02"], [0, 1]]:
            with self.subTest(index=dates):
                frame = history("2026-12-02", "2026-12-03")
                frame.index = dates
                report = check("AAPL", frame, "2026-12-03T23:00:00+00:00")
                self.assertFalse(report.can_analyze)
                self.assertIn("日线日期", " ".join(report.errors))

    def test_unknown_calendar_signals_uncertainty_and_old_input_blocks(self):
        for last, can_analyze in [("2026-12-03", True), ("2025-12-03", False)]:
            with self.subTest(last=last):
                report = check("TEST.L", history(last), "2026-12-03T23:00:00+00:00")
                self.assertEqual(report.can_analyze, can_analyze)
                self.assertIn("日历", " ".join(report.warnings + report.errors))

    def test_large_jump_is_blocked_pending_corporate_action_verification(self):
        report = check("AAPL", history("2026-12-02", "2026-12-03", prices=[80., 100.]),
                       "2026-12-03T23:00:00+00:00")
        self.assertFalse(report.can_analyze)
        self.assertIn("2026-12-03", " ".join(report.errors))

    def test_previous_close_compares_matching_session_only(self):
        frame = history("2026-12-02", "2026-12-03", prices=[95., 100.])
        for info in [{"previousClose": 95.}, {"previousClose": 95., "previousCloseDate": "2026-12-02"}]:
            with self.subTest(info=info):
                report = check("AAPL", frame, "2026-12-03T23:00:00+00:00", info, live_price=100.)
                self.assertTrue(report.can_analyze)
                self.assertFalse(report.errors)
                self.assertIsNone(report.metrics["is_backfilled"])
                self.assertNotIn("已用实时价回填", " ".join(c["detail"] for c in report.checks))
        mismatch = check("AAPL", frame, "2026-12-03T23:00:00+00:00",
                         {"previousClose": 80., "previousCloseDate": "2026-12-02"})
        self.assertFalse(mismatch.can_analyze)
        self.assertIn("2026-12-02", " ".join(mismatch.errors))
