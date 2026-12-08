import json
import sqlite3
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from evaluation import forward_observations as journal
from evaluation import refresh_forward
from evaluation import review_forward as audit
from index_market_sessions import session_hours


def fingerprint(value):
    return journal.digest(journal.canonical(value).encode())


class ReviewTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.run = self.root / "20261207T175000000000Z-archive"
        self.run.mkdir()
        self.db = sqlite3.connect(self.root / "direction-v2.sqlite3")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(journal.SCHEMA)
        self.files = {"model.py": "1" * 64}
        p = patch.object(audit, "PINNED_SOURCE_SHA256", fingerprint(self.files))
        p.start()
        self.addCleanup(p.stop)
        self.now = session_hours(audit.FIRST_ENTRY)[0] - timedelta(hours=1)
        bar = str(journal.latest_bar(self.now))
        self.src = {"observed_at": self.now.isoformat(), "bar_date": bar, "score_status": "descriptive",
                    "market": "us", "currency": "USD", "data_mode": "provider", "score": 62,
                    "data_quality": {"status": "ok", "errors": [], "can_analyze": True,
                                     "as_of": self.now.isoformat(), "latest_bar_date": bar, "expected_session": bar},
                    "signal_votes": [{"type": "bullish", "dimension": "技术面", "weight": 4}],
                    "trend": {"direction": "盘整"}, "score_evidence": {
                       "version": journal.VERSION, "interpretation": "descriptive", "forecast_status": "unvalidated",
                       "field_coverage": {k: "observed" if k == "技术面" else "no_data" for k in journal.DIMENSIONS},
                       "directional_dimensions": ["技术面"], "raw_score": 62, "bullish_weight": 4, "bearish_weight": 0,
                       "trend_capped": False, "strong_conflict": False}}
        self.summary = {"version": journal.VERSION, "cohort": list(audit.COHORT), "denominator": 6,
                        "started_at": self.now.isoformat(), "completed_at": (self.now + timedelta(seconds=2)).isoformat(),
                        "symbols": {s: {"status": "unavailable"} for s in audit.COHORT}, "code_fingerprint": {
                            "git_head": audit.PINNED_GIT_HEAD, "source_sha256": audit.PINNED_SOURCE_SHA256,
                            "files_sha256": self.files}}
        self.summary["symbols"]["AAPL"] = {"status": "recorded", "stdout": "AAPL.json", "bar_date": bar,
                                            "observed_at": self.src["observed_at"], "entry_date": str(audit.FIRST_ENTRY),
                                            "score_status": "descriptive"}
        self.save()
        journal.capture(self.db, {"AAPL": self.src}, ["AAPL"], self.now)

    def save(self):
        (self.run / "summary.json").write_text(json.dumps(self.summary))
        (self.run / "AAPL.json").write_text(json.dumps({"AAPL": self.src}))

    def settle_one(self):
        days = journal.future_sessions(audit.FIRST_ENTRY)
        when = (session_hours(days[-1])[1] + timedelta(hours=1)).astimezone(timezone.utc)
        fields = {"open": 100, "close": 110, "high": 111, "low": 99, "volume": 1000}
        info = {"symbol": "AAPL", "currency": "USD", "exchangeTimezoneName": "America/New_York",
                "exchangeName": "NMS", "instrumentType": "EQUITY", "dataGranularity": "1d"}
        result = {"meta": info, "timestamp": [int(session_hours(d)[0].timestamp()) for d in days],
                  "indicators": {"quote": [{k: [v] * len(days) for k, v in fields.items()}]}}
        content = json.dumps({"chart": {"result": [result], "error": None}}).encode()
        refresh_forward.refresh(self.root, now=when, fetch=lambda _: content)
        return when

    def test_schedule_before_open_off_cohort_missing_denominator_and_no_peeking(self):
        self.assertEqual((len(audit.ENTRIES), audit.EXITS[audit.LAST_ENTRY]), (120, audit.LAST_EXIT))
        self.assertEqual(len(audit.trade_days(audit.LAST_EXIT + timedelta(days=1), audit.FINAL_REVIEW_DAY)), 5)
        journal.capture(self.db, {"QQQ": self.src}, ["QQQ"], self.now)
        early = audit.review(self.root, self.now)
        self.assertEqual(early["phase"], "collecting")
        self.assertEqual(early["coverage"]["planned_slots"], 720)
        self.assertEqual(early["coverage"]["opened_slots"], 0)
        self.assertEqual(early["coverage"]["verified_captures"], 1)
        self.assertEqual(early["coverage"]["excluded_observations"], 1)
        self.assertNotIn("metrics", early)
        after = audit.review(self.root, session_hours(audit.FIRST_ENTRY)[0])
        self.assertEqual(after["coverage"]["opened_slots"], 6)
        self.assertEqual(len(after["missing_or_unverified"][str(audit.FIRST_ENTRY)]), 5)
        self.assertEqual(after["coverage"]["pending_20d"], 1)

    def test_incompatible_code_mismatched_report_and_ledger_stay_unverified(self):
        self.summary["code_fingerprint"]["files_sha256"] = {"other": "f" * 64}
        self.save()
        self.assertEqual(audit.inspect(self.root, self.now)["coverage"]["verified_captures"], 0)
        self.summary["code_fingerprint"]["files_sha256"] = self.files
        self.src["market"] = "hk"
        self.save()
        self.assertEqual(audit.inspect(self.root, self.now)["coverage"]["verified_captures"], 0)
        self.src["market"] = "us"
        self.save()
        with self.db:
            self.db.execute("UPDATE observations SET score=99")
        self.assertEqual(audit.inspect(self.root, self.now)["coverage"]["verified_captures"], 0)
        (self.run / "AAPL.json").unlink()
        self.assertEqual(audit.inspect(self.root, self.now)["coverage"]["verified_captures"], 0)

    def test_full_archive_settlement_and_terminal_receipt(self):
        when = self.settle_one()
        interim = audit.review(self.root, when)
        self.assertEqual(interim["coverage"]["verified_20d_outcomes"], 1)
        self.assertNotIn("metrics", interim)
        last = audit.review(self.root, audit.FINAL_CUTOFF - timedelta(seconds=1))
        self.assertEqual(last["phase"], "pending_outcomes")
        self.assertNotIn("metrics", last)
        final = audit.review(self.root, audit.FINAL_CUTOFF)
        self.assertEqual(final["phase"], "terminal")
        self.assertEqual(final["decision"], "insufficient_evidence")
        self.assertEqual(final["metrics"]["paired"], 1)
        self.assertEqual(final["metrics"]["always_up_hits"], 1)
        self.assertIn("unvalidated", final["forecast_status"])
        (self.run / "AAPL.json").unlink()
        self.assertEqual(final, audit.review(self.root, audit.FINAL_CUTOFF + timedelta(days=1)))
        receipt = self.root / "reviews" / f"{audit.PROTOCOL}.json"
        r = json.loads(receipt.read_text())
        r["result"]["decision"] = "changed"
        receipt.write_text(json.dumps(r))
        with self.assertRaisesRegex(ValueError, "integrity"):
            audit.review(self.root, audit.FINAL_CUTOFF)

    def test_corrupt_raw_price_and_delayed_correction_are_unusable(self):
        self.settle_one()
        raw = next(self.root.glob("settlements/*/AAPL/chart.json"))
        original = raw.read_bytes()
        raw.write_bytes(original.replace(b"110", b"104"))
        self.assertEqual(audit.inspect(self.root, audit.FINAL_CUTOFF)["coverage"]["verified_20d_outcomes"], 0)
        raw.write_bytes(original)
        with self.db:
            self.db.execute("UPDATE outcomes SET settled_at=? WHERE horizon=20",
                            ((audit.FINAL_CUTOFF + timedelta(seconds=1)).isoformat(),))
        self.assertEqual(audit.inspect(self.root, audit.FINAL_CUTOFF + timedelta(days=3))["coverage"]["verified_20d_outcomes"], 0)

    def test_registered_criteria_include_all_dates_and_penalize_missingness(self):
        good = [(d, s, 62 if i % 2 else 38, 1 if i % 2 else -1)
                for d in audit.ENTRIES for i, s in enumerate(audit.COHORT)]
        decision = audit.evaluate(good)
        self.assertEqual(decision["decision"], "criteria_met_for_fixed_cohort")
        self.assertEqual(decision["metrics"]["paired_95_interval"], [0.5, 0.5])
        revised = [(d, s, score, -change) for d, s, score, change in good]
        self.assertEqual(audit.evaluate(revised)["decision"], "criteria_not_met")
        only_five_names = [r for r in good if r[1] != "AAPL"]
        self.assertEqual(audit.evaluate(only_five_names)["decision"], "insufficient_evidence")
        flat = audit.performance([(audit.FIRST_ENTRY, "AAPL", 50, 0),
                                  (audit.FIRST_ENTRY, "CVX", 38, 0)])
        self.assertEqual((flat["neutral"], flat["flat_called"], flat["paired"]), (1, 1, 0))
        self.assertEqual(flat["worst_case_net_hits"], -718)


if __name__ == "__main__":
    unittest.main()
