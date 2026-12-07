import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from evaluation import forward_observations as journal
from evaluation import refresh_forward as refresh
from index_market_sessions import session_hours


def observed_time(day):
    return session_hours(day)[1].astimezone(timezone.utc) + timedelta(minutes=30)


def chart(symbol, dates, missing=(), metadata=None, closes=None):
    fields = {"open": 100.0, "high": 110.0, "low": 98.0, "close": 104.0, "volume": 50}
    quotes = {field: [val if d not in missing else None for d in dates] for field, val in fields.items()}
    for day, close in (closes or {}).items():
        quotes["close"][dates.index(day)] = close
    meta = {"symbol": symbol, "currency": "USD", "exchangeTimezoneName": "America/New_York",
            "exchangeName": "NMS", "instrumentType": "EQUITY", "dataGranularity": "1d"}
    meta.update(metadata or {})
    result = {"meta": meta, "timestamp": [int(session_hours(day)[0].timestamp()) for day in dates],
              "indicators": {"quote": [quotes], "adjclose": [{"adjclose": [60] * len(dates)}]},
              "events": {"dividends": {"one": {"amount": 1.25, "date": int(session_hours(dates[0])[0].timestamp())}}}}
    return json.dumps({"chart": {"result": [result], "error": None}}).encode()


class RefreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.db = sqlite3.connect(self.root / journal.COHORT_DB)
        self.addCleanup(self.db.close)
        self.db.executescript(journal.SCHEMA)
        self.start = date(2026, 11, 27)
        self.days = journal.future_sessions(self.start)
        self.observe("AAPL")

    def observe(self, symbol, entry=None):
        entry = entry or self.start
        bar = journal.latest_bar(session_hours(entry)[0])
        captured = observed_time(bar).isoformat()
        self.db.execute("INSERT INTO observations(version,symbol,bar_date,observed_at,captured_at,entry_date,"
                        "score,evidence,quality_status,report_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (journal.VERSION, symbol, str(bar), captured, captured, str(entry), 65, "{}", "ok", "fixture"))
        self.db.commit()

    def test_before_holiday_early_close_publication_stays_offline(self):
        fetch = Mock(side_effect=AssertionError("should not access provider"))
        got = refresh.refresh(self.root, now=observed_time(self.start) - timedelta(seconds=1), fetch=fetch)
        self.assertEqual(got["state"], "no_due_prices")
        self.assertEqual(got["ledger"]["horizons"][1]["pending"], 1)
        fetch.assert_not_called()
        self.assertFalse((self.root / "settlements").exists())

    def test_verified_settlement_preserves_actions_ignores_adjusted_and_reruns_offline(self):
        raw = chart("AAPL", [self.start])
        fetch = Mock(return_value=raw)
        got = refresh.refresh(self.root, now=observed_time(self.start), fetch=fetch)
        self.assertEqual((got["state"], got["new_outcomes"]), ("complete", 1))
        self.assertEqual(got["ledger"]["horizons"][1], {"pending": 0, "awaiting_prices": 0, "settled": 1})
        got_again = refresh.refresh(self.root, now=observed_time(self.start), fetch=fetch)
        self.assertEqual(got_again["state"], "no_due_prices")
        self.assertEqual(got_again["ledger"], got["ledger"])
        self.assertNotIn("hit", (Path(got["run_directory"]) / "summary.json").read_text())
        self.assertEqual(fetch.call_count, 1)
        opening, close, metadata = self.db.execute("SELECT entry_open,exit_close,manifest FROM outcomes").fetchone()
        self.assertEqual((opening, close), (100, 104))
        manifest = json.loads(metadata)
        directory = self.root / manifest["snapshot"]
        prices, verified = refresh.verify_snapshot(directory)
        self.assertEqual((verified, prices["AAPL", self.start]), (manifest, (opening, close)))
        self.assertEqual(manifest["corporate_actions"]["dividends"]["one"]["amount"], 1.25)
        self.assertEqual((directory / "chart.json").read_bytes(), raw)
        csv_file = directory / "prices.csv"
        csv_file.write_bytes(csv_file.read_bytes().replace(b"104.0", b"103.0"))
        with self.assertRaisesRegex(ValueError, "snapshot differs"):
            refresh.verify_snapshot(directory)

    def test_missing_horizon_recovers_and_committed_prices_are_immutable(self):
        dates = self.days[:5]
        now = observed_time(dates[-1])
        incomplete = refresh.refresh(self.root, now=now, fetch=lambda _: chart("AAPL", dates, {dates[2]}))
        self.assertEqual(incomplete["ledger"]["horizons"][5]["awaiting_prices"], 1)
        self.assertEqual(incomplete["symbols"]["AAPL"]["missing_sessions"], [str(dates[2])])
        self.assertEqual((incomplete["state"], incomplete["new_outcomes"]), ("partial", 1))
        self.observe("AAPL", dates[1])
        original = chart("AAPL", dates)
        revised = chart("AAPL", dates, closes={dates[0]: 104.01})
        conflict = refresh.refresh(self.root, now=now, fetch=lambda _: revised)
        self.assertEqual((conflict["state"], conflict["new_outcomes"]), ("partial", 1))
        self.assertEqual(conflict["symbols"]["AAPL"]["status"], "price_conflict")
        self.assertEqual(conflict["symbols"]["AAPL"]["conflicts"][0]["revised_sessions"], [str(dates[0])])
        self.assertEqual(self.db.execute("SELECT horizon FROM outcomes WHERE observation_id=2").fetchall(), [(1,)])
        fixed = refresh.refresh(self.root, now=now, fetch=lambda _: original)
        self.assertEqual((fixed["state"], fixed["new_outcomes"]), ("complete", 1))
        self.assertEqual(self.db.execute("SELECT count(*) FROM outcomes").fetchone()[0], 3)

    def test_one_cent_revision_only_blocks_adjacent_windows_containing_that_session(self):
        days = self.days
        self.observe("AAPL", days[1])
        self.observe("AAPL", days[3])
        first = refresh.refresh(self.root, now=observed_time(days[4]), fetch=lambda _: chart("AAPL", days[:5]))
        self.assertEqual(first["new_outcomes"], 4)
        originals = self.db.execute("SELECT * FROM outcomes ORDER BY observation_id,horizon").fetchall()
        first_snapshot = Path(first["run_directory"]) / "AAPL"
        original_files = {name: (first_snapshot / name).read_bytes()
                          for name in ("chart.json", "prices.csv", "manifest.json", "../summary.json")}
        # Existing cohorts only have their original archive and outcome rows before migration.
        self.db.execute("DROP TABLE outcome_price_series")

        now = observed_time(days[7])
        revised = chart("AAPL", days[1:8], closes={days[2]: 104.01})
        changed = refresh.refresh(self.root, now=now, fetch=lambda _: revised)
        self.assertEqual((changed["state"], changed["new_outcomes"]), ("partial", 1))
        row = changed["symbols"]["AAPL"]
        self.assertEqual(row["status"], "price_conflict")
        self.assertEqual(row["requested_sessions"], list(map(str, days[1:8])))
        self.assertEqual(row["conflicts"], [{"symbol": "AAPL", "bar_date": str(days[0]), "horizon": 5,
                                            "revised_sessions": [str(days[2])], "unverified_sessions": []}])
        self.assertEqual(changed["ledger"]["horizons"][5], {"pending": 0, "awaiting_prices": 1, "settled": 2})
        changed_run = Path(changed["run_directory"])
        self.assertEqual(json.loads((changed_run / "summary.json").read_text())["symbols"]["AAPL"], row)
        saved = self.db.execute("SELECT manifest,prices_hash FROM outcomes WHERE observation_id=3 AND horizon=5").fetchone()
        manifest = json.loads(saved[0])
        self.assertEqual(self.root / manifest["snapshot"], changed_run / "AAPL")
        new_prices, _ = refresh.verify_snapshot(self.root / manifest["snapshot"])
        self.assertEqual(saved[1], journal.digest(journal.canonical(
            journal.price_series(new_prices, "AAPL", days[3:8])).encode()))

        retry = refresh.refresh(self.root, now=now, fetch=lambda _: revised)
        self.assertEqual((retry["state"], retry["new_outcomes"]), ("partial", 0))
        self.assertEqual(retry["symbols"]["AAPL"]["conflicts"], row["conflicts"])
        self.assertEqual((Path(retry["run_directory"]) / "AAPL" / "chart.json").read_bytes(), revised)
        fixed = refresh.refresh(self.root, now=now, fetch=lambda _: chart("AAPL", days[1:8]))
        self.assertEqual((fixed["state"], fixed["new_outcomes"]), ("complete", 1))
        for original in originals:
            self.assertEqual(self.db.execute("SELECT * FROM outcomes WHERE observation_id=? AND horizon=?",
                                             original[:2]).fetchone(), original)
        for name, content in original_files.items():
            self.assertEqual((first_snapshot / name).read_bytes(), content)

    def test_bad_original_archive_leaves_partial_overlap_unverified(self):
        days = self.days
        self.observe("AAPL", days[1])
        first = refresh.refresh(self.root, now=observed_time(days[4]), fetch=lambda _: chart("AAPL", days[:5]))
        old_chart = Path(first["run_directory"]) / "AAPL" / "chart.json"
        old_chart.write_bytes(chart("AAPL", days[:5], closes={days[2]: 103.0}))

        later = refresh.refresh(self.root, now=observed_time(days[5]), fetch=lambda _: chart("AAPL", days[1:6]))
        self.assertEqual(later["new_outcomes"], 0)
        self.assertEqual(later["symbols"]["AAPL"]["conflicts"], [
            {"symbol": "AAPL", "bar_date": str(days[0]), "horizon": 5,
             "revised_sessions": [], "unverified_sessions": list(map(str, days[1:5]))},
        ])

    def test_independent_refresh_diagnostics_are_explicit_and_summary_stays_blind(self):
        independent = self.root / "research.sqlite3"
        with sqlite3.connect(independent) as db:
            self.db.backup(db)
        now = observed_time(self.start)
        fetch = Mock(return_value=chart("AAPL", [self.start]))
        with self.assertRaisesRegex(ValueError, "independent ledger"):
            refresh.refresh(self.root, now=now, diagnostics=True, fetch=fetch)
        fetch.assert_not_called()
        self.assertFalse((self.root / "settlements").exists())
        got = refresh.refresh(self.root, now=now, db_name=independent.name, diagnostics=True, fetch=fetch)
        self.assertEqual(got["ledger"]["horizons"][1]["score_hits"], 1)
        summary = Path(got["run_directory"]) / "summary.json"
        self.assertEqual(json.loads(summary.read_text())["ledger"]["horizons"]["1"],
                         {"pending": 0, "awaiting_prices": 0, "settled": 1})
        with patch.object(refresh, "datetime", wraps=datetime) as clock, redirect_stdout(io.StringIO()) as out:
            clock.now.return_value = now
            self.assertEqual(refresh.main(["--db", str(independent), "--diagnostics"]), 0)
        self.assertEqual(json.loads(out.getvalue())["ledger"]["horizons"]["1"]["score_hit_rate"], 1.0)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            refresh.main(["--directory", str(self.root), "--diagnostics"])

    def test_failure_isolated_with_raw_evidence_and_recoverable_backlog(self):
        self.observe("CVX")
        fetch = Mock(side_effect=[chart("AAPL", [self.start], metadata={"currency": "EUR"}),
                                  chart("CVX", [self.start])])
        now = observed_time(self.start)
        result = refresh.refresh(self.root, now=now, fetch=fetch)
        self.assertEqual((result["state"], result["new_outcomes"]), ("partial", 1))
        self.assertTrue((Path(result["run_directory"]) / "AAPL" / "chart.json").exists())
        outage = refresh.refresh(self.root, now=now, fetch=Mock(side_effect=TimeoutError("offline")))
        self.assertEqual(outage["symbols"]["AAPL"]["status"], "fetch_error")
        self.assertEqual(outage["ledger"]["horizons"][1]["awaiting_prices"], 1)
        recovered = refresh.refresh(self.root, now=now, fetch=lambda _: chart("AAPL", [self.start]))
        self.assertEqual((recovered["state"], recovered["new_outcomes"]), ("complete", 1))


if __name__ == "__main__":
    unittest.main()
