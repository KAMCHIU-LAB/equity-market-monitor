"""Evaluate the frozen twenty-session volatility protocol against archived Yahoo charts."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, time, timezone
import gzip
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from data_validator import validate_all
from evaluation.replay_score import paired_interval
from stock_risk import annualized_rms, volatility_snapshot

SYMBOLS = ("AAPL", "CVX", "GE", "IBM", "JNJ", "KO", "MSFT", "PG", "T", "XOM")
PERIODS = {"early": ("2013-01-02", "2023-12-29"), "recent": ("2024-01-02", "2026-12-04")}
ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = Path(__file__).with_name("volatility_protocol.md")
FROZEN_PROTOCOL_SHA = "dda839fff89654a74f823e3e269b06cea428caa0f411c4c18d898c3f5341edec"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def chart_frame(path, symbol):
    with gzip.open(path, "rt") as file:
        chart = json.load(file)["chart"]["result"][0]
    meta = chart["meta"]
    if (meta["symbol"], meta["currency"], meta["exchangeTimezoneName"]) != (symbol, "USD", "America/New_York"):
        raise ValueError(f"Unexpected chart metadata for {symbol}")
    dates = pd.to_datetime(chart["timestamp"], unit="s", utc=True).tz_convert(meta["exchangeTimezoneName"])
    dates = dates.tz_localize(None).normalize()
    if not dates.is_unique or not dates.is_monotonic_increasing:
        raise ValueError(f"Duplicate or unordered archive dates for {symbol}")
    indicators = chart["indicators"]
    frame = pd.DataFrame(indicators["quote"][0], index=dates, dtype=float)
    adjusted = pd.Series(indicators["adjclose"][0]["adjclose"], index=dates, dtype=float)
    factor = adjusted / frame["close"].where(frame["close"] > 0)
    frame[["open", "high", "low"]] = frame[["open", "high", "low"]].mul(factor, axis=0)
    frame["close"] = adjusted
    return frame[["open", "high", "low", "close", "volume"]]


def run_symbol(task):
    archive, symbol, sessions = task
    frame = chart_frame(archive / f"px_{symbol}.json.gz", symbol)
    if not frame.index.difference(sessions).empty:
        raise ValueError(f"{symbol} includes dates absent from SPY")
    frame = frame.reindex(sessions)
    prices = frame.close.to_numpy()
    result = {}
    for label, (first, last) in PERIODS.items():
        positions = np.flatnonzero((sessions >= first) & (sessions <= last))
        excluded = Counter()
        rows = []
        for i in positions:
            day = sessions[i]
            if i + 20 > positions[-1]:
                excluded["horizon_crosses_block"] += 1
                continue
            if i < 252:
                excluded["insufficient_warmup"] += 1
                continue
            baseline = annualized_rms(prices[i - 252:i + 1])
            if baseline is None:
                excluded["past_close_missing"] += 1
                continue
            past = frame.loc[day - pd.DateOffset(months=6):day]
            quality = validate_all(symbol, past, {"quoteType": "EQUITY"},
                                   as_of=datetime.combine(day.date(), time(23), timezone.utc))
            if not quality.can_analyze:
                excluded["signal_quality_rejected"] += 1
                continue
            estimate = volatility_snapshot(past, expected_sessions=sessions)
            if estimate is None:
                raise ValueError(f"Eligible window disagrees with risk entry point: {symbol} {day.date()}")
            actual = annualized_rms(prices[i:i + 21])
            if actual is None:
                excluded["future_close_missing"] += 1
                continue
            rows.append((day, abs(estimate - actual), abs(baseline - actual)))
        result[label] = (pd.DataFrame(rows, columns=["date", "short_error", "long_error"]), dict(excluded))
    return symbol, result


def summarize(records, sessions, label):
    names, excluded = {}, Counter()
    frames = []
    for symbol, periods in records:
        data, missing = periods[label]
        candidate, baseline = data[["short_error", "long_error"]].mean()
        names[symbol] = {"observations": len(data), "candidate_mae_pp": candidate, "baseline_mae_pp": baseline,
                         "difference_pp": candidate - baseline, "excluded": missing}
        excluded.update(missing)
        frames.append(data)
    all_rows = pd.concat(frames, ignore_index=True).set_index("date")
    start, end = PERIODS[label]
    all_dates = sessions[(sessions >= start) & (sessions <= end)]
    origins = all_dates[:-20]
    n = len(all_rows)
    if n == 0 or n + sum(excluded.values()) != len(all_dates) * len(SYMBOLS):
        raise ValueError("No pairs or incomplete accounting for stock/sessions")
    daily = all_rows.groupby(level=0).sum().reindex(origins, fill_value=0)
    counts = all_rows.groupby(level=0).size().reindex(origins, fill_value=0)
    difference = all_rows.short_error.mean() - all_rows.long_error.mean()
    interval = paired_interval(origins, counts, daily.short_error - daily.long_error)
    return {"start": start, "end": end, "paired_stock_origins": n, "paired_dates": all_rows.index.nunique(),
            "first_paired_origin": str(all_rows.index.min().date()), "last_paired_origin": str(all_rows.index.max().date()),
            "candidate_mae_pp": all_rows.short_error.mean(), "baseline_mae_pp": all_rows.long_error.mean(),
            "difference_pp": difference, "paired_95_interval_pp": interval, "excluded": dict(excluded), "by_symbol": names}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="directory containing the frozen px_SYMBOL.json.gz charts")
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args()
    if args.jobs < 1 or sha(PROTOCOL) != FROZEN_PROTOCOL_SHA:
        parser.error("positive worker count and frozen protocol required")
    paths = [args.archive / f"px_{s}.json.gz" for s in (*SYMBOLS, "SPY")]
    inputs = {p.name: sha(p) for p in paths}
    files = [Path(__file__), ROOT / "stock_risk.py", ROOT / "data_validator.py",
             ROOT / "index_market_sessions.py", ROOT / "equity_asia_sessions.py", ROOT / "evaluation/replay_score.py"]
    code = {str(p.relative_to(ROOT)): sha(p) for p in files}
    sessions = chart_frame(paths[-1], "SPY").index
    tasks = [(args.archive, symbol, sessions) for symbol in SYMBOLS]
    with ProcessPoolExecutor(max_workers=min(args.jobs, len(tasks))) as pool:
        records = list(pool.map(run_symbol, tasks))
    if inputs != {p.name: sha(p) for p in paths} or code != {str(p.relative_to(ROOT)): sha(p) for p in files}:
        raise RuntimeError("Evaluation code or archive changed during run")
    blocks = {label: summarize(records, sessions, label) for label in PERIODS}
    passed = all(v["difference_pp"] < 0 for v in blocks.values()) and blocks["recent"]["paired_95_interval_pp"][1] < 0
    output = {"protocol_sha256": FROZEN_PROTOCOL_SHA, "archive_sha256": inputs, "code_sha256": code,
              "versions": {"numpy": np.__version__, "pandas": pd.__version__}, "blocks": blocks,
              "historical_trial_criterion_passed": bool(passed),
              "scope": "Two retrospective periods on ten fixed US equities; twenty-session adjusted-return volatility."}
    print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
