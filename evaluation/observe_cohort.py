"""Collect every member of the fixed US cohort and preserve the first eligible score per session."""

import argparse
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from subprocess import run as run_report

from evaluation import forward_observations as journal

ROOT = Path(__file__).resolve().parents[1]
COHORT = ("AAPL", "CVX", "JNJ", "MSFT", "PG", "XOM")
ACCEPTED = {"recorded", "already_recorded"}


def utc_now():
    return datetime.now(timezone.utc)


def code_fingerprint():
    files = sorted((*ROOT.glob("*.py"), Path(journal.__file__), Path(__file__).resolve()))
    hashes = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    try:
        head = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT, stderr=subprocess.DEVNULL,
            timeout=5, text=True,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        head = None
    return {"git_head": head, "source_sha256": hashlib.sha256(journal.canonical(hashes).encode()).hexdigest(),
            "files_sha256": hashes}


def fetch(symbol, run_dir, timeout):
    stdout = run_dir / f"{symbol}.json"
    stderr = run_dir / f"{symbol}.stderr.txt"
    try:
        with stdout.open("wb") as out, stderr.open("wb") as err:
            child = run_report([sys.executable, str(ROOT / "main.py"), "-s", symbol, "--json"],
                               cwd=ROOT, stdout=out, stderr=err, timeout=timeout, check=False)
        if child.returncode:
            detail = stderr.read_bytes()[-1200:].decode("utf-8", errors="replace").strip()
            return {"status": "process_error", "reason": f"main.py exited {child.returncode}: {detail}"}, None
        payload = json.loads(stdout.read_bytes())
        if not isinstance(payload, dict) or set(payload) != {symbol} or not isinstance(payload[symbol], dict):
            raise ValueError(f"expected one JSON report for {symbol}")
        report = payload[symbol]
        metadata = {key: report[key] for key in ("bar_date", "observed_at", "score_status") if key in report}
        if "error" in report:
            return {**metadata, "status": "data_error", "reason": str(report["error"])}, None
        return metadata, payload
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "reason": f"main.py exceeded {timeout}s"}, None
    except OSError as exc:
        return {"status": "io_error", "reason": str(exc)}, None
    except ValueError as exc:
        return {"status": "invalid_output", "reason": str(exc)}, None


def capture(db, symbol, payload):
    try:
        result = journal.capture(db, payload, [symbol])
        entry = result["next_entries"][symbol]
        if result["recorded"]:
            return {"status": "recorded", "entry_date": entry}
        if entry == journal.next_entry(utc_now()).isoformat():
            return {"status": "already_recorded", "entry_date": entry, "reason": "identical report"}
        return {"status": "bar_already_used", "original_entry_date": entry,
                "reason": "this bar is already recorded for an earlier executable session"}
    except ValueError as exc:
        if str(exc) == f"{symbol}: conflicting report for the same bar or executable session":
            entry = journal.next_entry(utc_now()).isoformat()
            old = db.execute("SELECT bar_date FROM observations WHERE version=? AND symbol=? AND entry_date=?",
                             (journal.VERSION, symbol, entry)).fetchone()
            if old:
                return {"status": "already_recorded", "entry_date": entry, "original_bar_date": old["bar_date"],
                        "reason": "first report retained; current report differs"}
            return {"status": "bar_already_used", "reason": str(exc)}
        return {"status": "capture_rejected", "reason": str(exc)}
    except (TypeError, KeyError, AttributeError, OverflowError, sqlite3.Error) as exc:
        return {"status": "capture_error", "reason": str(exc)}


def save_summary(run_dir, summary):
    tmp = run_dir / "summary.json.tmp"
    tmp.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(run_dir / "summary.json")


def observe(directory, timeout):
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    run_dir = Path(tempfile.mkdtemp(dir=directory, prefix=started.strftime("%Y%m%dT%H%M%S%fZ-")))
    rows = {s: {"status": "pending", "stdout": f"{s}.json", "stderr": f"{s}.stderr.txt"} for s in COHORT}
    db_path = directory / "direction-v2.sqlite3"
    summary = {"started_at": started.isoformat(), "state": "collecting", "version": journal.VERSION,
               "cohort": COHORT, "denominator": len(COHORT), "symbols": rows,
               "database": str(db_path), "run_directory": str(run_dir), "code_fingerprint": code_fingerprint()}
    save_summary(run_dir, summary)
    with closing(sqlite3.connect(db_path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(journal.SCHEMA)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = {pool.submit(fetch, s, run_dir, timeout): s for s in COHORT}
            for job in as_completed(jobs):
                symbol = jobs[job]
                fields, payload = job.result()
                if payload is not None:
                    fields.update(capture(db, symbol, payload))
                rows[symbol].update(fields)
                save_summary(run_dir, summary)
    counts = Counter(row["status"] for row in rows.values())
    missing = [symbol for symbol, row in rows.items() if row["status"] not in ACCEPTED]
    entries = Counter(row["entry_date"] for row in rows.values() if row["status"] in ACCEPTED)
    state = "partial" if missing else "split_sessions" if len(entries) > 1 else "complete"
    summary.update(state=state, counts=dict(counts), missing=missing, entry_dates=dict(entries),
                   completed_at=utc_now().isoformat())
    save_summary(run_dir, summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True, help="parent directory for runs and the SQLite journal")
    parser.add_argument("--timeout", type=int, default=180, help="maximum seconds per stock (default 180)")
    args = parser.parse_args(argv)
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    try:
        summary = observe(args.directory, args.timeout)
    except (OSError, sqlite3.Error) as exc:
        parser.exit(2, f"observe cohort: {exc}\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["state"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
