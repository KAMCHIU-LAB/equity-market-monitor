"""Audit the prespecified six-stock prospective trial without interim performance reporting."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import numpy as np

from evaluation import forward_observations as journal
from evaluation.refresh_forward import verify_snapshot
from index_market_sessions import DAILY_BAR_DELAY, session_hours


FIRST_ENTRY = date(2026, 12, 8)
LAST_ENTRY = date(2027, 6, 1)
LAST_EXIT = date(2027, 6, 29)
FINAL_REVIEW_DAY = date(2027, 7, 7)
FINAL_CUTOFF = session_hours(FINAL_REVIEW_DAY)[1] + DAILY_BAR_DELAY
PINNED_SOURCE_SHA256 = "786265a2e4246d963077be041355945a7d59013352534827a653799e0b84f4b4"
PINNED_GIT_HEAD = "b12fcae6e4c1d567b1045745ca7563520bc374b4"
PROTOCOL = "direction-v2-120-openings"
COHORT = ("AAPL", "CVX", "JNJ", "MSFT", "PG", "XOM")
SCORE_VERSION = "direction-v2"
ARCHIVE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError)


def trade_days(start, end):
    day = start
    days = []
    while day <= end:
        if session_hours(day):
            days.append(day)
        day += timedelta(days=1)
    return tuple(days)


ENTRIES = trade_days(FIRST_ENTRY, LAST_ENTRY)
EXITS = {d: journal.future_sessions(d)[-1] for d in ENTRIES}
assert len(ENTRIES) == 120 and EXITS[LAST_ENTRY] == LAST_EXIT


def read_captures(directory):
    """Index first captures only; a later 'already_recorded' run cannot supply an original."""
    archive = defaultdict(list)
    for path in sorted(directory.glob("20*Z-*/summary.json")):
        try:
            run = json.loads(path.read_bytes())
            fp = run["code_fingerprint"]
            if (run["version"] != SCORE_VERSION or tuple(run["cohort"]) != COHORT
                    or run["denominator"] != len(COHORT) or set(run["symbols"]) != set(COHORT)
                    or fp["git_head"] != PINNED_GIT_HEAD or fp["source_sha256"] != PINNED_SOURCE_SHA256
                    or journal.digest(journal.canonical(fp["files_sha256"]).encode()) != PINNED_SOURCE_SHA256):
                continue
            for symbol, row in run["symbols"].items():
                if row.get("status") == "recorded" and row.get("stdout") == f"{symbol}.json":
                    archive[symbol, row["entry_date"]].append((path, row, run))
        except ARCHIVE_ERRORS:
            continue
    return archive


def check_capture(observation, archive, as_of):
    symbol = observation["symbol"]
    candidates = archive[symbol, observation["entry_date"]]
    if len(candidates) != 1:
        raise ValueError("missing_or_ambiguous_capture_archive")
    path, row, run = candidates[0]
    payload = json.loads((path.parent / f"{symbol}.json").read_bytes())
    if set(payload) != {symbol}:
        raise ValueError("capture_symbol_mismatch")
    report = payload[symbol]
    captured = journal.instant(observation["captured_at"])
    seen = journal.instant(report["observed_at"])
    quality = report["data_quality"]
    if (captured > as_of or journal.instant(run["started_at"]) > seen
            or (run.get("completed_at") and captured > journal.instant(run["completed_at"]))
            or report.get("market") != "us" or report.get("currency") != "USD"
            or row.get("bar_date") != report["bar_date"] or row.get("observed_at") != report["observed_at"]
            or row.get("score_status") != report.get("score_status") or quality.get("can_analyze") is not True
            or quality.get("latest_bar_date") != report["bar_date"] or quality.get("expected_session") != report["bar_date"]
            or journal.instant(quality["as_of"]) > seen):
        raise ValueError("capture_record_mismatch")
    # capture() preserves the writer clock's UTC offset in the captured_at column.
    expected = journal.validate_report(symbol, report, datetime.fromisoformat(observation["captured_at"]))
    keys = ("version", "symbol", "bar_date", "observed_at", "captured_at", "entry_date", "score",
            "evidence", "quality_status", "report_hash")
    if tuple(observation[key] for key in keys) != expected:
        raise ValueError("capture_ledger_mismatch")
    return str(path.parent.name), observation["report_hash"]


def check_outcome(directory, observation, outcome, as_of, snapshot):
    symbol = observation["symbol"]
    days = journal.future_sessions(date.fromisoformat(observation["entry_date"]))
    settled_at = journal.instant(outcome["settled_at"])
    metadata = json.loads(outcome["manifest"])
    relative = Path(metadata["snapshot"])
    if (relative.is_absolute() or len(relative.parts) != 3 or relative.parts[0] != "settlements"
            or relative.parts[-1] != symbol or ".." in relative.parts):
        raise ValueError("invalid_price_archive_path")
    prices, confirmed = snapshot((directory / relative).resolve())
    if (confirmed != metadata or metadata["symbol"] != symbol or outcome["exit_date"] != str(days[-1])
            or outcome["horizon"] != 20 or not journal.mature(days[-1], journal.instant(metadata["retrieved_at"]))
            or not journal.instant(metadata["retrieved_at"]) <= settled_at <= as_of):
        raise ValueError("settlement_record_mismatch")
    series = [(str(d), *prices[symbol, d]) for d in days]
    if (journal.digest(journal.canonical(series).encode()) != outcome["prices_hash"]
            or series[0][1] != outcome["entry_open"] or series[-1][2] != outcome["exit_close"]):
        raise ValueError("settlement_price_mismatch")
    return series[-1][2] - series[0][1], outcome["prices_hash"], metadata["raw_sha256"], metadata["snapshot"]


def performance(completed):
    # Match the historical paired comparison, resampling all fixed date positions.
    bins = Counter()
    by_date = {d: [0, 0] for d in ENTRIES}
    directions = Counter()
    for entry, _, score, change in completed:
        side = "up" if score >= 60 else "down" if score < 40 else "neutral"
        directions[side] += 1
        if side == "neutral":
            continue
        bins[side + "_positive"] += int(change > 0)
        if change == 0:
            bins["flat_called"] += 1
            continue
        correct, baseline = int((side == "up") == (change > 0)), int(change > 0)
        bins["paired"] += 1
        bins[side + "_called"] += 1
        bins["score_hits"] += correct
        bins["always_up_hits"] += baseline
        by_date[entry][0] += 1
        by_date[entry][1] += correct - baseline
    daily = np.asarray(list(by_date.values()), dtype=int)
    rng = np.random.default_rng(8311)
    starts = rng.integers(0, len(daily), size=(2000, 6, 1))
    sampled = (starts + np.arange(20)) % len(daily)
    totals = daily[sampled].sum(axis=(1, 2))
    usable = totals[:, 0] > 0
    interval = None
    if usable.any():
        interval = np.quantile(totals[usable, 1] / totals[usable, 0], [.025, .975]).tolist()
    n = bins["paired"]
    difference = bins["score_hits"] - bins["always_up_hits"]
    unresolved = len(ENTRIES) * len(COHORT) - len(completed)
    def share(label):
        return bins[label + "_positive"] / directions[label] if directions[label] else None
    score_hits, up_hits = bins["score_hits"], bins["always_up_hits"]
    return {"paired": n, "called_dates": int((daily[:, 0] > 0).sum()),
            "up_calls": bins["up_called"], "down_calls": bins["down_called"],
            "neutral": directions["neutral"], "flat_called": bins["flat_called"],
            "score_hits": score_hits, "always_up_hits": up_hits,
            "score_hit_rate": score_hits / n if n else None, "always_up_hit_rate": up_hits / n if n else None,
            "difference": difference / n if n else None, "paired_95_interval": interval,
            "up_band_positive_share": share("up"), "down_band_positive_share": share("down"),
            "worst_case_net_hits": difference - unresolved, "unresolved_slots": unresolved}


def evaluate(completed):
    m = performance(completed)
    sizes = Counter(row[1] for row in completed)
    gates = {"overall_coverage": len(completed) >= 648,
             "per_symbol_coverage": all(sizes[s] >= 96 for s in COHORT),
             "minimum_calls": m["paired"] >= 250, "minimum_dates": m["called_dates"] >= 60,
             "both_directions": min(m["up_calls"], m["down_calls"]) > 0}
    performance_gates = {
        "positive_lower_bound": bool(m["paired_95_interval"] and m["paired_95_interval"][0] > 0),
        "ordered_direction_bands": (m["up_band_positive_share"] is not None
                                    and m["down_band_positive_share"] is not None
                                    and m["up_band_positive_share"] > m["down_band_positive_share"]),
        "positive_worst_case_net_hits": m["worst_case_net_hits"] > 0}
    verdict = "insufficient_evidence"
    if all(gates.values()):
        verdict = "criteria_met_for_fixed_cohort" if all(performance_gates.values()) else "criteria_not_met"
    return {"decision": verdict, "metrics": m, "coverage_gates": gates, "performance_gates": performance_gates}


def ledger_rows(directory):
    path = directory / "direction-v2.sqlite3"
    if not path.exists():
        return [], {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        observations = db.execute("SELECT * FROM observations ORDER BY id").fetchall()
        outcomes = {r["observation_id"]: r for r in db.execute("SELECT * FROM outcomes WHERE horizon=20")}
    return observations, outcomes


def inspect(directory, now):
    as_of = min(now, FINAL_CUTOFF)
    slots = {(s, str(d)): d for d in ENTRIES for s in COHORT}
    observations, outcomes = ledger_rows(directory)
    records = {}
    excluded = 0
    for r in observations:
        key = (r["symbol"], r["entry_date"])
        if r["version"] != SCORE_VERSION or key not in slots:
            excluded += 1
        else:
            records[key] = r
    archive = read_captures(directory)
    details = defaultdict(dict)
    counts = Counter()
    by_symbol = {s: Counter() for s in COHORT}
    completed, hashes = [], []
    @lru_cache(maxsize=None)
    def snapshot(path):
        if not path.is_relative_to(directory.resolve()):
            raise ValueError("invalid_price_archive_path")
        return verify_snapshot(path)
    for (symbol, iso_date), day in slots.items():
        opened = session_hours(day)[0] <= as_of
        counts["opened_slots"] += opened
        obs = records.get((symbol, iso_date))
        if obs is None:
            if opened:
                details[iso_date][symbol] = "missing_capture"
            continue
        try:
            archive_name, report_hash = check_capture(obs, archive, as_of)
        except ARCHIVE_ERRORS as exc:
            details[iso_date][symbol] = f"unverified_capture: {exc}"
            continue
        counts["verified_captures"] += 1
        by_symbol[symbol]["verified_captures"] += 1
        if not journal.mature(EXITS[day], as_of):
            counts["pending_20d"] += 1
            continue
        outcome = outcomes.get(obs["id"])
        if outcome is None:
            details[iso_date][symbol] = "awaiting_20d_prices"
            continue
        try:
            change, window_hash, raw_price_hash, price_archive = check_outcome(directory, obs, outcome, as_of, snapshot)
        except ARCHIVE_ERRORS as exc:
            details[iso_date][symbol] = f"unverified_20d_outcome: {exc}"
            continue
        completed.append((day, symbol, obs["score"], change))
        hashes.append([iso_date, symbol, archive_name, report_hash, price_archive, raw_price_hash, window_hash])
        by_symbol[symbol]["verified_20d_outcomes"] += 1
    phase = "collecting" if now < session_hours(LAST_ENTRY)[0] else "pending_outcomes"
    if now >= FINAL_CUTOFF:
        phase = "terminal"
    result = {"protocol": PROTOCOL, "phase": phase, "as_of": as_of.isoformat(),
              "protocol_sha256": journal.digest(Path(__file__).with_name("forward_review_protocol.md").read_bytes()),
              "source_sha256": PINNED_SOURCE_SHA256, "source_head": PINNED_GIT_HEAD, "symbols": list(COHORT),
              "first_entry": str(FIRST_ENTRY), "last_entry": str(LAST_ENTRY), "last_exit": str(LAST_EXIT),
              "final_review_cutoff": FINAL_CUTOFF.isoformat(), "forecast_status": "unvalidated",
              "coverage": {"planned_slots": len(slots), "opened_slots": counts["opened_slots"],
                           "verified_captures": counts["verified_captures"], "verified_20d_outcomes": len(completed),
                           "pending_20d": counts["pending_20d"], "excluded_observations": excluded,
                           "by_symbol": {s: {"planned": len(ENTRIES), "verified_captures": c["verified_captures"],
                                             "verified_20d_outcomes": c["verified_20d_outcomes"]}
                                         for s, c in by_symbol.items()}}, "missing_or_unverified": dict(details)}
    if phase == "terminal":
        result.update(evaluate(completed))
        result["verified_evidence_sha256"] = journal.digest(journal.canonical(hashes).encode())
    return result


def read_receipt(path):
    record = json.loads(path.read_bytes())
    result = record["result"]
    if (result["phase"] != "terminal" or result["protocol"] != PROTOCOL
            or journal.digest(journal.canonical(result).encode()) != record["sha256"]):
        raise ValueError("terminal receipt failed its integrity check")
    return result


def review(directory, now):
    directory = Path(directory).expanduser().resolve()
    if not directory.is_dir():
        raise ValueError("observation directory does not exist")
    path = directory / "reviews" / f"{PROTOCOL}.json"
    if now >= FINAL_CUTOFF and path.exists():
        return read_receipt(path)
    result = inspect(directory, now)
    if result["phase"] == "terminal":
        path.parent.mkdir(exist_ok=True)
        payload = {"result": result, "sha256": journal.digest(journal.canonical(result).encode())}
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as tmp:
            tmp_path = Path(tmp.name)
            try:
                json.dump(payload, tmp, ensure_ascii=False, allow_nan=False, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
                try:
                    os.link(tmp_path, path)
                except FileExistsError:
                    pass
            finally:
                tmp_path.unlink(missing_ok=True)
        return read_receipt(path)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = review(args.directory, datetime.now(timezone.utc))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.exit(2, f"forward review: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
