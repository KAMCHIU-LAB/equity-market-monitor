"""Fetch and archive published US daily prices for unsettled direction-v2 outcomes."""

import argparse
import csv
import io
import json
import math
import sqlite3
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import requests

from evaluation import forward_observations as journal
from index_market_sessions import EASTERN, session_hours

COLUMNS = ("open", "high", "low", "close", "volume")
VENUES = {"NMS", "NGM", "NCM", "NYQ", "PCX", "ASE", "BTS"}
BASIS = ("Yahoo historical daily quote OHLC in split-adjusted price units. "
         "The query excludes extended hours. Dividend-adjusted adjclose is excluded. "
         "https://finance.yahoo.com/quote/AAPL/history/ "
         "https://help.yahoo.com/kb/SLN28256.html")


def due_sessions(db, now):
    settled = set(map(tuple, db.execute("SELECT observation_id,horizon FROM outcomes")))
    required = defaultdict(set)
    for row in db.execute("SELECT id,symbol,entry_date FROM observations WHERE version=?", (journal.VERSION,)):
        days = journal.future_sessions(date.fromisoformat(row["entry_date"]))
        for horizon in journal.HORIZONS:
            if (row["id"], horizon) not in settled and journal.mature(days[horizon - 1], now):
                required[row["symbol"]].update(days[:horizon])
    return {symbol: sorted(days) for symbol, days in sorted(required.items())}


def query_url(symbol, sessions):
    if not journal.SYMBOL.fullmatch(symbol) or not sessions:
        raise ValueError("Expected a US symbol and at least one requested session")
    start, end = sessions[0], sessions[-1] + timedelta(days=1)

    def midnight(day):
        return int(datetime.combine(day, datetime.min.time(), EASTERN).timestamp())

    query = urlencode({"period1": midnight(start), "period2": midnight(end), "interval": "1d",
                       "events": "div,splits,capitalGains", "includePrePost": "false"})
    return f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?{query}"


def fetch_chart(url):
    with requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=(8, 20)) as response:
        response.raise_for_status()
        return response.content


def extract(raw, symbol, sessions):
    """Match only the requested US sessions and retain the provider's original price precision."""
    envelope = json.loads(raw)["chart"]
    if envelope.get("error") or len(envelope.get("result") or []) != 1:
        raise ValueError(f"{symbol}: provider returned no unique chart: {envelope.get('error')}")
    chart = envelope["result"][0]
    meta = chart["meta"]
    if (meta.get("symbol") != symbol or meta.get("currency") != "USD"
            or meta.get("exchangeTimezoneName") != EASTERN.key or meta.get("exchangeName") not in VENUES
            or meta.get("dataGranularity") != "1d" or meta.get("instrumentType") not in {"EQUITY", "ETF"}):
        raise ValueError(f"{symbol}: unexpected instrument, market, currency, timezone or bar interval")
    stamps = chart.get("timestamp") or []
    quotes = chart["indicators"]["quote"]
    if len(quotes) != 1 or any(len(quotes[0][field]) != len(stamps) for field in COLUMNS):
        raise ValueError(f"{symbol}: OHLCV and timestamp arrays do not align")
    rows = {}
    target = set(sessions)
    for i, stamp in enumerate(stamps):
        instant = datetime.fromtimestamp(stamp, timezone.utc)
        day = instant.astimezone(EASTERN).date()
        if day not in target:
            continue
        if day in rows or instant != session_hours(day)[0]:
            raise ValueError(f"{symbol}: ambiguous daily timestamp on {day}")
        values = [quotes[0][field][i] for field in COLUMNS]
        if None in values or values[-1] == 0:
            rows[day] = None
            continue
        if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in values):
            raise ValueError(f"{symbol}: invalid OHLCV on {day}")
        opening, high, low, close, _ = values
        if not low <= min(opening, close) <= max(opening, close) <= high:
            raise ValueError(f"{symbol}: inconsistent daily high/low on {day}")
        rows[day] = values
    events = chart.get("events", {})
    if not isinstance(events, dict):
        raise ValueError(f"{symbol}: invalid corporate-action block")
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(("symbol", "date", *COLUMNS))
    for day in sessions:
        if rows.get(day):
            writer.writerow((symbol, day.isoformat(), *rows[day]))
    return buf.getvalue().encode(), events


def snapshot_metadata(raw, symbol, sessions, retrieved_at, relative_path):
    if sessions != sorted(set(sessions)) or not all(journal.mature(d, retrieved_at) for d in sessions):
        raise ValueError("Requested prices must be distinct, ordered, completed US sessions")
    csv_bytes, events = extract(raw, symbol, sessions)
    manifest = {"source": "Yahoo Finance chart v8", "symbol": symbol, "currency": "USD",
                "session": "regular", "price_basis": "split_adjusted_ohlc", "adjustment_evidence": BASIS,
                "requested_sessions": [d.isoformat() for d in sessions], "query_url": query_url(symbol, sessions),
                "retrieved_at": retrieved_at.isoformat(), "corporate_actions": events, "snapshot": relative_path,
                "raw_sha256": journal.digest(raw), "csv_sha256": journal.digest(csv_bytes)}
    return csv_bytes, manifest


