"""Evaluate frozen score-band probabilities in two periods on the same six held-out equities.

Run from the evaluation checkout:
    python -m evaluation.probability_validation --raw DIR --jobs 4

If the current scorer has drifted, use --scorer-root DIR pointing to a
historical checkout with the recorded direction-v2 sources (public
revision 7e08b0a contains the frozen files). Verification uses
file content, so any revision with the same sources is accepted.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import multiprocessing
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import scipy

ROOT = Path(__file__).resolve().parents[1]
TRAIN = ("GE", "IBM", "KO", "T")
HOLDOUT = ("AAPL", "CVX", "JNJ", "MSFT", "PG", "XOM")
PERIODS = {
    "train": ("2013-01-02", "2020-12-31"),
    "2021–23": ("2021-01-04", "2023-12-29"),
    "2024–26": ("2024-01-02", "2026-12-04"),
}
BANDS = ("<40", "40–59", ">=60")
HORIZON = 20
PRIOR_STRENGTH = 50
TRAILING_COUNT = 252
BLOCK_LENGTH, DRAWS, SEED = 20, 2000, 8311
STATES = ("eligible", "quality_rejected", "right_censored", "spin_off", "missing_prices", "flat_outcome")
SPIN_OFFS = {
    # Frozen transfer exclusions. The scorer keeps its normal indicator warm-up.
    "GE": ("2019-02-26", "2023-01-04", "2024-04-02"),
    "IBM": ("2021-11-04",),
    "T": ("2022-04-11",),
    # Conservative exclusion at completion of the voluntary Kenvue exchange.
    # https://www.sec.gov/Archives/edgar/data/200406/000020040623000086/jnj-20230823.htm
    "JNJ": ("2023-08-23",),
}
# Ten-stock volatility archive, corroborated by score_transfer_protocol.md
# and the gzip entries in score_replay.json.
QUOTE_HASHES = {
    "px_AAPL.json.gz": "73396e223f732a16c7ec565da2e2baa05551e9ffef7dd92e2c2d830dde43386c",
    "px_CVX.json.gz": "8b979fe4884ba37c9941a464bd156a880ada4eb1b530cda1cf94bf2fccdb04ee",
    "px_GE.json.gz": "3a7c92927976a33c8e02b84a46d9fecac2c6b812456e7b2a667bd397b1dcc4de",
    "px_IBM.json.gz": "2b8e5fb6fe5c027db001c0fde36d0f9f09882ef678c90f37e6ee5942f80f3ecc",
    "px_JNJ.json.gz": "5e9cc8f9f893c047d1865f3f567eb7d2ce149f27748abf0ba10b2dc48cc2c767",
    "px_KO.json.gz": "7e16ee9e7ec2015e96e4a897ac94ef58f981996bcaccb330b14e8ec406b575a8",
    "px_MSFT.json.gz": "46294d76ec4a11d4220d8a32cd68e68bcf59c64b3b5a25f6b5b94127b665729a",
    "px_PG.json.gz": "124e6db62236c9198885b087b828e30e2b665c1dac9e05887ffd2987a193bbeb",
    "px_SPY.json.gz": "f0550b5460da9956ce9316d3447cdaf9d63fff481f3d7519f7cf3f3c31f67cac",
    "px_T.json.gz": "413ca3ffeca69735b1b925103363fe340c6be5a44331bbf373d2b65c8591b354",
    "px_XOM.json.gz": "17323ffbd7d142f876073f2a87ccab708a0c136ecd3332a139d1acb2a5427541",
}
# score_replay.json fingerprints, in import dependency order.
SCORER_HASHES = {
    "config.py": "ec61e9108accc5780bc9d219edd5c426b9362b60d703da2169f37d4633eb14e4",
    "equity_asia_sessions.py": "48d43e1dc6da1c809219c08d5da372846a95fb1add474c692aa9a6b24ac36595",
    "index_market_sessions.py": "075f34e8a06fc9bd49ccd62cf1f0c4c886c15af18ff4d78e624bd2ae0b7badbe",
    "indicators.py": "a9d78afab1c9cd530ebb124a57d0fbe189cea64a62d31c71fac3b2a5b838852c",
    "analyzer.py": "b57ad7225bb94bcc1deaaef24ec057f80e189e77e147d36803e6149afc8e67be",
    "data_validator.py": "c2135c1ac377e155d4f23b653032d6d673fb38b771a91926296d3ce417d7c3ba",
    "levels.py": "75484c3e5dcbd917f1b9cfdb4418382362bbf8163e337c503aa685d6d825840c",
    "patterns.py": "004f585522341322cd136543c448a70503013bcaa52763b57aae17a7c311d807",
    "signals.py": "430e2e3bb1adc3688f9b228b6af07b5cf68a81c13f8a0952421b60a71e8cb921",
    "evaluation/replay_score.py": "4a816eb291f4a569505eb78aaf45b5e5c363d6d23a06f33b3e9812d457c94edb",
}
_REPLAY = None


def verified_bytes(path, expected):
    payload = path.read_bytes()
    if sha256(payload).hexdigest() != expected:
        raise ValueError(f"{path} differs from the frozen SHA-256")
    return payload


def check_inputs(raw, scorer_root):
    for root, expected in ((raw, QUOTE_HASHES), (scorer_root, SCORER_HASHES)):
        for relative, digest in expected.items():
            verified_bytes(root / relative, digest)


def initialize_scorer(root):
    """Load exactly the verified source bytes in a fresh worker."""
    global _REPLAY
    for relative, digest in SCORER_HASHES.items():
        path = root / relative
        name = "_frozen_replay_score" if path.stem == "replay_score" else path.stem
        if name in sys.modules:
            raise RuntimeError(f"Scorer worker already loaded {name}")
        source = verified_bytes(path, digest)
        spec = spec_from_file_location(name, path)
        module = module_from_spec(spec)
        sys.modules[name] = module
        exec(compile(source, str(path), "exec", dont_inherit=True), module.__dict__)
    _REPLAY = sys.modules["_frozen_replay_score"]
    _REPLAY.BLOCKS.update(PERIODS)


def quote_path(raw, symbol):
    return raw / f"px_{symbol}.json.gz"


def reference_calendar(raw):
    quotes, _ = _REPLAY.load_quotes(quote_path(raw, "SPY"), "SPY")
    for start, end in PERIODS.values():
        if start not in quotes.index or end not in quotes.index:
            raise ValueError(f"SPY archive is missing a boundary for {start} through {end}")
    start = pd.Timestamp(PERIODS["train"][0]) - pd.DateOffset(months=6)
    return quotes.loc[start:PERIODS["2024–26"][1]].index


def price_outcomes(prices, spins):
    """Build price-only outcomes on a single period's full session axis."""
    sessions = prices.index.to_series()
    entry, exit_ = sessions.shift(-1), sessions.shift(-HORIZON)
    entry_price, exit_price = prices["open"].shift(-1), prices["close"].shift(-HORIZON)
    priced = np.isfinite(entry_price) & np.isfinite(exit_price) & entry_price.gt(0) & exit_price.gt(0)
    returns = (exit_price / entry_price - 1).where(priced)
    crossed = pd.Series(False, index=prices.index)
    for action in map(pd.Timestamp, spins):
        crossed |= (entry < action) & (exit_ >= action)
    state = pd.Series("eligible", index=prices.index)
    state.loc[returns.eq(0)] = "flat_outcome"
    state.loc[~np.isfinite(returns)] = "missing_prices"
    state.loc[crossed] = "spin_off"
    state.loc[exit_.isna()] = "right_censored"
    return pd.DataFrame({"exit": exit_, "state": state,
                         "up": returns.gt(0).astype(float).where(state.eq("eligible"))})


