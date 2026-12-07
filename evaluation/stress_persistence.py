"""Evaluate the frozen watchlist downside-ranking persistence protocol."""

import argparse
from datetime import datetime, time
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from evaluation import volatility_check
from evaluation.volatility_check import SYMBOLS, chart_frame, sha
from index_market_sessions import CALENDAR_START, EASTERN, published_sessions


ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = ROOT / "evaluation/investment_use_protocol.md"
FROZEN_PROTOCOL_SHA = "80ffcc4adbf450b4c180a50abda1c19ea4946e85efb3ea1d02d8bd2f25c263b8"
START, END = pd.Timestamp("2013-01-01"), pd.Timestamp("2026-12-04")
HALF = 120
EVENT_COUNT = 5
BOOTSTRAP_DRAWS, SEED = 10_000, 8311
BENCHMARK = "SPY"
PREDICTORS = ("five_day", "beta", "volatility")


def date_string(day):
    return day.date().isoformat()


def load_returns(paths):
    spy = chart_frame(paths[BENCHMARK], BENCHMARK).close.loc[:END]
    start = spy.index.searchsorted(START)
    if not 0 < start < len(spy) or spy.index[-1] != END:
        raise ValueError("SPY must contain the starting prior close and the registered final session")
    spy = spy.iloc[start - 1:]
    sessions = spy.index
    expected = pd.DatetimeIndex(list(published_sessions(
        CALENDAR_START, datetime.combine(END.date(), time.max, EASTERN)
    )))
    if not sessions[sessions >= expected[0]].equals(expected):
        raise ValueError("SPY dates disagree with the checked US calendar in 2026")
    prices = {BENCHMARK: spy}
    for symbol in SYMBOLS:
        close = chart_frame(paths[symbol], symbol).close.loc[sessions[0]:END]
        extra = close.index.difference(sessions)
        if not extra.empty:
            raise ValueError(f"{symbol} has dates absent from SPY: {extra.strftime('%Y-%m-%d').tolist()}")
        prices[symbol] = close.reindex(sessions)

    # Preserve missing sessions so a missing close invalidates both returns that use it.
    closes = pd.DataFrame(prices, index=sessions)
    closes = closes.where(np.isfinite(closes) & closes.gt(0))
    returns = closes.pct_change(fill_method=None).iloc[1:]
    return returns.where(np.isfinite(returns)), date_string(sessions[0])


def market_events(half):
    spy = half[BENCHMARK]
    if spy.isna().any():
        return spy.iloc[:0]
    # The index is ordered by date. nsmallest keeps the earliest date on a tie.
    return spy[spy.lt(0)].nsmallest(EVENT_COUNT, keep="first")


def window_details(half, events):
    return {
        "start": date_string(half.index[0]),
        "end": date_string(half.index[-1]),
        "return_count": len(half),
        "events": [{"date": date_string(day), "spy_return": spy_return,
                    "stock_returns": {s: None if pd.isna(half.at[day, s]) else float(half.at[day, s])
                                      for s in SYMBOLS}}
                   for day, spy_return in events.items()],
    }


def missing_dates(returns):
    return {s: returns.index[returns[s].isna()].strftime("%Y-%m-%d").tolist()
            for s in returns if returns[s].isna().any()}


def excess_loss(half, events):
    return half.loc[events.index, list(SYMBOLS)].rsub(events, axis="index").mean()


def training_scores(train, events):
    stocks = train[list(SYMBOLS)]
    market = train[BENCHMARK]
    return pd.DataFrame({
        "five_day": excess_loss(train, events),
        "beta": stocks.apply(lambda stock: stock.cov(market)) / market.var(),
        "volatility": stocks.std(ddof=1),
    })


def evaluate_block(number, train, test):
    train_events, test_events = market_events(train), market_events(test)
    missing = {"training": missing_dates(train),
               "test_market": missing_dates(test[[BENCHMARK]]),
               "test_events": missing_dates(test.loc[test_events.index, list(SYMBOLS)])}
    reasons = []
    if any(missing.values()):
        reasons.append("missing_required_returns")
    for label, events, missing_market in (("training", train_events, missing["training"]),
                                          ("test", test_events, missing["test_market"])):
        if BENCHMARK not in missing_market and len(events) < EVENT_COUNT:
            reasons.append(f"insufficient_{label}_negative_market_days")
    block = {"block": number, "training": window_details(train, train_events),
             "test": window_details(test, test_events), "missing_returns": missing,
             "exclusion_reasons": reasons}
    if reasons:
        return block

    scores = training_scores(train, train_events)
    scores["realized_loss"] = excess_loss(test, test_events)
    ranks = scores.rank(method="average")
    undefined = list(scores.columns[(ranks.nunique() < 2) | ~np.isfinite(scores).all()])
    if undefined:
        reasons.append("undefined_ranks")
        block["undefined_rank_metrics"] = undefined
        return block
    correlations = ranks.corr()["realized_loss"]
    block.update(scores=scores.to_dict(orient="index"), ranks=ranks.to_dict(orient="index"),
                 spearman={name: float(correlations[name]) for name in PREDICTORS})
    return block


