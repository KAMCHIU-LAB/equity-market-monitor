"""Replay the fixed four-stock transfer experiment with the original direction-v2 evaluator."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import re
import sys

import pandas as pd

from evaluation import replay_score as replay

NAMES = ("GE", "IBM", "KO", "T")
DATES = ("2013-01-02", "2023-12-29")
BLOCK = "equity_transfer_2013_2023"
HORIZON = 20
REGISTRATION = "fd0ecbb2cb562bd8310f5da3ae6a5619ff77bd6ca07eb791e682002efebbfdac"
SPIN_OFFS = {
    "GE": ("2019-02-26", "2023-01-04", "2024-04-02"),
    "IBM": ("2021-11-04",),
    "KO": (),
    "T": ("2022-04-11",),
}


def checked_inputs(raw):
    folder = Path(__file__).resolve().parent
    protocol = folder / "score_transfer_protocol.md"
    if replay.sha(protocol) != REGISTRATION:
        raise ValueError("Transfer registration fingerprint changed")
    expected = dict(re.findall(r"^\| (\S+) \| ([0-9a-f]{64}) \|$", protocol.read_text(), re.M))
    paths = {f"px_{name}.json.gz": raw / f"px_{name}.json.gz" for name in (*NAMES, "SPY")}
    paths["replay_score.py"] = Path(replay.__file__)
    actual = {name: replay.sha(path) for name, path in paths.items()}
    if actual != expected:
        raise ValueError("Quote archive or base evaluator differs from registration")
    prior = json.loads((folder / "score_replay.json").read_text())
    runtime_hashes = {name: replay.sha(replay.ROOT / name) for name in replay.RUNTIME_FILES}
    if runtime_hashes != prior["runtime_code_sha256"] or prior["score_version"] != "direction-v2":
        raise ValueError("Direction rules differ from the frozen prior replay")
    return actual, runtime_hashes


def score_stock(task):
    # The original evaluator looks up an explicitly registered date interval by name.
    # In a worker this registry is process-local and cannot alter earlier replay blocks.
    replay.BLOCKS[BLOCK] = DATES
    return replay.score_symbol(task)


def label_windows(frame, spins):
    """Assign a single disposition to every signal date before calculating statistics."""
    result = frame.copy()
    sessions = result.index.to_series()
    entry, exit_ = sessions.shift(-1), sessions.shift(-HORIZON)
    crossed = pd.Series(False, index=sessions.index)
    for action in map(pd.Timestamp, spins):
        crossed |= (entry < action) & (exit_ >= action)
    state = pd.Series("called", index=sessions.index)
    state.loc[result["score"].between(40, 59)] = "neutral"
    state.loc[result["r20"].eq(0)] = "flat_outcome"
    state.loc[result["r20"].isna()] = "missing_prices"
    state.loc[crossed] = "spin_off"
    state.loc[exit_.isna()] = "right_censored"
    state.loc[result["score"].isna()] = "quality_rejected"
    result["disposition"] = state
    # replay.metrics takes its denominator from non-missing returns on scored rows.
    result.loc[crossed | exit_.isna(), "r20"] = float("nan")
    return result


def summary(rows):
    stats = replay.metrics(rows, HORIZON)
    calls = rows.loc[rows["disposition"].eq("called")]
    predicted_up, realized_up = calls["score"].ge(60), calls["r20"].gt(0)
    matrix = {p: {a: int((pm & am).sum())
                  for a, am in (("actual_up", realized_up), ("actual_down", ~realized_up))}
              for p, pm in (("called_up", predicted_up), ("called_down", ~predicted_up))}
    if sum(sum(cell.values()) for cell in matrix.values()) != stats["called"]:
        raise ValueError("Confusion matrix did not reconcile with the evaluation denominator")
    returns = rows.dropna(subset=["score", "r20"])
    shares = {}
    for name, mask in (("bullish", returns["score"].ge(60)), ("bearish", returns["score"].lt(40))):
        outcomes = returns.loc[mask, "r20"]
        shares[name] = {"n": len(outcomes), "up_share": float(outcomes.gt(0).mean()) if len(outcomes) else None}
    dispositions = {s: int(rows["disposition"].eq(s).sum()) for s in (
        "quality_rejected", "right_censored", "spin_off", "missing_prices", "flat_outcome", "neutral", "called")}
    if sum(dispositions.values()) != len(rows):
        raise ValueError("Sample dispositions did not reconcile")
    return {"stock_dates": len(rows), "dispositions": dispositions, "confusion_matrix": matrix,
            "score_bands": shares, **stats}


def evaluate(raw, jobs):
    if jobs < 1:
        raise ValueError("jobs must be positive")
    hashes, runtime = checked_inputs(raw)
    calendar, _ = replay.load_quotes(raw / "px_SPY.json.gz", "SPY")
    start, end = map(pd.Timestamp, DATES)
    dates = list(calendar.loc[start:end].index)
    if not dates or dates[0] != start or dates[-1] != end:
        raise ValueError("Missing a registered SPY boundary")
    warmup_dates = calendar.loc[start - pd.DateOffset(months=6):end].index
    for symbol in NAMES:
        history, _ = replay.load_quotes(raw / f"px_{symbol}.json.gz", symbol)
        if not history.loc[warmup_dates[0]:end].index.equals(warmup_dates):
            raise ValueError(f"{symbol}: missing or extra SPY session in sample or warm-up")
    tasks = [(raw / f"px_{symbol}.json.gz", symbol, BLOCK, dates) for symbol in NAMES]
    with ProcessPoolExecutor(max_workers=min(jobs, len(NAMES))) as pool:
        outcomes = list(pool.map(score_stock, tasks))
    if (hashes, runtime) != checked_inputs(raw):
        raise ValueError("Inputs changed during replay")
    by_symbol, parts, checks = {}, [], Counter()
    for symbol, (frame, issues) in zip(NAMES, outcomes):
        labeled = label_windows(frame, SPIN_OFFS[symbol])
        by_symbol[symbol] = summary(labeled)
        parts.append(labeled)
        checks.update(issues)
    pooled = summary(pd.concat(parts))
    upper, lower = (pooled["score_bands"][key]["up_share"] for key in ("bullish", "bearish"))
    criteria = {
        "at_least_60_called_dates": pooled["called_dates"] >= 60,
        "at_least_250_calls": pooled["called"] >= 250,
        "both_directions": min(pooled["up_calls"], pooled["down_calls"]) > 0,
        "positive_lower_paired_bound": bool(pooled["paired_95_interval"] and pooled["paired_95_interval"][0] > 0),
        "high_band_greater_up_share": upper is not None and lower is not None and upper > lower,
    }
    return {"protocol_sha256": REGISTRATION, "evaluator_sha256": replay.sha(Path(__file__)),
            "input_sha256": hashes, "runtime_code_sha256": runtime,
            "libraries": {"python": sys.version.split()[0], "numpy": replay.np.__version__,
                          "pandas": pd.__version__, "scipy": replay.scipy.__version__},
            "score_version": "direction-v2", "scope": "retrospective US technical and price-level transfer",
            "forecast_status": "unvalidated", "dates": list(DATES), "sessions": len(dates),
            "horizon": HORIZON, "by_symbol": by_symbol, "pooled": pooled,
            "quality_error_checks": dict(checks), "criteria": criteria, "transfer_gate_passed": all(criteria.values())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True, help="directory containing the five registered charts")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.raw, args.jobs), sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