def trailing_up_rate(outcomes, signal_dates):
    """Use the latest 252 valid outcomes maturing through each signal close."""
    matured = outcomes.dropna(subset=["up"]).set_index("exit")["up"].sort_index()
    return matured.rolling(TRAILING_COUNT).mean().reindex(signal_dates, method="ffill")


def score_bands(scores):
    return pd.cut(scores, bins=[0, 40, 60, 101], right=False, labels=BANDS)


def score_stock(task):
    raw, calendar, symbol = task
    path = quote_path(raw, symbol)
    quotes, splits = _REPLAY.load_quotes(path, symbol)
    last = PERIODS["train"][1] if symbol in TRAIN else PERIODS["2024–26"][1]
    if not quotes.loc[calendar[0]:last].index.equals(calendar[calendar <= pd.Timestamp(last)]):
        raise ValueError(f"{symbol} has missing or extra SPY sessions in its sample or warm-up")
    # Baseline labels have no score requirement. Each period is sliced before
    # the forward shifts, including the pre-holdout price-only warm-up.
    periods = ("train",) if symbol in TRAIN else tuple(PERIODS)
    outcomes = {period: price_outcomes(quotes.loc[slice(*PERIODS[period])], SPIN_OFFS.get(symbol, ()))
                for period in periods}
    history = price_outcomes(quotes.loc[:last], SPIN_OFFS.get(symbol, ())) if symbol in HOLDOUT else None
    scored, checks = {}, {}
    for period in (("train",) if symbol in TRAIN else periods[1:]):
        frame = outcomes[period].copy()
        dates = calendar[(calendar >= pd.Timestamp(PERIODS[period][0]))
                         & (calendar <= pd.Timestamp(PERIODS[period][1]))]
        replayed, issues = _REPLAY.score_symbol((path, symbol, period, list(dates)))
        frame["band"] = score_bands(replayed["score"])
        if (replayed["score"].notna() & frame["band"].isna()).any():
            raise ValueError(f"{symbol} has an out-of-range score in {period}")
        frame.loc[frame["band"].isna(), "state"] = "quality_rejected"
        frame["symbol"] = symbol
        if symbol in HOLDOUT:
            frame["trailing"] = trailing_up_rate(history, frame.index)
        scored[period], checks[period] = frame, dict(sorted(issues.items()))
    return symbol, scored, checks, [(day.date().isoformat(), ratio) for day, ratio in sorted(splits)]


