"""Prospective comparison of two personal US equity exposure decisions."""

import argparse
from contextlib import closing
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3

from evaluation import forward_observations as journal
from evaluation import refresh_forward
from index_market_sessions import DAILY_BAR_DELAY, EASTERN, session_hours

SCHEMA = """
CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, entry_date TEXT NOT NULL,
    exit_date TEXT NOT NULL, entry_at TEXT NOT NULL, exit_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL, starting TEXT NOT NULL, target TEXT NOT NULL,
    fee_bps TEXT NOT NULL, UNIQUE(symbol, entry_date)
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY REFERENCES plans(id), recorded_at TEXT NOT NULL,
    target TEXT NOT NULL, report_sha256 TEXT NOT NULL, report BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS settlements (
    id INTEGER PRIMARY KEY REFERENCES decisions(id), recorded_at TEXT NOT NULL,
    result TEXT NOT NULL, chart BLOB NOT NULL, manifest BLOB NOT NULL
);
"""
VENUES = {"NMS", "NGM", "NCM", "NYQ", "PCX", "ASE", "BTS"}
USAGE = r"""Use one private ledger on a local filesystem. Example sequence from the repo root:

  personal_db="$HOME/stock-decisions.sqlite3"
  python3.12 -m evaluation.decision_pair --db "$personal_db" plan AAPL ENTRY EXIT \
      --starting 0.25 --target 0.50 --fee-bps 5 --unviewed
  python3.12 main.py -s AAPL --json > report.json
  python3.12 -m evaluation.decision_pair --db "$personal_db" decide 1 report.json --target 0.75
  python3.12 -m evaluation.decision_pair --db "$personal_db" settle 1
  python3.12 -m evaluation.decision_pair --db "$personal_db" show 1
  python3.12 -m evaluation.decision_pair --db "$personal_db" summary

ENTRY and EXIT are US session dates (YYYY-MM-DD). Record the plan before
generating or viewing the report. The report must come from the single-symbol
Stock Monitor JSON command and the decision must be recorded within ten minutes
of report generation and before entry. An unchanged decision is valid.
Once the exit bar has matured, settle fetches the Yahoo chart by ticker and date
range or accepts an optional snapshot directory containing chart.json and
manifest.json in the evaluation.refresh_forward format. Summary counts every
registered plan, including those whose entry cutoff passed without a decision.

Targets are fractions of starting account value at the entry open. Both paths
begin with the same exposure, trade to their targets at that open, and liquidate
at the scheduled exit close. Returns and their difference are fractions of
starting account value. Fees apply to absolute traded value at both auctions.
The model assumes cash earns zero and excludes dividends, slippage and taxes.
It models fractional exposure and assumes fees can be funded. The verified
calendar has a fixed coverage window. The local clock, honest viewing attestation
and authenticity of supplied provider artifacts remain the user's responsibility.
The ledger retains evidence in SQLite. Direct database or clock manipulation
is outside its guarantees. Individual comparisons do not establish causality.
"""


def utc_now():
    return datetime.now(timezone.utc)


def bounded_decimal(value, maximum):
    if not re.fullmatch(r"\d{1,5}(?:\.\d{1,8})?", value):
        raise ValueError("Expected a nonnegative decimal with at most eight fractional digits")
    number = Decimal(value)
    if number > maximum:
        raise ValueError(f"Expected a value from 0 to {maximum}")
    return str(number)


def plan(db, args, now):
    if not args.unviewed:
        raise ValueError("Attest that you have not viewed the report with --unviewed")
    symbol = args.symbol.upper()
    if not journal.SYMBOL.fullmatch(symbol):
        raise ValueError("Expected a US equity or ETF ticker")
    entry, exit_day = map(date.fromisoformat, (args.entry, args.exit))
    entry_hours, exit_hours = map(session_hours, (entry, exit_day))
    if not entry_hours or not exit_hours or exit_day < entry:
        raise ValueError("Entry and exit must be ordered US trading sessions")
    if now >= entry_hours[0]:
        raise ValueError("A personal plan must be recorded before the scheduled entry open")
    record = dict(symbol=symbol, entry_date=str(entry), exit_date=str(exit_day),
                  entry_at=entry_hours[0].isoformat(), exit_at=exit_hours[1].isoformat(),
                  recorded_at=now.isoformat(), starting=bounded_decimal(args.starting, 1),
                  target=bounded_decimal(args.target, 1), fee_bps=bounded_decimal(args.fee_bps, 10000))
    row = db.execute(
        """INSERT INTO plans(symbol,entry_date,exit_date,entry_at,exit_at,recorded_at,starting,target,fee_bps)
           VALUES(:symbol,:entry_date,:exit_date,:entry_at,:exit_at,:recorded_at,:starting,:target,:fee_bps)""",
        record,
    )
    return {"id": row.lastrowid, **record}