def verify_snapshot(snapshot_dir):
    """Rebuild the normalized prices and manifest from the original response before allowing settlement."""
    snapshot_dir = Path(snapshot_dir)
    manifest = json.loads((snapshot_dir / "manifest.json").read_bytes())
    symbol = manifest["symbol"]
    relative = Path(*snapshot_dir.parts[-3:]).as_posix()
    if snapshot_dir.name != symbol or snapshot_dir.parent.parent.name != "settlements":
        raise ValueError("Unrecognized settlement archive layout")
    raw = (snapshot_dir / "chart.json").read_bytes()
    sessions = [date.fromisoformat(s) for s in manifest["requested_sessions"]]
    normalized, expected = snapshot_metadata(raw, symbol, sessions, journal.instant(manifest["retrieved_at"]), relative)
    prices_file = snapshot_dir / "prices.csv"
    if manifest != expected or prices_file.read_bytes() != normalized:
        raise ValueError(f"{symbol}: snapshot differs from the archived provider response or manifest")
    return journal.load_prices(prices_file, snapshot_dir / "manifest.json")


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    tmp.replace(path)


def refresh(directory, *, now=None, fetch=fetch_chart, db_name=journal.COHORT_DB, diagnostics=False):
    directory = Path(directory).expanduser().resolve()
    uri = (directory / db_name).resolve().as_uri() + "?mode=rw"
    fixed_now = now
    now = fixed_now or datetime.now(timezone.utc)
    with closing(sqlite3.connect(uri, uri=True, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        if diagnostics:
            journal.require_diagnostics_ledger(db)
        due = due_sessions(db, now)
        results = {"checked_at": now.isoformat(), "state": "no_due_prices", "new_outcomes": 0, "symbols": {}}
        if not due:
            return {**results, "ledger": journal.status(db, now, diagnostics=diagnostics)}

        parent = directory / "settlements"
        parent.mkdir(exist_ok=True)
        run_dir = Path(tempfile.mkdtemp(dir=parent, prefix=now.strftime("%Y%m%dT%H%M%S%fZ-")))
        results.update(state="collecting", run_directory=str(run_dir))
        for symbol, sessions in due.items():
            results["symbols"][symbol] = {"status": "pending", "requested_sessions": list(map(str, sessions))}
        write_json(run_dir / "summary.json", results)
        for symbol, sessions in due.items():
            target = run_dir / symbol
            target.mkdir()
            entry = results["symbols"][symbol]
            try:
                raw = fetch(query_url(symbol, sessions))
            except (OSError, requests.RequestException) as exc:
                entry.update(status="fetch_error", reason=str(exc))
            else:
                (target / "chart.json").write_bytes(raw)
                try:
                    # Anchor eligibility to the start of this check, even if a download crosses the close.
                    actual = fixed_now or datetime.now(timezone.utc)
                    csv_bytes, manifest = snapshot_metadata(raw, symbol, sessions, actual,
                                                            target.relative_to(directory).as_posix())
                    (target / "prices.csv").write_bytes(csv_bytes)
                    write_json(target / "manifest.json", manifest)
                    prices, metadata = verify_snapshot(target)
                    settlement = journal.settle(db, prices, metadata, actual, archive_backed=True)
                    missing = [s.isoformat() for s in sessions if (symbol, s) not in prices]
                    conflicts = [row for row in settlement["conflicts"] if row["symbol"] == symbol]
                    state = "price_conflict" if conflicts else "missing_sessions" if missing else "complete"
                    entry.update(status=state, missing_sessions=missing, conflicts=conflicts,
                                 new_outcomes=settlement["new_outcomes"], raw_sha256=metadata["raw_sha256"])
                    results["new_outcomes"] += settlement["new_outcomes"]
                except (ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
                    entry.update(status="rejected", reason=str(exc))
            write_json(run_dir / "summary.json", results)
        checked = fixed_now or datetime.now(timezone.utc)
        results["ledger"] = journal.status(db, checked)
        backlog = sum(v["awaiting_prices"] for v in results["ledger"]["horizons"].values())
        results["state"] = "partial" if backlog or any(
            row["status"] != "complete" for row in results["symbols"].values()) else "complete"
        write_json(run_dir / "summary.json", results)
        if diagnostics:
            return {**results, "ledger": journal.status(db, checked, diagnostics=True)}
        return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--directory", type=Path, help="existing cohort directory and journal")
    target.add_argument("--db", type=Path, help="existing independent research ledger")
    parser.add_argument("--diagnostics", action="store_true", help="show performance for an independent ledger")
    args = parser.parse_args(argv)
    try:
        if args.db:
            path = args.db.expanduser().resolve()
            result = refresh(path.parent, db_name=path.name, diagnostics=args.diagnostics)
        else:
            result = refresh(args.directory, diagnostics=args.diagnostics)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(2, f"refresh forward: {exc}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result["state"] == "partial" else 0


if __name__ == "__main__":
    sys.exit(main())