def fit_calibration(rows):
    """Freeze the three Beta posterior means using eligible training rows."""
    start, end = map(pd.Timestamp, PERIODS["train"])
    if not rows["symbol"].isin(TRAIN).all():
        raise ValueError("Only training equities may fit the calibration")
    if (not ((rows.index >= start) & (rows.index <= end)).all()
            or not (rows["exit"].between(start, end) & rows["exit"].gt(rows.index)).all()):
        raise ValueError("Calibration requires signals and exits in the training period")
    rate = float(rows["up"].mean())
    if not 0 < rate < 1:
        raise ValueError("A proper empirical Beta prior requires both training outcome directions")
    fitted = {}
    for band in BANDS:
        up = rows.loc[rows["band"].eq(band), "up"]
        positives = int(up.sum())
        fitted[band] = {
            "n": len(up),
            "up": positives,
            "observed_up_share": positives / len(up) if len(up) else None,
            "probability": (positives + PRIOR_STRENGTH * rate) / (len(up) + PRIOR_STRENGTH),
        }
    return rate, fitted


def counts(rows, paired):
    paired_count = int(paired.sum())
    states = {state: int(rows["state"].eq(state).sum()) for state in STATES}
    eligible = states["eligible"]
    return {
        "stock_dates": len(rows),
        "dispositions": states,
        "scored": int(rows["band"].notna().sum()),
        "paired": paired_count,
        "scored_outcomes_without_trailing": eligible - paired_count,
        "outcome_coverage": eligible / len(rows) if len(rows) else None,
        "paired_coverage": paired_count / len(rows) if len(rows) else None,
        "paired_coverage_of_eligible": paired_count / eligible if eligible else None,
    }


