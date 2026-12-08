"""Replay the published direction-score protocol on two local frozen quote archives."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import scipy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from analyzer import full_analysis
from data_validator import validate_all
from indicators import calc_all_indicators
from levels import find_support_resistance
from patterns import detect_all_patterns
from signals import detect_all_signals

OHLCV = ["open", "high", "low", "close", "volume"]
EXTENSION = ("AAPL", "CVX", "JNJ", "MSFT", "PG", "XOM")
BLOCKS = {
    "historical_early": ("2024-01-02", "2025-12-31"),
    "historical_late": ("2026-01-01", "2026-08-27"),
    "date_extension": ("2026-08-28", "2026-12-04"),
}
# Frozen archives store split-adjusted levels. Undo later splits to restore the
# dollar scale actually observable on the signal day, including for price levels.
LEGACY_SPLITS = {
    "WMT": [("2024-02-26", 3)], "NVDA": [("2024-06-10", 10)],
    "NFLX": [("2025-11-17", 10)],
}
HORIZONS = (1, 5, 20)
BANDS = ((0, 19), (20, 39), (40, 59), (60, 79), (80, 100))
RUNTIME_FILES = (
    "analyzer.py", "config.py", "data_validator.py", "equity_asia_sessions.py",
    "index_market_sessions.py", "indicators.py", "levels.py", "patterns.py", "signals.py",
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def iso_session(timestamp, zone):
    return pd.Timestamp(timestamp, unit="s", tz="UTC").tz_convert(zone).date().isoformat()


def load_quotes(path, symbol):
    if path.suffix == ".csv":
        frame = pd.read_csv(path, parse_dates=["date"], index_col="date")[OHLCV]
        splits = LEGACY_SPLITS.get(symbol, [])
    else:
        with gzip.open(path, "rt") as source:
            chart = json.load(source)["chart"]["result"][0]
        if chart["meta"]["symbol"] != symbol:
            raise ValueError(f"Expected {symbol} in {path.name}")
        zone = chart["meta"]["exchangeTimezoneName"]
        dates = pd.to_datetime(chart["timestamp"], unit="s", utc=True).tz_convert(zone)
        frame = pd.DataFrame(chart["indicators"]["quote"][0], index=dates.tz_localize(None).normalize())[OHLCV]
        events = chart.get("events", {}).get("splits", {}).values()
        splits = [(iso_session(event["date"], zone), event["numerator"] / event["denominator"])
                  for event in events]
    if not frame.index.is_unique or not frame.index.is_monotonic_increasing:
        raise ValueError(f"Duplicate or unsorted dates in {path.name}")
    return frame, [(pd.Timestamp(date), ratio) for date, ratio in splits]


def block_quotes(path, symbol, block):
    frame, splits = load_quotes(path, symbol)
    start, end = map(pd.Timestamp, BLOCKS[block])
    # Keep the warm-up strictly before or at the score date.
    history = frame.loc[start - pd.DateOffset(months=6):end]
    return history, history.loc[start:end], splits


def cross_check_sources(archive, extension):
    """Compare overlapping closes without joining the two price feeds."""
    checks = {}
    for symbol in EXTENSION:
        original, _ = load_quotes(archive / "data" / f"{symbol}.csv", symbol)
        later, _ = load_quotes(extension / f"px_{symbol}.json.gz", symbol)
        dates = original.loc["2026-03-01":"2026-08-27"].index
        overlap = later["close"].reindex(dates)
        if overlap.isna().any() or not len(dates):
            raise ValueError(f"Incomplete source overlap for {symbol}")
        relative_difference = (original.loc[dates, "close"] / overlap - 1).abs()
        checks[symbol] = {"sessions": len(dates), "max_relative_close_gap": float(relative_difference.max())}
    return checks


def score_symbol(task):
    path, symbol, block, expected_dates = task
    history, sample, splits = block_quotes(path, symbol, block)
    if list(sample.index) != expected_dates:
        raise ValueError(f"{symbol} has different sessions than SPY for {block}")
    result = pd.DataFrame(index=sample.index)
    scores, issues = [], Counter()
    for day in sample.index:
        window = history.loc[day - pd.DateOffset(months=6):day]
        if len(window) < 60:
            raise ValueError(f"Insufficient warm-up for {symbol} on {day.date()}")
        factor = np.prod([ratio for split_day, ratio in splits if day < split_day], dtype=float)
        if factor != 1:
            window = window.mul([factor] * 4 + [1 / factor], axis="columns")
        as_of = (day + pd.Timedelta(hours=23)).tz_localize("UTC").to_pydatetime()
        quality = validate_all(symbol, window, {"quoteType": "EQUITY"}, as_of=as_of)
        if not quality.can_analyze:
            scores.append(np.nan)
            issues.update({check["name"] for check in quality.checks
                           if not check["passed"] and check["severity"] == "error"})
            continue
        chart = detect_all_patterns(calc_all_indicators(window))
        report = full_analysis(symbol, chart, technical_signals=detect_all_signals(chart),
                               levels_data=find_support_resistance(chart))
        scores.append(report["score"])
    result["score"] = scores
    result["symbol"] = symbol
    result["block"] = block
    # Exit and entry both lie inside the evaluation block. Zero moves remain in bands.
    for horizon in HORIZONS:
        entry = sample["open"].shift(-1)
        exit_price = sample["close"].shift(-horizon)
        valid = np.isfinite(entry) & np.isfinite(exit_price) & entry.gt(0) & exit_price.gt(0)
        result[f"r{horizon}"] = (exit_price / entry - 1).where(valid)
    return result, issues


def paired_interval(dates, called, differences):
    counts = pd.DataFrame({"n": called.astype(int), "diff": differences}, index=dates)
    daily = counts.groupby(level=0, sort=True).sum().to_numpy()
    length = len(daily)
    if length < 20 or not daily[:, 0].any():
        return None
    rng = np.random.default_rng(8311)
    starts = rng.integers(0, length, size=(2000, (length + 19) // 20, 1))
    days = ((starts + np.arange(20)) % length).reshape(2000, -1)[:, :length]
    totals = daily[days].sum(axis=1)
    usable = totals[:, 0] > 0
    return np.quantile(totals[usable, 1] / totals[usable, 0], [0.025, 0.975]).tolist()


def metrics(rows, horizon):
    target = rows[f"r{horizon}"]
    sample = rows.loc[rows["score"].notna() & target.notna() & target.ne(0)]
    up, down = sample["score"].ge(60), sample["score"].lt(40)
    called = up | down
    gains = sample[f"r{horizon}"].gt(0)
    correct = (up & gains) | (down & ~gains)
    delta = (correct.astype(int) - gains.astype(int)).where(called, 0)
    n = int(called.sum())
    return {
        "eligible": len(sample), "eligible_dates": sample.index.nunique(),
        "called": n, "called_dates": sample.index[called].nunique(),
        "up_calls": int(up.sum()), "down_calls": int(down.sum()),
        "coverage": n / len(sample) if len(sample) else None,
        "hit": float(correct[called].mean()) if n else None,
        "always_up_same_rows": float(gains[called].mean()) if n else None,
        "hit_minus_always_up": float(delta.sum() / n) if n else None,
        "paired_95_interval": paired_interval(sample.index, called, delta),
    }


def summarize(rows, issues):
    returns = rows.dropna(subset=["score", "r20"])
    bands = {}
    for low, high in BANDS:
        observed = returns.loc[returns["score"].between(low, high), "r20"]
        bands[f"{low}-{high}"] = {
            "n": len(observed), "up_share": float(observed.gt(0).mean()) if len(observed) else None,
            "mean_price_return": float(observed.mean()) if len(observed) else None,
        }
    picked = rows.dropna(subset=["score", "r1"]).copy()
    bullish = picked["score"].ge(60)
    picked["exposure"] = bullish.astype(float)
    picked["selected"] = picked["r1"].where(bullish, 0)
    daily = picked.groupby(level=0)[["r1", "exposure", "selected"]].mean()
    basket = {
        "sessions": len(daily), "mean_exposure": float(daily["exposure"].mean()),
        "selected_mean_day_return": float(daily["selected"].mean()),
        "same_exposure_universe_mean_day_return": float((daily["r1"] * daily["exposure"]).mean()),
    }
    return {
        "first_signal_date": rows.index.min().date().isoformat(),
        "last_signal_date": rows.index.max().date().isoformat(),
        "symbols": sorted(rows["symbol"].unique().tolist()), "sessions": rows.index.nunique(),
        "stock_dates": len(rows), "quality_rejections": int(rows["score"].isna().sum()),
        "rejection_checks": dict(sorted(issues.items())),
        "horizons": {str(h): metrics(rows, h) for h in HORIZONS},
        "score_bands_20": bands, "matched_exposure_intraday": basket,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path, help="directory with universe.json and data/SYMBOL.csv")
    parser.add_argument("--extension", required=True, type=Path, help="directory with frozen px_SYMBOL.json.gz charts")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    universe = args.archive / "universe.json"
    symbols = [symbol for group in json.loads(universe.read_text())["us"].values() for symbol in group]
    if len(set(symbols)) != len(symbols) or len(symbols) != 30 or not set(EXTENSION).issubset(symbols):
        parser.error("The protocol requires the archived 30-name universe including all six extension names")
    tasks = []
    fingerprints = {"universe.json": sha(universe)}
    for block in BLOCKS:
        extra = block == "date_extension"
        def quote_path(symbol):
            return args.extension / f"px_{symbol}.json.gz" if extra else args.archive / "data" / f"{symbol}.csv"
        ref_path = quote_path("SPY")
        fingerprints[ref_path.name] = sha(ref_path)
        _, reference, _ = block_quotes(ref_path, "SPY", block)
        for symbol in (EXTENSION if extra else symbols):
            path = quote_path(symbol)
            fingerprints[path.name] = sha(path)
            tasks.append((path, symbol, block, list(reference.index)))

    code_hashes = {file: sha(ROOT / file) for file in RUNTIME_FILES}
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        computed = list(pool.map(score_symbol, tasks))
    if code_hashes != {file: sha(ROOT / file) for file in RUNTIME_FILES}:
        raise RuntimeError("Scoring code changed during replay")
    summary = {}
    for block in BLOCKS:
        pairs = [(frame, issues) for frame, issues in computed if frame["block"].iat[0] == block]
        summary[block] = summarize(pd.concat([p[0] for p in pairs]), sum((p[1] for p in pairs), Counter()))
    extension = summary["date_extension"]
    primary = extension["horizons"]["20"]
    bins = extension["score_bands_20"]
    def up_share(keys):
        size = sum(bins[k]["n"] for k in keys)
        return sum((bins[k]["up_share"] or 0) * bins[k]["n"] for k in keys) / size if size else None
    high, low = up_share(["60-79", "80-100"]), up_share(["0-19", "20-39"])
    criteria = {
        "at_least_60_called_dates": primary["called_dates"] >= 60,
        "at_least_250_calls": primary["called"] >= 250,
        "both_directions": min(primary["up_calls"], primary["down_calls"]) > 0,
        "positive_lower_paired_bound": bool(primary["paired_95_interval"] and primary["paired_95_interval"][0] > 0),
        "high_band_greater_up_share": high is not None and low is not None and high > low,
    }
    result = {
        "score_version": "direction-v2", "protocol_sha256": sha(Path(__file__).with_name("protocol.md")),
        "evaluator_sha256": sha(Path(__file__)), "runtime_code_sha256": code_hashes,
        "libraries": {"python": sys.version.split()[0], "numpy": np.__version__, "pandas": pd.__version__,
                      "scipy": scipy.__version__},
        "input_sha256": dict(sorted(fingerprints.items())),
        "overlapping_source_closes": cross_check_sources(args.archive, args.extension), "blocks": summary,
        "direction_forecast": {"scope": "US, technical signals and support/resistance only",
                               "criteria": criteria, "gate_passed": all(criteria.values())},
    }
    print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
