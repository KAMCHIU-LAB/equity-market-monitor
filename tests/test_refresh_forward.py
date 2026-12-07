import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from evaluation import forward_observations as journal
from evaluation import refresh_forward as refresh
from index_market_sessions import session_hours


def observed_time(day):
    return session_hours(day)[1].astimezone(timezone.utc) + timedelta(minutes=30)


def chart(symbol, dates, missing=(), metadata=None):
    fields = {"open": 100.0, "high": 110.0, "low": 98.0, "close": 104.0, "volume": 50}
    quotes = {field: [val if d not in missing else None for d in dates] for field, val in fields.items()}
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
        self.root = Path(temp.name)
        self.db = sqlite3.connect(self.root / "direction-v2.sqlite3")
        self.addCleanup(self.db.close)
        self.db.executescript(journal.SCHEMA)
        self.start = date(2026, 11, 27)
        self.days = journal.future_sessions(self.start)
        self.observe("AAPL")

    def observe(self, symbol):
        self.db.execute("INSERT INTO observations(version,symbol,bar_date,observed_at,captured_at,entry_date,"
                        "score,evidence,quality_status,report_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (journal.VERSION, symbol, "2026-11-25", "2026-11-25T22:00:00+00:00",
                         "2026-11-25T22:00:00+00:00", str(self.start), 65, "{}", "ok", "fixture"))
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
        got_again = refresh.refresh(self.root, now=observed_time(self.start), fetch=fetch)
        self.assertEqual(got_again["state"], "no_due_prices")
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
        original = chart("AAPL", dates)
        revised = original.replace(b"104.0", b"104.5", 1)
        conflict = refresh.refresh(self.root, now=now, fetch=lambda _: revised)
        self.assertEqual(conflict["state"], "partial")
        self.assertIn("revised prices", conflict["symbols"]["AAPL"]["reason"])
        fixed = refresh.refresh(self.root, now=now, fetch=lambda _: original)
        self.assertEqual((fixed["state"], fixed["new_outcomes"]), ("complete", 1))
        self.assertEqual(self.db.execute("SELECT count(*) FROM outcomes").fetchone()[0], 2)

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
