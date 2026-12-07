"""Record current US equity reports and pair their fixed horizons with later regular-session prices."""

import argparse
import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import cache
from pathlib import Path

from index_market_sessions import DAILY_BAR_DELAY, EASTERN, session_hours

HORIZONS = (1, 5, 20)
VERSION = "direction-v2"
COHORT_DB = "direction-v2.sqlite3"
MAX_REPORT_AGE = timedelta(minutes=10)
COVERAGE_STATES = {"observed", "no_data", "not_requested", "unsupported"}
DIMENSIONS = {"技术面", "基本面", "历史估值", "新闻情绪", "期权资金", "市场背景", "关键价位"}
SYMBOL = re.compile(r"[A-Z]{1,5}(?:-[A-Z])?")
SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY, version TEXT NOT NULL, symbol TEXT NOT NULL,
    bar_date TEXT NOT NULL, observed_at TEXT NOT NULL, captured_at TEXT NOT NULL,
    entry_date TEXT NOT NULL, score INTEGER NOT NULL, evidence TEXT NOT NULL,
    quality_status TEXT NOT NULL, report_hash TEXT NOT NULL,
    UNIQUE(version,symbol,bar_date), UNIQUE(version,symbol,entry_date)
);
CREATE TABLE IF NOT EXISTS outcomes (
    observation_id INTEGER NOT NULL REFERENCES observations(id), horizon INTEGER NOT NULL,
    exit_date TEXT NOT NULL, entry_open REAL NOT NULL, exit_close REAL NOT NULL,
    prices_hash TEXT NOT NULL, manifest TEXT NOT NULL, settled_at TEXT NOT NULL,
    PRIMARY KEY(observation_id,horizon)
);
"""
PRICE_SERIES_SCHEMA = """
CREATE TABLE IF NOT EXISTS outcome_price_series (
    observation_id INTEGER NOT NULL, horizon INTEGER NOT NULL, series TEXT NOT NULL,
    PRIMARY KEY(observation_id,horizon),
    FOREIGN KEY(observation_id,horizon) REFERENCES outcomes(observation_id,horizon)
)
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def instant(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("observed_at must include a UTC offset")
    return timestamp.astimezone(timezone.utc)


def latest_bar(now):
    day = now.astimezone(EASTERN).date()
    while True:
        hours = session_hours(day)
        if hours and hours[1] + DAILY_BAR_DELAY <= now:
            return day
        day -= timedelta(days=1)


def next_entry(now):
    day = now.astimezone(EASTERN).date()
    while True:
        hours = session_hours(day)
        if hours and now < hours[0]:
            return day
        day += timedelta(days=1)


def future_sessions(entry):
    days = []
    day = entry
    while len(days) < max(HORIZONS):
        if session_hours(day):
            days.append(day)
        day += timedelta(days=1)
    return days


def validate_report(symbol, report, now):
    if not SYMBOL.fullmatch(symbol):
        raise ValueError("Only US-listed equities and ETFs with supported ticker syntax are eligible")
    if report.get("data_mode") != "provider" or report.get("score_status") != "descriptive":
        raise ValueError(f"{symbol}: a scored provider report is required")
    quality = report["data_quality"]["status"]
    if quality not in ("ok", "warning") or report["data_quality"].get("errors"):
        raise ValueError(f"{symbol}: daily data did not pass validation")
    ev = report["score_evidence"]
    if (ev.get("version"), ev.get("interpretation"), ev.get("forecast_status")) != (
            VERSION, "descriptive", "unvalidated"):
        raise ValueError(f"{symbol}: unexpected scoring protocol")
    coverage = ev["field_coverage"]
    if set(coverage) != DIMENSIONS or not set(coverage.values()) <= COVERAGE_STATES:
        raise ValueError(f"{symbol}: invalid field coverage")
    if "not_requested" in coverage.values():
        raise ValueError(f"{symbol}: the forward protocol requires requesting all live dimensions")
    votes = report["signal_votes"]
    sums = {"bullish": 0, "bearish": 0}
    active, strong = set(), set()
    for vote in votes:
        side, weight, dimension = vote["type"], vote["weight"], vote["dimension"]
        if side not in sums or type(weight) is not int or weight <= 0 or dimension not in DIMENSIONS:
            raise ValueError(f"{symbol}: invalid signal vote")
        sums[side] += weight
        active.add(dimension)
        if weight >= 3:
            strong.add(side)
    raw = min(100, max(0, 50 + 3 * (sums["bullish"] - sums["bearish"])))
    cap = ev["trend_capped"]
    score = report["score"]
    expected_cap = report["trend"]["direction"] == "强势下跌" and raw > 45
    if (ev["bullish_weight"] != sums["bullish"] or ev["bearish_weight"] != sums["bearish"]
            or set(ev["directional_dimensions"]) != active or ev["raw_score"] != raw
            or cap is not expected_cap or ev["strong_conflict"] is not (len(strong) == 2)
            or type(score) is not int or score != (45 if cap else raw)):
        raise ValueError(f"{symbol}: score disagrees with its recorded evidence")

    seen = instant(report["observed_at"])
    if seen > now or now - seen > MAX_REPORT_AGE:
        raise ValueError(f"{symbol}: future or expired observed_at (capture within ten minutes)")
    bar = date.fromisoformat(report["bar_date"])
    if bar != latest_bar(seen) or bar != latest_bar(now):
        raise ValueError(f"{symbol}: daily bar is stale, provisional or in the future")
    entry = next_entry(now)
    future_sessions(entry)  # Reject observations with evaluation dates outside the verified calendar.
    return (VERSION, symbol, bar.isoformat(), seen.isoformat(), now.isoformat(),
            entry.isoformat(), score, canonical(ev), quality, digest(canonical(report).encode()))


def capture(db, reports, symbols, now=None):
    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError("Select each US-listed symbol exactly once")
    recorded, entries = 0, {}
    with db:
        db.execute("BEGIN IMMEDIATE")
        # Use the time the journal obtained its writer lock, especially near the opening auction.
        now = now or datetime.now(timezone.utc)
        rows = [validate_report(s, reports[s], now) for s in symbols]
        for row in rows:
            version, sym, bar, entry = row[0], row[1], row[2], row[5]
            old = db.execute("SELECT report_hash,entry_date FROM observations WHERE version=? AND symbol=? "
                             "AND (bar_date=? OR entry_date=?)", (version, sym, bar, entry)).fetchall()
            if old:
                if len(old) == 1 and old[0]["report_hash"] == row[-1]:
                    entries[sym] = old[0]["entry_date"]
                    continue
                raise ValueError(f"{sym}: conflicting report for the same bar or executable session")
            db.execute("INSERT INTO observations(version,symbol,bar_date,observed_at,captured_at,entry_date,"
                       "score,evidence,quality_status,report_hash) VALUES(?,?,?,?,?,?,?,?,?,?)", row)
            recorded += 1
            entries[sym] = entry
    return {"recorded": recorded, "identical": len(rows) - recorded, "state": "pending",
            "next_entries": entries}


def load_prices(path, manifest_file):
    raw = path.read_bytes()
    metadata = json.loads(manifest_file.read_text())
    if (metadata.get("csv_sha256") != digest(raw) or metadata.get("price_basis") != "split_adjusted_ohlc"
            or metadata.get("session") != "regular" or metadata.get("currency") != "USD"):
        raise ValueError("Manifest hash, price_basis, session or currency does not match this protocol")
    for key in ("source", "adjustment_evidence"):
        if not isinstance(metadata.get(key), str) or not metadata[key].strip():
            raise ValueError(f"Missing manifest field {key}")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    fields = rows.fieldnames or []
    if len(set(fields)) != len(fields) or not {"symbol", "date", "open", "close"} <= set(fields):
        raise ValueError("Prices require symbol,date,open,close")
    data = {}
    for row in rows:
        symbol = row["symbol"]
        day = date.fromisoformat(row["date"])
        key = (symbol, day)
        if key in data or not SYMBOL.fullmatch(symbol) or not session_hours(day):
            raise ValueError(f"Invalid or duplicate price key {key}")
        opening, close = float(row["open"]), float(row["close"])
        if not all(math.isfinite(p) and p > 0 for p in (opening, close)):
            raise ValueError(f"Invalid open/close for {key}")
        for field, limit in (("low", min(opening, close)), ("high", max(opening, close))):
            if field in row:
                value = float(row[field])
                if not math.isfinite(value) or value <= 0 or (value > limit if field == "low" else value < limit):
                    raise ValueError(f"Invalid {field} for {key}")
        if "volume" in row:
            volume = float(row["volume"])
            if not math.isfinite(volume) or volume <= 0:
                raise ValueError(f"No confirmed trading volume for {key}")
        data[key] = (opening, close)
    return data, metadata


def mature(day, now):
    return session_hours(day)[1] + DAILY_BAR_DELAY <= now


def ledger_path(db):
    filename = db.execute("PRAGMA database_list").fetchone()[2]
    return Path(filename).resolve() if filename else None


def require_diagnostics_ledger(db):
    path = ledger_path(db)
    if path and path.name == COHORT_DB:
        raise ValueError("Diagnostics require an independent ledger named differently from the formal cohort ledger")


def price_series(prices, symbol, days):
    if all((symbol, day) in prices for day in days):
        return [(str(day), *prices[symbol, day]) for day in days]
    return None


def price_disagreements(db, prices):
    path = ledger_path(db)

    @cache
    def archived_prices(manifest_text, symbol):
        if path is None:
            return {}
        try:
            metadata = json.loads(manifest_text)
            relative = Path(metadata["snapshot"])
            if (relative.is_absolute() or len(relative.parts) != 3 or relative.parts[0] != "settlements"
                    or relative.name != symbol or ".." in relative.parts):
                return {}
            target = (path.parent / relative).resolve()
            if not target.is_relative_to(path.parent / "settlements"):
                return {}
            from evaluation.refresh_forward import verify_snapshot

            archived, verified = verify_snapshot(target)
            return archived if verified == metadata and verified["symbol"] == symbol else {}
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError, RuntimeError):
            return {}

    revised, unverified = set(), set()
    symbols = {symbol for symbol, _ in prices}
    for old in db.execute("SELECT o.*,w.series,b.symbol,b.entry_date FROM outcomes o "
                          "JOIN observations b ON b.id=o.observation_id "
                          "LEFT JOIN outcome_price_series w USING (observation_id,horizon)"):
        symbol = old["symbol"]
        if symbol not in symbols:
            continue
        days = future_sessions(date.fromisoformat(old["entry_date"]))[:old["horizon"]]
        overlap = [day for day in days if (symbol, day) in prices]
        if not overlap:
            continue

        def matches(series):
            return (series is not None and old["exit_date"] == str(days[-1])
                    and series[0][1] == old["entry_open"] and series[-1][2] == old["exit_close"]
                    and digest(canonical(series).encode()) == old["prices_hash"])

        current = price_series(prices, symbol, days)
        if matches(current):
            continue
        stored = old["series"]
        original = None
        if stored and digest(stored.encode()) == old["prices_hash"]:
            stored_rows = json.loads(stored)
            if [row[0] for row in stored_rows] == list(map(str, days)) and matches(stored_rows):
                original = stored_rows
        if original is None:
            archived = price_series(archived_prices(old["manifest"], symbol), symbol, days)
            if matches(archived):
                original = archived
        if original is None and current is not None:
            # A legacy CSV record only retains endpoints and the full-window hash.
            # The hash can prove a reconstruction when the changes are limited to those endpoints.
            current[0] = (current[0][0], old["entry_open"], current[0][2])
            current[-1] = (current[-1][0], current[-1][1], old["exit_close"])
            if matches(current):
                original = current
        if original is not None:
            for day, (_, opening, close) in zip(days, original):
                key = (symbol, day)
                if key in prices and tuple(prices[key]) != (opening, close):
                    revised.add(key)
        else:
            # Unknown historical quotes cannot establish that an overlapping date was unchanged.
            unverified.update((symbol, day) for day in overlap)
            for day, column, field in ((days[0], 0, "entry_open"), (days[-1], 1, "exit_close")):
                key = (symbol, day)
                if key in prices and prices[key][column] != old[field]:
                    revised.add(key)
    return revised, unverified - revised


