import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from evaluation import forward_observations as fw


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def report(now, bar="2026-11-25", weight=4):
    """Input fields follow the stock CLI contract; capture retains its full canonical digest."""
    score = max(0, min(100, 50 + 3 * weight))
    votes = [{"type": "bullish" if weight > 0 else "bearish", "weight": abs(weight),
              "name": "fixture", "dimension": "技术面"}] if weight else []
    return {
        "observed_at": now.isoformat(), "bar_date": bar, "score_status": "descriptive",
        "data_mode": "provider", "score": score, "data_quality": {"status": "ok", "errors": []},
        "signal_votes": votes, "trend": {"direction": "横盘震荡"}, "score_evidence": {
            "version": fw.VERSION, "interpretation": "descriptive", "forecast_status": "unvalidated",
            "field_coverage": {k: "observed" if k == "技术面" else "no_data" for k in fw.DIMENSIONS},
            "directional_dimensions": ["技术面"] if votes else [], "raw_score": score,
            "bullish_weight": max(0, weight), "bearish_weight": max(0, -weight),
            "trend_capped": False, "strong_conflict": False,
        },
    }


class ForwardObservationTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(fw.SCHEMA)
        self.addCleanup(self.db.close)
        self.seen = utc("2026-11-25T21:35:00")
        self.r = report(self.seen)

    def capture(self, at=None):
        return fw.capture(self.db, {"AAPL": self.r}, ["AAPL"], at or self.seen)

    def test_current_capture_and_holiday_early_close(self):
        outcome = self.capture()
        self.assertEqual(outcome["next_entries"], {"AAPL": "2026-11-27"})
        row = self.db.execute("SELECT * FROM observations").fetchone()
        self.assertEqual(row["report_hash"], fw.digest(fw.canonical(self.r).encode()))
        self.assertEqual(json.loads(row["evidence"]), self.r["score_evidence"])
        self.assertEqual(fw.status(self.db, utc("2026-11-27T18:29:59"))["horizons"][1]["pending"], 1)
        self.assertEqual(fw.status(self.db, utc("2026-11-27T18:30:00"))["horizons"][1]["awaiting_prices"], 1)

    def test_capture_at_open_and_idempotent_crossing_open(self):
        before = utc("2026-11-27T14:29:59")
        after = before + timedelta(seconds=1)
        self.r = report(before)
        self.assertEqual(self.capture(before)["next_entries"]["AAPL"], "2026-11-27")
        retry = self.capture(after)
        self.assertEqual(retry["next_entries"]["AAPL"], "2026-11-27")
        self.assertEqual(retry["identical"], 1)
        got = fw.capture(self.db, {"QQQ": report(after)}, ["QQQ"], after)
        self.assertEqual(got["next_entries"]["QQQ"], "2026-11-30")

    def test_disabled_live_dimension_cannot_join_default_cohort(self):
        self.r["score_evidence"]["field_coverage"]["基本面"] = "not_requested"
        with self.assertRaisesRegex(ValueError, "all live dimensions"):
            self.capture()

    def test_reject_replays_bad_sources_and_partial_captures(self):
        for key, value in [("data_mode", "synthetic"), ("data_mode", "local_csv"),
                           ("score_status", "invalid_data"), ("observed_at", self.seen.date().isoformat()),
                           ("observed_at", (self.seen - timedelta(minutes=11)).isoformat()),
                           ("observed_at", (self.seen + timedelta(seconds=1)).isoformat()),
                           ("score", 98), ("bar_date", "2026-11-24"), ("bar_date", "2026-11-27")]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                fw.capture(self.db, {"AAPL": self.r, "QQQ": dict(self.r, **{key: value})},
                           ["AAPL", "QQQ"], self.seen)
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone()[0], 0)
        self.capture()
        self.r = report(self.seen + timedelta(seconds=1))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.capture(self.seen + timedelta(seconds=1))

    def test_reject_second_bar_aimed_at_same_open(self):
        at_noon = utc("2026-11-27T16:00:00")
        fw.capture(self.db, {"AAPL": report(at_noon)}, ["AAPL"], at_noon)
        finalized = utc("2026-11-27T18:31:00")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            fw.capture(self.db, {"AAPL": report(finalized, "2026-11-27")}, ["AAPL"], finalized)

    def test_settlement_missing_sessions_revisions_and_paired_denominators(self):
        symbols = ["AAPL", "MSFT", "SPY", "QQQ"]
        reports = {s: report(self.seen, weight=w) for s,w in zip(symbols, [4, -4, 0, 4])}
        fw.capture(self.db, reports, symbols, self.seen)
        days = fw.future_sessions(fw.next_entry(self.seen))
        prices = {(s,d): (100, {"AAPL": 101, "MSFT": 99, "SPY": 102, "QQQ": 100}[s])
                  for s in symbols for d in days}
        old = prices.pop(("AAPL", days[2]))
        now = utc("2027-01-05T23:00:00")
        first = fw.settle(self.db, prices, {"source": "fixture"}, now, diagnostics=True)
        self.assertEqual(first["horizons"][1]["paired"], 2)
        self.assertEqual(first["horizons"][1]["neutral"], 1)
        self.assertEqual(first["horizons"][1]["flat_called"], 1)
        self.assertEqual(first["horizons"][1]["score_hits"], 2)
        self.assertEqual(first["horizons"][1]["always_up_hits"], 1)
        self.assertEqual(first["horizons"][5]["awaiting_prices"], 1)
        self.assertEqual(first["horizons"][20]["awaiting_prices"], 1)
        prices["AAPL", days[2]] = old
        self.assertEqual(fw.settle(self.db, prices, {}, now)["new_outcomes"], 2)
        self.assertEqual(fw.settle(self.db, prices, {}, now)["new_outcomes"], 0)
        originals = self.db.execute("SELECT * FROM outcomes ORDER BY observation_id,horizon").fetchall()
        prices["AAPL", days[0]] = (100, 102)
        retry = fw.settle(self.db, prices, {}, now)
        self.assertEqual(retry["new_outcomes"], 0)
        self.assertEqual(retry["horizons"][1], {"pending": 0, "awaiting_prices": 0, "settled": 4})
        self.assertEqual(self.db.execute("SELECT * FROM outcomes ORDER BY observation_id,horizon").fetchall(), originals)
        self.assertEqual(fw.status(self.db, now, diagnostics=True)["horizons"][1]["score_hits"], 2)

    def test_partial_overlap_with_legacy_csv_requires_proof_of_original_quotes(self):
        self.capture()
        days = fw.future_sessions(fw.next_entry(self.seen))
        prices = {("AAPL", day): (100.0, 104.0) for day in days[:7]}
        through_five = utc("2026-12-03T21:30:00")
        fw.settle(self.db, prices, {}, through_five)
        self.db.execute("DROP TABLE outcome_price_series")  # Recreate a pre-upgrade ledger with no raw archive.

        for capture_day, bar in (("2026-11-27T18:31:00", "2026-11-27"),
                                 ("2026-12-03T21:31:00", "2026-12-03")):
            seen = utc(capture_day)
            fw.capture(self.db, {"AAPL": report(seen, bar)}, ["AAPL"], seen)
        now = utc("2026-12-07T21:30:00")
        partial = {("AAPL", day): prices["AAPL", day] for day in days[1:7]}
        checked = fw.settle(self.db, partial, {}, now)
        self.assertEqual(checked["new_outcomes"], 1)
        self.assertEqual(checked["conflicts"], [
            {"symbol": "AAPL", "bar_date": "2026-11-27", "horizon": 1,
             "revised_sessions": [], "unverified_sessions": [str(days[1])]},
            {"symbol": "AAPL", "bar_date": "2026-11-27", "horizon": 5,
             "revised_sessions": [], "unverified_sessions": list(map(str, days[1:5]))},
        ])
        self.assertEqual(fw.settle(self.db, prices, {}, now)["new_outcomes"], 2)

    def test_new_manual_settlement_retains_interior_prices_for_partial_overlap(self):
        self.capture()
        days = fw.future_sessions(fw.next_entry(self.seen))
        prices = {("AAPL", day): (100.0, 104.0) for day in days[:7]}
        fw.settle(self.db, prices, {}, utc("2026-12-03T21:30:00"))
        seen = utc("2026-11-27T18:31:00")
        fw.capture(self.db, {"AAPL": report(seen, "2026-11-27")}, ["AAPL"], seen)
        del prices["AAPL", days[0]]
        prices["AAPL", days[2]] = (100.0, 104.01)
        now = utc("2026-12-07T21:30:00")
        checked = fw.settle(self.db, prices, {}, now)
        self.assertEqual(checked["new_outcomes"], 1)
        self.assertEqual(checked["conflicts"], [{"symbol": "AAPL", "bar_date": "2026-11-27", "horizon": 5,
                                                "revised_sessions": [str(days[2])], "unverified_sessions": []}])
        self.assertEqual(fw.settle(self.db, prices, {}, now)["new_outcomes"], 0)

    def test_horizon_uses_first_executable_open_and_exact_nth_close(self):
        self.capture()
        days = fw.future_sessions(fw.next_entry(self.seen))
        prices = {("AAPL", day): (100.0 if i == 0 else 200.0, 100.0 + i)
                  for i, day in enumerate(days)}
        fw.settle(self.db, prices, {}, utc("2027-01-05T23:00:00"))
        rows = self.db.execute("SELECT horizon,entry_open,exit_close,exit_date FROM outcomes ORDER BY horizon")
        self.assertEqual([tuple(r) for r in rows], [(h,100.0,100.0+h-1,str(days[h-1])) for h in fw.HORIZONS])

    def test_calendar_boundaries_and_premature_settlement(self):
        self.capture()
        end = fw.settle(self.db, {}, {}, utc("2026-11-27T14:00:00"))
        self.assertEqual(end["new_outcomes"], 0)
        self.assertEqual(end["missing"], [])
        self.assertEqual(end["horizons"][1]["pending"], 1)
        at = utc("2028-12-22T23:00:00")
        with self.assertRaises(ValueError):
            fw.capture(self.db, {"AAPL": report(at,"2028-12-22")}, ["AAPL"], at)

    def test_import_requires_hash_adjustment_and_unique_prices(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, meta = Path(tmp)/"prices.csv", Path(tmp)/"manifest.json"
            rows = "symbol,date,open,close\nAAPL,2026-11-27,100,103\n"
            manifest = {"source": "test", "adjustment_evidence": "provider specification",
                        "price_basis": "split_adjusted_ohlc", "session": "regular", "currency": "USD"}
            def write(text):
                data.write_text(text)
                manifest["csv_sha256"] = fw.digest(data.read_bytes())
                meta.write_text(json.dumps(manifest))
            write(rows)
            prices,_ = fw.load_prices(data, meta)
            self.assertEqual(next(iter(prices.values())), (100,103))
            data.write_text(rows+"\n")
            with self.assertRaisesRegex(ValueError, "Manifest"):
                fw.load_prices(data, meta)
            write(rows+rows.splitlines(keepends=True)[1])
            with self.assertRaisesRegex(ValueError, "duplicate"):
                fw.load_prices(data, meta)
            write(rows.replace("100,103", "NaN,103"))
            with self.assertRaisesRegex(ValueError, "open/close"):
                fw.load_prices(data, meta)

    def test_cli_persists_and_read_only_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "record.sqlite"
            report_path = Path(tmp) / "report.json"
            report_path.write_text(json.dumps({"AAPL": self.r}))
            argv = ["forward_observations", "capture", "--db", str(db_path), "--report", str(report_path),
                    "--symbol", "AAPL"]
            with patch("sys.argv", argv), patch.object(fw, "datetime", wraps=datetime) as clock:
                clock.now.return_value = self.seen
                with redirect_stdout(io.StringIO()) as out:
                    fw.main()
                self.assertEqual(json.loads(out.getvalue())["recorded"], 1)
            with patch("sys.argv", ["forward_observations", "status", "--db", str(db_path)]):
                with redirect_stdout(io.StringIO()) as out:
                    fw.main()
                self.assertEqual(json.loads(out.getvalue())["observations"], 1)
            absent = Path(tmp)/"absent.sqlite"
            with patch("sys.argv", ["forward_observations", "status", "--db", str(absent)]):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    fw.main()
            self.assertFalse(absent.exists())

    def test_cli_masks_formal_status_and_settle_and_allows_independent_diagnostics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / fw.COHORT_DB
            self.capture()
            with sqlite3.connect(db_path) as db:
                self.db.backup(db)
            data, manifest = root / "prices.csv", root / "manifest.json"
            data.write_text("symbol,date,open,close\nAAPL,2026-11-27,100,103\n")
            manifest.write_text(json.dumps({"source": "test", "adjustment_evidence": "provider specification",
                                            "price_basis": "split_adjusted_ohlc", "session": "regular", "currency": "USD",
                                            "csv_sha256": fw.digest(data.read_bytes())}))
            now = utc("2026-11-27T18:31:00")

            def run(command, path, *extra):
                with (patch("sys.argv", ["forward_observations", command, "--db", str(path), *extra]),
                      patch.object(fw, "datetime", wraps=datetime) as clock,
                      redirect_stdout(io.StringIO()) as out):
                    clock.now.return_value = now
                    fw.main()
                return json.loads(out.getvalue())

            settle_args = ("--prices", str(data), "--manifest", str(manifest))
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run("settle", db_path, *settle_args, "--diagnostics")
            settled = run("settle", db_path, *settle_args)
            self.assertEqual(settled["new_outcomes"], 1)
            self.assertEqual(settled["horizons"]["1"], {"pending": 0, "awaiting_prices": 0, "settled": 1})
            self.assertEqual(run("status", db_path)["horizons"], settled["horizons"])
            alias = root / "alias.sqlite3"
            alias.symlink_to(db_path)
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                run("status", alias, "--diagnostics")
            independent = root / "research.sqlite3"
            with sqlite3.connect(independent) as db:
                self.db.backup(db)
            diagnostic = run("settle", independent, *settle_args, "--diagnostics")
            self.assertEqual(diagnostic["horizons"]["1"]["score_hits"], 1)
            self.assertEqual(run("status", independent, "--diagnostics")["horizons"]["1"]["score_hit_rate"], 1.0)
