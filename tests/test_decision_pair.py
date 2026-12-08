"""Synthetic CLI and ledger checks. All files live under a temporary directory."""

from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import date, timedelta
from decimal import Decimal
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from evaluation import decision_pair as pair
from evaluation.forward_observations import digest
from tests.test_forward_observations import report, utc


class DecisionPairTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "personal.sqlite3"
        self.report = self.root / "report.json"
        self.archive = self.root / "AAPL"
        self.archive.mkdir()
        self.entry = "2026-11-27"  # Eastern early-close session after Thanksgiving.
        self.original = utc("2026-11-25T21:35:00")
        self.observed = self.original + timedelta(minutes=1)
        self.revised = self.observed + timedelta(minutes=1)
        self.opening = utc("2026-11-27T14:30:00")
        self.maturity = utc("2026-11-27T18:30:00")

    def cli(self, when, *args, error=None):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(pair, "utc_now", return_value=when), redirect_stdout(out), redirect_stderr(err):
            call = ["--db", str(self.db), *map(str, args)]
            if error:
                with self.assertRaises(SystemExit) as raised:
                    pair.main(call)
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(error, err.getvalue())
                self.assertFalse(out.getvalue())
                return None
            self.assertEqual(pair.main(call), 0)
        return json.loads(out.getvalue())

    def plan(self, when=None, *, entry=None, exit_day=None, error=None, attest=True):
        entry = entry or self.entry
        args = ["plan", "AAPL", entry, exit_day or entry,
                "--starting", "0.25",
                "--target", "0", "--fee-bps", "100"]
        if attest:
            args.append("--unviewed")
        return self.cli(when or self.original, *args, error=error)

    def decide(self, when=None, *, observed=None, target="0.75", symbol="AAPL", error=None):
        self.report.write_text(json.dumps({symbol: report(observed or self.observed)}))
        return self.cli(when or self.revised, "decide", 1, self.report, "--target", target, error=error)

    def write_archive(self, *, retrieve=None, stamp=None, close=110, duplicate=False, symbol="AAPL",
                      second_day=False):
        point = int((stamp or self.opening).timestamp())
        points = [point] * (2 if duplicate else 1)
        quotes = {key: [value] * len(points) for key, value in
                  dict(open=100, high=111, low=99, close=close, volume=500).items()}
        sessions = [self.entry]
        if second_day:
            points.append(int(utc("2026-11-30T14:30:00").timestamp()))
            sessions.append("2026-11-30")
            for key, value in dict(open=115, high=125, low=114, close=120, volume=600).items():
                quotes[key].append(value)
        chart = {"chart": {"result": [{
            "meta": {"symbol": symbol, "currency": "USD", "exchangeTimezoneName": "America/New_York",
                     "exchangeName": "NMS", "dataGranularity": "1d", "instrumentType": "EQUITY"},
            "timestamp": points, "indicators": {"quote": [quotes]},
        }], "error": None}}
        raw = json.dumps(chart).encode()
        (self.archive / "chart.json").write_bytes(raw)
        manifest = {"symbol": "AAPL", "source": "Yahoo Finance chart v8", "currency": "USD",
                    "session": "regular", "price_basis": "split_adjusted_ohlc",
                    "raw_sha256": digest(raw), "requested_sessions": sessions,
                    "retrieved_at": (retrieve or self.maturity).isoformat()}
        (self.archive / "manifest.json").write_text(json.dumps(manifest))

    def test_full_flow_and_symmetric_entry_and_exit_costs(self):
        plan = self.plan()
        self.assertEqual(pair.journal.instant(plan["entry_at"]), self.opening)
        self.assertEqual(pair.journal.instant(plan["exit_at"]), self.maturity - timedelta(minutes=30))
        decision = self.decide()
        self.assertEqual(decision["report_sha256"], digest(self.report.read_bytes()))
        self.write_archive()
        outcome = self.cli(self.maturity, "settle", 1, self.archive)
        expected = {"original_net_return": "-0.0025", "revised_net_return": "0.06175",
                    "net_difference": "0.06425"}
        for key, value in expected.items():
            self.assertEqual(Decimal(outcome[key]), Decimal(value))
        view = self.cli(self.maturity, "show", 1)
        self.assertEqual(view["settlement"], outcome)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT chart FROM settlements").fetchone()[0],
                             (self.archive / "chart.json").read_bytes())
            self.assertEqual(db.execute("SELECT report FROM decisions").fetchone()[0], self.report.read_bytes())

    def test_prospective_cutoffs_and_fixed_holidays(self):
        self.plan(self.opening, error="before the scheduled entry open")
        self.plan(entry="2026-11-26", error="ordered US trading sessions")
        self.plan(exit_day="2026-11-29", error="ordered US trading sessions")
        self.plan(entry="2029-01-02", error="超出")
        self.plan(attest=False, error="Attest")
        self.plan()
        self.decide(observed=self.original, error="after the original plan")
        self.decide(observed=self.revised + timedelta(seconds=1), error="after the original plan")
        self.decide(when=self.opening, error="before the scheduled entry open")
        self.decide(when=self.revised + timedelta(minutes=10), error="expired observed_at")
        self.decide(symbol="MSFT", error="single report for AAPL")
        self.assertIsNone(self.cli(self.revised, "show", 1)["decision"])
        self.decide()

    def test_entry_uses_daylight_saving(self):
        row = self.plan(utc("2027-03-12T21:00:00"), entry="2027-03-15", exit_day="2027-03-16")
        self.assertEqual(pair.journal.instant(row["entry_at"]), utc("2027-03-15T13:30:00"))
        self.assertEqual(pair.journal.instant(row["exit_at"]), utc("2027-03-16T20:00:00"))

    def test_distinct_entry_and_exit_sessions_use_the_frozen_auctions(self):
        maturity = utc("2026-11-30T21:30:00")
        self.plan(exit_day="2026-11-30")
        self.decide()
        self.write_archive()
        self.cli(self.maturity, "settle", 1, self.archive, error="cover both sessions")
        self.write_archive(retrieve=maturity, second_day=True)
        outcome = self.cli(maturity, "settle", 1, self.archive)
        self.assertEqual((outcome["entry_open"], outcome["exit_close"]), ("100", "120"))
        self.assertEqual(Decimal(outcome["net_difference"]), Decimal("0.1385"))

    def test_archive_validation_and_retry(self):
        self.plan()
        self.cli(self.maturity, "settle", 1, self.archive, error="post-report decision")
        self.decide(target="0")
        self.write_archive()
        self.cli(self.maturity - timedelta(seconds=1), "settle", 1, self.archive, error="matured")
        self.write_archive(retrieve=self.maturity - timedelta(seconds=1))
        self.cli(self.maturity, "settle", 1, self.archive, error="matured")
        for kwargs, error in (
            ({"duplicate": True}, "Ambiguous daily timestamp"),
            ({"stamp": self.opening + timedelta(seconds=1)}, "Ambiguous daily timestamp"),
            ({"stamp": self.opening + timedelta(days=1)}, "Missing confirmed daily prices"),
            ({"close": 112}, "Invalid daily high/low"),
            ({"symbol": "MSFT"}, "Unexpected instrument"),
        ):
            with self.subTest(kwargs=kwargs):
                self.write_archive(**kwargs)
                self.cli(self.maturity, "settle", 1, self.archive, error=error)
        (self.archive / "chart.json").write_bytes(b"{}")
        self.cli(self.maturity, "settle", 1, self.archive, error="raw chart hash")
        self.assertIsNone(self.cli(self.maturity, "show", 1)["settlement"])
        self.write_archive()
        outcome = self.cli(self.maturity, "settle", 1, self.archive)
        self.assertEqual(Decimal(outcome["net_difference"]), 0)
        self.cli(self.maturity, "settle", 1, self.archive, error="duplicate")

    def test_fetched_settlement_retains_evidence_and_retries(self):
        exit_day = "2026-11-30"
        maturity = utc("2026-11-30T21:30:00")
        self.plan(exit_day=exit_day)
        with patch.object(pair.refresh_forward, "fetch_chart") as fetch:
            self.cli(maturity, "settle", 1, error="post-report decision")
            self.decide()
            self.cli(maturity - timedelta(seconds=1), "settle", 1, error="matured")
            fetch.assert_not_called()

            self.write_archive()
            chart_file = self.archive / "chart.json"
            missing_session = chart_file.read_bytes()
            self.write_archive(second_day=True)
            raw = chart_file.read_bytes()
            fetch.side_effect = [OSError("provider unavailable"), missing_session, raw]
            self.cli(maturity, "settle", 1, error="provider unavailable")
            self.cli(maturity, "settle", 1, error="Missing confirmed daily prices")
            self.assertIsNone(self.cli(maturity, "show", 1)["settlement"])
            outcome = self.cli(maturity, "settle", 1)
            self.cli(maturity, "settle", 1, error="duplicate")

        sessions = [date.fromisoformat(day) for day in (self.entry, exit_day)]
        expected_url = pair.refresh_forward.query_url("AAPL", sessions)
        self.assertEqual(len(fetch.call_args_list), 3)
        for call in fetch.call_args_list:
            self.assertEqual(call.args, (expected_url,))
            self.assertEqual(call.kwargs, {})
        self.assertEqual((outcome["entry_open"], outcome["exit_close"]), ("100", "120"))
        with closing(sqlite3.connect(self.db)) as db:
            chart, manifest = db.execute("SELECT chart,manifest FROM settlements").fetchone()
        self.assertEqual(chart, raw)
        _, expected_manifest = pair.refresh_forward.snapshot_metadata(
            raw, "AAPL", sessions, maturity, "sqlite:settlements/1")
        self.assertEqual(json.loads(manifest), expected_manifest)

    def test_summary_counts_all_plans_without_writing(self):
        empty = dict(plans=0, unchanged_decisions=0, missed=0, open=0,
                     matured_unsettled=0, settled=0)
        self.assertEqual(self.cli(self.original, "summary"), empty)
        self.assertFalse(self.db.exists())

        self.plan()
        self.plan(entry="2026-11-30")
        self.plan(entry="2026-12-01")
        self.decide(target="0.0000")
        self.assertEqual(self.cli(self.maturity - timedelta(seconds=1), "summary"),
                         dict(empty, plans=3, unchanged_decisions=1, open=3))
        self.assertEqual(self.cli(self.maturity, "summary"),
                         dict(empty, plans=3, unchanged_decisions=1, open=2, matured_unsettled=1))
        self.write_archive()
        self.cli(self.maturity, "settle", 1, self.archive)
        before = self.db.read_bytes()
        self.assertEqual(self.cli(utc("2026-11-30T14:30:00"), "summary"),
                         dict(empty, plans=3, unchanged_decisions=1, missed=1, open=1, settled=1))
        self.assertEqual(self.db.read_bytes(), before)

    def test_ledger_duplicate_append_only_and_writer_contention(self):
        self.plan()
        self.plan(exit_day="2026-11-30", error="duplicate")
        with closing(sqlite3.connect(self.db)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            self.decide(error="locked")
            writer.rollback()
            for statement in ("UPDATE plans SET target='1'", "DELETE FROM plans"):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    writer.execute(statement)
        self.decide()
        self.decide(target="1", error="duplicate")


if __name__ == "__main__":
    unittest.main()