def decide(db, pair, args):
    raw = args.report.read_bytes()
    payload = json.loads(raw)
    now = utc_now()
    if now >= journal.instant(pair["entry_at"]):
        raise ValueError("A decision must be recorded before the scheduled entry open")
    symbol = pair["symbol"]
    if not isinstance(payload, dict) or set(payload) != {symbol}:
        raise ValueError(f"Expected a single report for {symbol}")
    report = payload[symbol]
    if not isinstance(report, dict) or "error" in report:
        raise ValueError("Expected a successful report")
    observed = journal.instant(report["observed_at"])
    if not journal.instant(pair["recorded_at"]) < observed <= now:
        raise ValueError("The report must be generated after the original plan and before the decision")
    journal.validate_report(symbol, report, now)
    journal.canonical(report)  # Reject non-finite values anywhere in the retained evidence.
    target = bounded_decimal(args.target, 1)
    report_hash = journal.digest(raw)
    recorded_at = utc_now()
    if (not now <= recorded_at < journal.instant(pair["entry_at"])
            or recorded_at - observed > journal.MAX_REPORT_AGE):
        raise ValueError("The report or entry cutoff passed during validation")
    record = {"id": pair["id"], "recorded_at": recorded_at.isoformat(),
              "target": target, "report_sha256": report_hash}
    db.execute("INSERT INTO decisions VALUES(:id,:recorded_at,:target,:report_sha256,:report)",
               {**record, "report": raw})
    return record


def archived_prices(raw, manifest, pair, now):
    symbol = pair["symbol"]
    entry, exit_day = (date.fromisoformat(pair[key]) for key in ("entry_date", "exit_date"))
    days = {entry, exit_day}
    hours = {day: session_hours(day) for day in days}
    exit_at = journal.instant(pair["exit_at"])
    if (not all(hours.values()) or hours[entry][0] != journal.instant(pair["entry_at"])
            or hours[exit_day][1] != exit_at):
        raise ValueError("Current calendar does not match the registered entry and exit")
    retrieved = journal.instant(manifest["retrieved_at"])
    requested = set(manifest["requested_sessions"])
    expected = {"symbol": symbol, "source": "Yahoo Finance chart v8", "currency": "USD",
                "session": "regular", "price_basis": "split_adjusted_ohlc",
                "raw_sha256": journal.digest(raw)}
    if any(manifest.get(key) != value for key, value in expected.items()):
        raise ValueError("Archive manifest must match the instrument, price basis and raw chart hash")
    if not set(map(str, days)) <= requested or not exit_at + DAILY_BAR_DELAY <= retrieved <= now:
        raise ValueError("Archive must cover both sessions and have been retrieved after exit prices matured")

    envelope = json.loads(raw, parse_float=Decimal)["chart"]
    results = envelope.get("result") or []
    if envelope.get("error") or len(results) != 1:
        raise ValueError("Expected one successful Yahoo Finance chart")
    chart = results[0]
    meta = chart["meta"]
    if (meta.get("symbol"), meta.get("currency"), meta.get("exchangeTimezoneName"),
            meta.get("dataGranularity")) != (symbol, "USD", EASTERN.key, "1d") or (
            meta.get("exchangeName") not in VENUES or meta.get("instrumentType") not in {"EQUITY", "ETF"}):
        raise ValueError("Unexpected instrument, market, currency, timezone or bar interval")
    stamps = chart["timestamp"]
    quotes, = chart["indicators"]["quote"]
    fields = ("open", "high", "low", "close", "volume")
    if any(len(quotes[key]) != len(stamps) for key in fields):
        raise ValueError("Daily timestamps and OHLCV arrays must align")
    rows = {}
    for index, stamp in enumerate(stamps):
        if type(stamp) is not int:
            raise ValueError("Invalid daily timestamp")
        timestamp = datetime.fromtimestamp(stamp, EASTERN)
        day = timestamp.date()
        if day not in days:
            continue
        if day in rows or timestamp != hours[day][0]:
            raise ValueError(f"Ambiguous daily timestamp on {day}")
        values = [quotes[key][index] for key in fields]
        if not all(type(v) in (int, Decimal) and Decimal(v).is_finite() and v > 0 for v in values):
            raise ValueError(f"Invalid OHLCV on {day}")
        opening, high, low, close, _ = values
        if not low <= min(opening, close) <= max(opening, close) <= high:
            raise ValueError(f"Invalid daily high/low on {day}")
        rows[day] = (Decimal(opening), Decimal(close))
    if set(rows) != days:
        raise ValueError("Missing confirmed daily prices for entry or exit")
    return rows[entry][0], rows[exit_day][1]