def summarize(returns):
    pair_size = HALF * 2
    complete, remainder = divmod(len(returns), pair_size)
    blocks = []
    for n in range(complete):
        offset = n * pair_size
        train = returns.iloc[offset:offset + HALF]
        test = returns.iloc[offset + HALF:offset + pair_size]
        blocks.append(evaluate_block(n + 1, train, test))
    excluded = [block["block"] for block in blocks if block["exclusion_reasons"]]
    missing = [block["block"] for block in blocks if any(block["missing_returns"].values())]
    eligible = pd.DataFrame([block["spearman"] for block in blocks if not block["exclusion_reasons"]],
                            columns=PREDICTORS)
    count = len(eligible)
    coverage = count / complete if complete else 0.0
    means = {name: float(eligible[name].mean()) if count else None for name in PREDICTORS}
    differences = {}
    if count:
        draws = np.random.default_rng(SEED).integers(count, size=(BOOTSTRAP_DRAWS, count))
    for comparator in ("beta", "volatility"):
        if count:
            paired = (eligible.five_day - eligible[comparator]).to_numpy()
            interval = np.quantile(paired[draws].mean(axis=1), [0.025, 0.975]).tolist()
            differences[comparator] = {"mean_difference": float(paired.mean()), "paired_95_interval": interval}
        else:
            differences[comparator] = {"mean_difference": None, "paired_95_interval": None}

    primary = differences["beta"]
    thresholds = {"evaluable_blocks_gte": 12, "coverage_gte": 0.90,
                  "primary_difference_gte": 0.05, "primary_ci_lower_gt": 0.0}
    checks = {"evaluable_blocks": count >= thresholds["evaluable_blocks_gte"],
              "coverage": coverage >= thresholds["coverage_gte"],
              "primary_difference": count > 0 and primary["mean_difference"] >= thresholds["primary_difference_gte"],
              "primary_ci_lower": count > 0 and primary["paired_95_interval"][0] > thresholds["primary_ci_lower_gt"]}
    return {
        "first_return": date_string(returns.index[0]), "last_return": date_string(returns.index[-1]),
        "return_count": len(returns), "complete_pairs": complete, "evaluable_pairs": count,
        "discarded_tail": {"return_count": remainder,
                           "start": date_string(returns.index[complete * pair_size]) if remainder else None,
                           "end": date_string(returns.index[-1]) if remainder else None},
        "coverage": coverage, "excluded_blocks": excluded, "missing_blocks": missing,
        "missing_block_share": len(missing) / complete if complete else 0.0,
        "mean_spearman": means, "five_day_minus_comparators": differences,
        "bootstrap": {"method": "paired whole-block percentile", "draws": BOOTSTRAP_DRAWS, "seed": SEED},
        "thresholds": thresholds, "gate_checks": checks, "persistence_gate_passed": all(checks.values()),
        "blocks": blocks,
    }


def evaluate(archive):
    paths = {s: archive / f"px_{s}.json.gz" for s in (BENCHMARK, *SYMBOLS)}
    code_paths = (Path(__file__).resolve(), Path(volatility_check.__file__).resolve(),
                  ROOT / "index_market_sessions.py")

    def fingerprints():
        protocol = sha(PROTOCOL)
        if protocol != FROZEN_PROTOCOL_SHA:
            raise ValueError(f"Frozen protocol SHA mismatch: {protocol}")
        return {"protocol_sha256": protocol,
                "archive_sha256": {path.name: sha(path) for path in paths.values()},
                "code_sha256": {str(path.relative_to(ROOT)): sha(path) for path in code_paths}}

    hashes = fingerprints()
    returns, baseline_date = load_returns(paths)
    result = summarize(returns)
    if hashes != fingerprints():
        raise ValueError("Evaluation code or archive changed during the run")
    return {**hashes, "versions": {"python": sys.version.split()[0], "numpy": np.__version__,
                                   "pandas": pd.__version__},
            "symbols": list(SYMBOLS), "benchmark": BENCHMARK, "prior_close_date": baseline_date,
            "return_basis": "Simple returns from adjacent SPY sessions using Yahoo adjusted closes",
            "scope": "Retrospective sample of ten September 2011 SPY holdings. Event returns describe those dates. "
                     "The sample cannot establish ranking skill in today's holdings or other markets.", **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True, help="directory containing the frozen px_SYMBOL.json.gz charts")
    args = parser.parse_args()
    print(json.dumps(evaluate(args.archive), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
