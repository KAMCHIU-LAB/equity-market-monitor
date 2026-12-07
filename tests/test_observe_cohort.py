import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from evaluation import observe_cohort as cohort

SYMBOLS = ["AAPL", "CVX", "JNJ", "MSFT", "PG", "XOM"]
AT = datetime(2026, 11, 27, 14, 29, 59, tzinfo=timezone.utc)
BAR = "2026-11-25"


def report(symbol, when, sample):
    return {symbol: {
        "observed_at": when.isoformat(), "bar_date": BAR, "score_status": "descriptive",
        "data_mode": "provider", "data_quality": {"status": "ok"}, "score": 50,
        "sample": sample, "signal_votes": [], "trend": {"direction": "横盘震荡"},
        "score_evidence": {"version": "direction-v2", "interpretation": "descriptive",
                           "forecast_status": "unvalidated", "strong_conflict": False, "trend_capped": False,
                           "bullish_weight": 0, "bearish_weight": 0, "raw_score": 50,
                           "directional_dimensions": [], "field_coverage": {
                               dim: "observed" if dim == "技术面" else "no_data" for dim in cohort.journal.DIMENSIONS}},
    }}


class ObserveCohortTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.tempdir = stack.enter_context(tempfile.TemporaryDirectory())
        self.directory = Path(self.tempdir) / "observation directory"
        self.when = AT
        self.sample = "first"
        self.mixed = False
        stack.enter_context(patch.object(cohort, "utc_now", side_effect=lambda: self.when))
        clock = stack.enter_context(patch.object(cohort.journal, "datetime", wraps=datetime))
        clock.now.side_effect = lambda tz: self.when.astimezone(tz)
        self.spawn = stack.enter_context(patch.object(cohort, "run_report", side_effect=self.fake_main))

    def fake_main(self, cmd, *, cwd, stdout, stderr, timeout, check):
        symbol = cmd[-2]
        self.assertEqual(cmd, [sys.executable, str(cohort.ROOT / "main.py"), "-s", symbol, "--json"])
        self.assertEqual(cwd, cohort.ROOT)
        self.assertEqual(timeout, 3)
        payload = report(symbol, self.when, self.sample)
        if self.mixed:
            if symbol == "CVX":
                stdout.write(b'{"CVX":')
                stderr.write(b"waiting on provider")
                raise subprocess.TimeoutExpired(cmd, timeout)
            if symbol == "JNJ":
                payload = {symbol: {"score_status": "invalid_data", "error": "incomplete provider bar"}}
            if symbol == "MSFT":
                stderr.write(b"provider process failed\n")
                return subprocess.CompletedProcess(cmd, 9)
            if symbol == "PG":
                stdout.write(b"not JSON\n")
                return subprocess.CompletedProcess(cmd, 0)
            if symbol == "XOM":
                payload[symbol]["data_mode"] = "synthetic"
        stdout.write(self.raw(payload))
        return subprocess.CompletedProcess(cmd, 0)

    @staticmethod
    def raw(payload):
        return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode()

    def collect(self):
        out = io.StringIO()
        self.spawn.reset_mock()
        with redirect_stdout(out):
            code = cohort.main(["--directory", str(self.directory), "--timeout", "3"])
        self.assertCountEqual([call.args[0][-2] for call in self.spawn.call_args_list], SYMBOLS)
        result = json.loads(out.getvalue())
        self.assertEqual(result["denominator"], 6)
        self.assertEqual(result["cohort"], SYMBOLS)
        self.assertEqual(list(result["symbols"]), SYMBOLS)
        self.assertEqual(result, json.loads((Path(result["run_directory"]) / "summary.json").read_bytes()))
        return code, result

    def journal_rows(self):
        with closing(sqlite3.connect(self.directory / "direction-v2.sqlite3")) as db:
            return db.execute("SELECT * FROM observations ORDER BY symbol").fetchall()

    def test_identical_and_changed_reruns_preserve_all_first_reports(self):
        code, first = self.collect()
        self.assertEqual((code, first["state"], first["counts"]), (0, "complete", {"recorded": 6}))
        first_rows = self.journal_rows()
        self.assertEqual(len(first_rows), 6)
        fingerprint = first["code_fingerprint"]
        hashes = fingerprint["files_sha256"]
        for name in ("main.py", "signals.py", "index_market_sessions.py", "evaluation/forward_observations.py",
                     "evaluation/observe_cohort.py"):
            self.assertEqual(hashes[name], hashlib.sha256((cohort.ROOT / name).read_bytes()).hexdigest())
        self.assertEqual(hashlib.sha256(cohort.journal.canonical(hashes).encode()).hexdigest(), fingerprint["source_sha256"])
        runs = [Path(first["run_directory"])]
        for sample in ("first", "changed"):
            self.sample = sample
            code, later = self.collect()
            self.assertEqual((code, later["counts"]), (0, {"already_recorded": 6}))
            self.assertEqual(later["entry_dates"], {"2026-11-27": 6})
            self.assertIn("identical" if sample == "first" else "differs", later["symbols"]["AAPL"]["reason"])
            runs.append(Path(later["run_directory"]))
            self.assertEqual(self.journal_rows(), first_rows)
        self.assertEqual(len(set(runs)), 3)
        for symbol in SYMBOLS:
            self.assertEqual((runs[0] / f"{symbol}.json").read_bytes(), self.raw(report(symbol, AT, "first")))
            self.assertEqual((runs[2] / f"{symbol}.json").read_bytes(), self.raw(report(symbol, AT, "changed")))

    def test_partial_run_reports_all_six_and_preserves_timeout_bytes(self):
        self.mixed = True
        code, result = self.collect()
        expected = ["recorded", "timeout", "data_error", "process_error", "invalid_output", "capture_rejected"]
        self.assertEqual((code, result["state"], result["missing"]), (1, "partial", SYMBOLS[1:]))
        self.assertEqual([result["symbols"][s]["status"] for s in SYMBOLS], expected)
        self.assertEqual(len(self.journal_rows()), 1)
        run = Path(result["run_directory"])
        for symbol in SYMBOLS:
            row = result["symbols"][symbol]
            self.assertTrue((run / row["stdout"]).exists())
            self.assertTrue((run / row["stderr"]).exists())
            if symbol != "AAPL":
                self.assertTrue(row["reason"])
        self.assertEqual((run / "CVX.json").read_bytes(), b'{"CVX":')
        self.assertEqual((run / "CVX.stderr.txt").read_bytes(), b"waiting on provider")
        self.assertIn("provider process failed", result["symbols"]["MSFT"]["reason"])
        self.assertEqual(result["symbols"]["JNJ"]["score_status"], "invalid_data")
        self.mixed = False
        code, recovered = self.collect()
        self.assertEqual((code, recovered["counts"]), (0, {"already_recorded": 1, "recorded": 5}))

    def test_source_snapshot_without_git(self):
        with patch.object(cohort.subprocess, "check_output", side_effect=FileNotFoundError):
            fingerprint = cohort.code_fingerprint()
        self.assertIsNone(fingerprint["git_head"])
        self.assertEqual(len(fingerprint["source_sha256"]), 64)

    def test_previous_entry_using_same_bar_cannot_cover_next_session(self):
        self.collect()
        first_rows = self.journal_rows()
        self.when = AT.replace(hour=15)
        self.sample = "after auction"
        code, result = self.collect()
        self.assertEqual((code, result["counts"], result["missing"]), (1, {"bar_already_used": 6}, SYMBOLS))
        self.assertEqual(self.journal_rows(), first_rows)


if __name__ == "__main__":
    unittest.main()