def settle(db, prices, metadata, now, *, diagnostics=False, archive_backed=False):
    if diagnostics:
        require_diagnostics_ledger(db)
    written, missing, conflicts = 0, [], []
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(PRICE_SERIES_SCHEMA)
        revised, unverified = price_disagreements(db, prices)
        settled = set(map(tuple, db.execute("SELECT observation_id,horizon FROM outcomes")))
        for obs in db.execute("SELECT * FROM observations ORDER BY id"):
            days = future_sessions(date.fromisoformat(obs["entry_date"]))
            symbol = obs["symbol"]
            for horizon in HORIZONS:
                window = days[:horizon]
                if (obs["id"], horizon) in settled or not mature(window[-1], now):
                    continue
                identity = {"symbol": symbol, "bar_date": obs["bar_date"], "horizon": horizon}
                absent = [str(day) for day in window if (symbol, day) not in prices]
                changed = [str(day) for day in window if (symbol, day) in revised]
                unknown = [str(day) for day in window if (symbol, day) in unverified]
                if absent:
                    missing.append({**identity, "missing_sessions": absent})
                if changed or unknown:
                    conflicts.append({**identity, "revised_sessions": changed, "unverified_sessions": unknown})
                if absent or changed or unknown:
                    continue
                series = price_series(prices, symbol, window)
                encoded = canonical(series)
                db.execute("INSERT INTO outcomes VALUES(?,?,?,?,?,?,?,?)",
                           (obs["id"], horizon, str(window[-1]), series[0][1], series[-1][2],
                            digest(encoded.encode()), canonical(metadata), now.isoformat()))
                if not archive_backed:
                    # A manual CSV import may have no durable archive against which to check a later revision.
                    db.execute("INSERT INTO outcome_price_series VALUES(?,?,?)", (obs["id"], horizon, encoded))
                written += 1
        progress = status(db, now, diagnostics=diagnostics)
    return {"new_outcomes": written, "missing": missing, "conflicts": conflicts, **progress}