def paired_intervals(gains, calendar):
    """Use identical circular date-block draws for both paired comparisons."""
    daily = gains.assign(paired=1).groupby(level=0).sum().reindex(calendar, fill_value=0)
    if len(daily) < BLOCK_LENGTH or not len(gains):
        return {name: None for name in gains}
    length = len(daily)
    rng = np.random.default_rng(SEED)
    starts = rng.integers(0, length, size=(DRAWS, (length + BLOCK_LENGTH - 1) // BLOCK_LENGTH, 1))
    days = ((starts + np.arange(BLOCK_LENGTH)) % length).reshape(DRAWS, -1)[:, :length]
    totals = daily.to_numpy()[days].sum(axis=1)
    usable = totals[:, -1] > 0
    if not usable.any():
        return {name: None for name in gains}
    limits = np.quantile(totals[usable, :-1] / totals[usable, -1, None], [.025, .975], axis=0)
    return dict(zip(gains, limits.T.tolist()))


def holdout_summary(by_symbol, calendar, training_rate, fitted):
    rows = pd.concat(by_symbol.values())
    eligible = rows["state"].eq("eligible")
    paired = eligible & rows["trailing"].notna()
    probabilities = {band: stats["probability"] for band, stats in fitted.items()}
    sample = rows.loc[paired]
    up = sample["up"]
    candidate_loss = (sample["band"].map(probabilities).astype(float) - up) ** 2
    baseline_losses = {
        "constant_training": (training_rate - up) ** 2,
        "trailing_same_stock": (sample["trailing"] - up) ** 2,
    }
    gains = pd.DataFrame({name: loss - candidate_loss for name, loss in baseline_losses.items()})
    intervals = paired_intervals(gains, calendar)
    bands = {}
    for band, probability in probabilities.items():
        selected = rows["band"].eq(band)
        observed = rows.loc[eligible & selected, "up"]
        bands[band] = {"probability": probability, "eligible_n": len(observed),
                       "paired_n": int((paired & selected).sum()),
                       "observed_up_share": float(observed.mean()) if len(observed) else None}
    return {
        "sessions": len(calendar),
        "paired_dates": sample.index.nunique(),
        "counts": counts(rows, paired),
        "by_symbol": {symbol: counts(frame, frame["state"].eq("eligible") & frame["trailing"].notna())
                      for symbol, frame in by_symbol.items()},
        "bands": bands,
        "brier": {"calibrated": float(candidate_loss.mean()) if len(sample) else None,
                  **{name: {"loss": float(loss.mean()) if len(sample) else None,
                            "gain": float(gains[name].mean()) if len(sample) else None,
                            "paired_95_interval": intervals[name]}
                     for name, loss in baseline_losses.items()}},
    }


def evaluate(raw, jobs=4, scorer_root=ROOT):
    if jobs < 1:
        raise ValueError("jobs must be positive")
    raw, scorer_root = Path(raw).resolve(), Path(scorer_root).resolve()
    check_inputs(raw, scorer_root)
    training = {}
    by_period = {period: {} for period in PERIODS if period != "train"}
    quality_checks, splits = {}, {}
    with ProcessPoolExecutor(max_workers=min(jobs, len(TRAIN) + len(HOLDOUT)),
                             mp_context=multiprocessing.get_context("spawn"),
                             initializer=initialize_scorer, initargs=(scorer_root,)) as pool:
        calendar = pool.submit(reference_calendar, raw).result()
        for symbol, frames, checks, events in pool.map(score_stock, [(raw, calendar, name) for name in TRAIN]):
            training[symbol] = frames["train"]
            quality_checks[symbol], splits[symbol] = checks, events
        train_rows = pd.concat(training.values())
        training_rate, fitted = fit_calibration(train_rows.loc[train_rows["state"].eq("eligible")])

        for symbol, frames, checks, events in pool.map(score_stock, [(raw, calendar, name) for name in HOLDOUT]):
            for period, frame in frames.items():
                by_period[period][symbol] = frame
            quality_checks[symbol], splits[symbol] = checks, events
    check_inputs(raw, scorer_root)
    holdouts, gate = {}, {}
    for period, panel in by_period.items():
        start, end = map(pd.Timestamp, PERIODS[period])
        report = holdout_summary(panel, calendar[(calendar >= start) & (calendar <= end)], training_rate, fitted)
        holdouts[period] = report
        gate[period] = {}
        for name in ("constant_training", "trailing_same_stock"):
            interval = report["brier"][name]["paired_95_interval"]
            gate[period][name] = interval is not None and interval[0] > 0
    return {
        "score_version": "direction-v2",
        "protocol_sha256": sha256((ROOT / "evaluation/probability_validation_protocol.md").read_bytes()).hexdigest(),
        "evaluator_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "input_sha256": QUOTE_HASHES,
        "scorer_sha256": SCORER_HASHES,
        "libraries": {"python": sys.version.split()[0], "numpy": np.__version__,
                      "pandas": pd.__version__, "scipy": scipy.__version__},
        "periods": PERIODS,
        "weekday_closures": {
            period: pd.bdate_range(start, end).difference(calendar).strftime("%Y-%m-%d").tolist()
            for period, (start, end) in PERIODS.items()
        },
        "horizon_sessions": HORIZON,
        "target": "From next session open to twentieth session close, excluding flat and listed separation windows",
        "price_basis": "Archived split-adjusted Yahoo quote OHLC, excluding ordinary cash dividends",
        "splits_in_archive": splits,
        "separation_exclusions": SPIN_OFFS,
        "trailing_baseline": {
            "count": TRAILING_COUNT,
            "warmup": "All available earlier sessions in the stock archive",
            "policy": ("Continuous price history on the same stock, with exit on or before the signal close. "
                       "Previously matured windows may span calendar periods. Require all 252 outcomes."),
        },
        "bootstrap": {"date_block_sessions": BLOCK_LENGTH, "draws": DRAWS, "seed": SEED,
                      "policy": "Circular paired date blocks on each holdout's full SPY session axis"},
        "training": {
            "prior_strength": PRIOR_STRENGTH,
            "overall_up_share": training_rate,
            "bands": fitted,
            "by_symbol": {symbol: {state: int(frame["state"].eq(state).sum()) for state in STATES}
                          for symbol, frame in training.items()},
        },
        "holdouts": holdouts,
        "quality_rejection_checks": quality_checks,
        "positive_bounds": gate,
        "research_gate_passed": all(flag for period in gate.values() for flag in period.values()),
        "scope": ("Retrospective US large-cap price directions. Archived price revisions, surviving-name selection "
                  "and prior research on this universe can limit transfer. Intervals are conditional on the fixed "
                  "calibration and approximate under dependence beyond 20 sessions. Research only."),
        "live_forecast_status": "unvalidated",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--raw", type=Path, required=True, help="directory containing the 11 frozen px_*.json.gz files")
    parser.add_argument("--jobs", type=int, default=4, help="scorer worker processes (default: 4)")
    parser.add_argument("--scorer-root", type=Path, default=ROOT, help="checkout with the recorded direction-v2 sources")
    args = parser.parse_args()
    try:
        result = evaluate(args.raw, args.jobs, args.scorer_root)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
