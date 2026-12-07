"""Collect and settle one cycle of the predeclared US forward trial."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone

from evaluation import forward_observations as journal
from evaluation import review_forward as review
from evaluation.observe_cohort import COHORT
from index_market_sessions import DAILY_BAR_DELAY, EASTERN, session_hours

ROOT = Path(__file__).resolve().parents[1]


def write_atomic(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    tmp.replace(path)


def run_json(repo, args, timeout):
    result = subprocess.run([sys.executable, "-B", *args], cwd=repo, capture_output=True,
                            text=True, timeout=timeout, check=False)
    if result.returncode not in (0, 1) or not result.stdout.strip():
        raise RuntimeError(f"{args[0:2]} exited {result.returncode}: {result.stderr[-800:]}")
    return result.returncode, json.loads(result.stdout)


def collection_plan(db, now):
    """Only book after the last published close and strictly before the next executable open."""
    day = now.astimezone(EASTERN).date()
    if day > review.LAST_ENTRY:
        return "collection_finished", None
    entry = journal.next_entry(now)
    if not review.FIRST_ENTRY <= entry <= review.LAST_ENTRY:
        return "outside_collection_window", None
    hours = session_hours(day)
    if hours and hours[0] <= now < hours[1] + DAILY_BAR_DELAY:
        return "awaiting_completed_session", entry
    symbols = {r[0] for r in db.execute("SELECT symbol FROM observations WHERE version=? AND entry_date=?",
                                         (journal.VERSION, entry.isoformat()))}
    if set(COHORT) <= symbols:
        return "already_captured", entry
    if session_hours(entry)[0] - now < timedelta(minutes=15):
        return "too_close_to_open", entry
    return "capture", entry


def capture_if_needed(directory, frozen, now):
    uri = (directory / "direction-v2.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        decision, entry = collection_plan(db, now)
    if decision != "capture":
        return {"state": decision, "entry": str(entry) if entry else None}
    _, fingerprint = run_json(frozen, ["-c", "import json; from evaluation.observe_cohort import code_fingerprint; "
                                          "print(json.dumps(code_fingerprint()))"], 30)
    if (fingerprint["git_head"] != review.PINNED_GIT_HEAD or
            fingerprint["source_sha256"] != review.PINNED_SOURCE_SHA256):
        raise ValueError("Frozen report code differs from the first observation")
    code, result = run_json(frozen, ["-m", "evaluation.observe_cohort", "--directory", str(directory)], 780)
    return {"state": result["state"], "entry": str(entry), "run_directory": result["run_directory"],
            "exit": code, "counts": result["counts"]}


def cycle(directory, frozen):
    directory = directory.resolve(strict=True)
    final = directory / "forward-final.json"
    with (directory / ".forward-cycle.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "already_running"}
        now = datetime.now(timezone.utc)
        cutoff = review.FINAL_CUTOFF
        receipt = directory / "reviews" / f"{review.PROTOCOL}.json"
        if now >= cutoff and receipt.is_file() and final.is_file():
            authoritative = review.read_receipt(receipt)
            if final.read_bytes() != (json.dumps(authoritative, ensure_ascii=False, indent=2) + "\n").encode():
                write_atomic(final, json.dumps(authoritative, ensure_ascii=False, indent=2) + "\n")
            return {"state": "finished", "final_report": str(final)}
        summary = {"started_at": now.isoformat(), "errors": {}}
        if now < cutoff:
            try:
                capture = capture_if_needed(directory, frozen, now)
                summary["capture"] = capture
                if capture.get("exit"):
                    summary["errors"]["capture"] = capture["state"]
            except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
                summary["errors"]["capture"] = str(exc)
            try:
                code, settlement = run_json(ROOT, ["-m", "evaluation.refresh_forward", "--directory", str(directory)], 1200)
                # Outcome accuracy remains masked until the prespecified review.
                summary["settlement"] = {"exit": code, **{k: settlement[k] for k in ("state", "new_outcomes", "run_directory") if k in settlement}}
                if code:
                    summary["errors"]["settlement"] = "Mature outcomes still lack eligible prices; see archived refresh records"
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                summary["errors"]["settlement"] = str(exc)
        _, assessment = run_json(ROOT, ["-m", "evaluation.review_forward", "--directory", str(directory)], 300)
        summary.update(phase=assessment["phase"], coverage=assessment["coverage"],
                       finished_at=datetime.now(timezone.utc).isoformat())
        write_atomic(directory / "forward-latest.json", json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
        phase = {"collecting": "采集中", "pending_outcomes": "等待到期结果", "terminal": "已结束"}[assessment["phase"]]
        coverage = assessment["coverage"]
        last = datetime.now().astimezone().isoformat(timespec="seconds")
        lines = ["# 美股方向评分前向验证", "", f"最近运行 {last}。当前状态为{phase}。", "",
                 f"计划 120 个美股交易日，每日 6 只股票，共 {coverage['planned_slots']} 个观察位置。",
                 f"已核验 {coverage['verified_captures']} 份报告，已核验 {coverage['verified_20d_outcomes']} 个 20 日结果。",
                 "", "最后入场日为 2027-06-01。最后一个 20 日窗口于 2027-06-29 收盘。一次性评估截止为美东 2027-07-07 16:30。"]
        if summary["errors"]:
            lines.extend(["", "本轮待重试项目", "", *[f"- {k} — {v}" for k, v in summary["errors"].items()]])
        if assessment["phase"] == "terminal":
            lines.extend(["", f"最终判定 {assessment.get('decision')}。详细结果见同目录 forward-final.json。"])
        write_atomic(directory / "forward-status.md", "\n".join(lines) + "\n")
        if assessment["phase"] == "terminal":
            write_atomic(final, json.dumps(assessment, ensure_ascii=False, indent=2) + "\n")
        return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--capture-repo", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = cycle(args.directory, args.capture_repo)
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(2, f"forward cycle: {exc}\n")
    print(json.dumps(result, ensure_ascii=False))
    return int(bool(result.get("errors")))


if __name__ == "__main__":
    raise SystemExit(main())