def status(db, now, *, diagnostics=False):
    if diagnostics:
        require_diagnostics_ledger(db)
    obs_fields = "id,entry_date,score" if diagnostics else "id,entry_date"
    outcome_fields = "observation_id,horizon,entry_open,exit_close" if diagnostics else "observation_id,horizon"
    observations = db.execute(f"SELECT {obs_fields} FROM observations ORDER BY id").fetchall()
    settled = {(r["observation_id"], r["horizon"]): r for r in db.execute(f"SELECT {outcome_fields} FROM outcomes")}
    counts = {h: Counter() for h in HORIZONS}
    for obs in observations:
        days = future_sessions(date.fromisoformat(obs["entry_date"]))
        for horizon in HORIZONS:
            c = counts[horizon]
            result = settled.get((obs["id"], horizon))
            if not result:
                c["awaiting_prices" if mature(days[horizon-1], now) else "pending"] += 1
                continue
            c["settled"] += 1
            if not diagnostics:
                continue
            direction = 1 if obs["score"] >= 60 else -1 if obs["score"] < 40 else 0
            if not direction:
                c["neutral"] += 1
                continue
            diff = result["exit_close"] - result["entry_open"]
            if diff == 0:
                c["flat_called"] += 1
                continue
            c["paired"] += 1
            c["up_calls" if direction > 0 else "down_calls"] += 1
            c["score_hits"] += int(direction == (1 if diff > 0 else -1))
            c["always_up_hits"] += int(diff > 0)
    horizons = {}
    for h, c in counts.items():
        stats = {k: c[k] for k in ("pending", "awaiting_prices", "settled")}
        if diagnostics:
            stats.update({k: c[k] for k in ("neutral", "flat_called", "paired", "up_calls", "down_calls",
                                            "score_hits", "always_up_hits")})
            stats["score_hit_rate"] = c["score_hits"] / c["paired"] if c["paired"] else None
            stats["always_up_hit_rate"] = c["always_up_hits"] / c["paired"] if c["paired"] else None
        horizons[h] = stats
    return {"observations": len(observations), "forecast_status": "unvalidated", "horizons": horizons}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "status", "settle"):
        action = sub.add_parser(name)
        action.add_argument("--db", type=Path, required=True)
        if name != "capture":
            action.add_argument("--diagnostics", action="store_true", help="show performance for an independent ledger")
        if name == "capture":
            action.add_argument("--report", required=True, help="main.py --json output, or - for stdin")
            action.add_argument("--symbol", action="append", required=True, help="US-listed stock or ETF; repeatable")
        if name == "settle":
            action.add_argument("--prices", type=Path, required=True)
            action.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "capture":
            payload = sys.stdin.read() if args.report == "-" else Path(args.report).read_text()
            reports = json.loads(payload)
        elif args.command == "settle":
            prices, metadata = load_prices(args.prices, args.manifest)
        mode = {"capture": "rwc", "settle": "rw", "status": "ro"}[args.command]
        uri = args.db.expanduser().resolve().as_uri() + f"?mode={mode}"
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if args.command == "capture":
                db.executescript(SCHEMA)
                output = capture(db, reports, args.symbol)
            elif args.command == "settle":
                output = settle(db, prices, metadata, datetime.now(timezone.utc), diagnostics=args.diagnostics)
            else:
                output = status(db, datetime.now(timezone.utc), diagnostics=args.diagnostics)
        print(json.dumps(output, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.exit(2, f"forward observations: {exc}\n")


if __name__ == "__main__":
    main()