def settle(db, pair, args, now):
    decision = db.execute("SELECT target FROM decisions WHERE id=?", (pair["id"],)).fetchone()
    if decision is None:
        raise ValueError("Record a post-report decision before settlement")
    if db.execute("SELECT 1 FROM settlements WHERE id=?", (pair["id"],)).fetchone():
        raise ValueError("duplicate settlement")
    if args.archive is None:
        if now < journal.instant(pair["exit_at"]) + DAILY_BAR_DELAY:
            raise ValueError("Exit prices have not matured")
        symbol = pair["symbol"]
        sessions = sorted({date.fromisoformat(pair[key]) for key in ("entry_date", "exit_date")})
        chart = refresh_forward.fetch_chart(refresh_forward.query_url(symbol, sessions))
        now = utc_now()
        _, metadata = refresh_forward.snapshot_metadata(
            chart, symbol, sessions, now, f"sqlite:settlements/{pair['id']}")
        manifest = journal.canonical(metadata).encode("utf-8")
    else:
        chart = (args.archive / "chart.json").read_bytes()
        manifest = (args.archive / "manifest.json").read_bytes()
        metadata = json.loads(manifest)
    entry, exit_price = archived_prices(chart, metadata, pair, now)
    starting, original, revised, fee_bps = map(
        Decimal, (pair["starting"], pair["target"], decision["target"], pair["fee_bps"]))
    price_ratio = exit_price / entry
    rate = fee_bps / 10000

    def net(target):
        entry_fee = abs(target - starting) * rate
        exit_fee = target * price_ratio * rate
        return target * (price_ratio - 1) - entry_fee - exit_fee

    original_net, revised_net = net(original), net(revised)
    result = {key: str(value) for key, value in (
        ("entry_open", entry), ("exit_close", exit_price), ("original_net_return", original_net),
        ("revised_net_return", revised_net), ("net_difference", revised_net - original_net))}
    result.update(id=pair["id"], recorded_at=now.isoformat(), chart_sha256=metadata["raw_sha256"])
    db.execute("INSERT INTO settlements VALUES(?,?,?,?,?)",
               (pair["id"], now.isoformat(), journal.canonical(result), chart, manifest))
    return result


def summarize(rows, now):
    counts = dict(plans=0, unchanged_decisions=0, missed=0, open=0,
                  matured_unsettled=0, settled=0)
    for row in rows:
        counts["plans"] += 1
        if row["decision_target"] is None:
            status = "missed" if now >= journal.instant(row["entry_at"]) else "open"
        else:
            if Decimal(row["decision_target"]) == Decimal(row["target"]):
                counts["unchanged_decisions"] += 1
            if row["settled_id"] is not None:
                status = "settled"
            elif now >= journal.instant(row["exit_at"]) + DAILY_BAR_DELAY:
                status = "matured_unsettled"
            else:
                status = "open"
        counts[status] += 1
    return counts


def execute(db, args):
    db.row_factory = sqlite3.Row
    if args.command in {"show", "summary"}:
        db.execute("BEGIN")
    else:
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA + "\n".join(
            f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op} BEFORE {op} ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'Decision ledger is append-only'); END;"
            for table in ("plans", "decisions", "settlements") for op in ("UPDATE", "DELETE")))
        db.execute("BEGIN IMMEDIATE")
    if args.command == "summary":
        rows = db.execute("""SELECT plans.entry_at, plans.exit_at, plans.target,
                                    decisions.target AS decision_target, settlements.id AS settled_id
                             FROM plans LEFT JOIN decisions USING (id)
                                        LEFT JOIN settlements USING (id)""")
        return summarize(rows, utc_now())
    if args.command == "plan":
        return plan(db, args, utc_now())
    pair = db.execute("SELECT * FROM plans WHERE id=?", (args.id,)).fetchone()
    if pair is None:
        raise ValueError(f"Unknown plan {args.id}")
    if args.command == "decide":
        return decide(db, pair, args)
    if args.command == "settle":
        return settle(db, pair, args, utc_now())
    decision = db.execute("SELECT recorded_at,target,report_sha256 FROM decisions WHERE id=?",
                          (args.id,)).fetchone()
    outcome = db.execute("SELECT result FROM settlements WHERE id=?", (args.id,)).fetchone()
    return {"plan": dict(pair), "decision": dict(decision) if decision else None,
            "settlement": json.loads(outcome["result"]) if outcome else None}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=USAGE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True, help="path to the personal SQLite ledger")
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("plan", help="record an original plan before the report")
    register.add_argument("symbol")
    register.add_argument("entry")
    register.add_argument("exit")
    register.add_argument("--starting", required=True)
    register.add_argument("--target", required=True)
    register.add_argument("--fee-bps", required=True)
    register.add_argument("--unviewed", action="store_true")
    for name in ("decide", "settle", "show"):
        command = commands.add_parser(name)
        command.add_argument("id", type=int)
        if name == "decide":
            command.add_argument("report", type=Path)
            command.add_argument("--target", required=True)
        elif name == "settle":
            command.add_argument("archive", type=Path, nargs="?")
    commands.add_parser("summary", help="count every plan by decision and settlement status")
    args = parser.parse_args(argv)
    # Only prospective registration can create a ledger. Fail fast on writer contention.
    mode = {"plan": "rwc", "show": "ro", "summary": "ro"}.get(args.command, "rw")
    uri = args.db.absolute().as_uri() + "?mode=" + mode
    try:
        if args.command == "summary" and not args.db.exists():
            result = summarize((), utc_now())
        else:
            with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db, db:
                result = execute(db, args)
    except sqlite3.IntegrityError as exc:
        parser.exit(2, f"error: duplicate or prohibited ledger change ({exc})\n")
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError,
            ArithmeticError, IndexError) as exc:
        parser.exit(2, f"error: {exc}\n")
    print(journal.canonical(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
