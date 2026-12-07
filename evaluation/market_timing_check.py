"""Run the frozen market-timing protocol against archived Yahoo daily charts."""

import argparse
from collections import Counter
from dataclasses import dataclass
import gzip
import hashlib
import json
from pathlib import Path
import platform
from unittest.mock import patch

import numpy as np
import pandas as pd

import market_status


ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = Path(__file__).with_name("investment_use_protocol.md")
FROZEN_PROTOCOL_SHA = "80ffcc4adbf450b4c180a50abda1c19ea4946e85efb3ea1d02d8bd2f25c263b8"
TRAINING = ("2013-01-01", "2017-12-31")
FOLDS = {
    "2018–2021": ("2018-01-01", "2021-12-31"),
    "2022–2026-12-04": ("2022-01-01", "2026-12-04"),
}
COSTS_BP = (5, 10)
COMPARATORS = ("constant", "sma200")
SYMBOLS = ("SPY", "QQQ", "BIL")
SESSIONS_PER_YEAR = 252
RISK_PENALTY = 1.5
BLOCK_SIZE, BOOTSTRAP_DRAWS, SEED = 20, 2_000, 8311
MIN_COVERAGE, MIN_POOLED_GAIN_PP = 0.95, 0.25


def sha256(content):
    return hashlib.sha256(content).hexdigest()


def verify_protocol():
    digest = sha256(PROTOCOL.read_bytes())
    if digest != FROZEN_PROTOCOL_SHA:
        raise ValueError(f"Frozen protocol SHA-256 mismatch: {digest}")
    return digest


def read_chart(payload, symbol):
    response = json.loads(gzip.decompress(payload))["chart"]
    if response["error"] or len(response["result"] or []) != 1:
        raise ValueError(f"Invalid chart response for {symbol}")
    chart = response["result"][0]
    meta = chart["meta"]
    identity = (meta["symbol"], meta["currency"], meta["exchangeTimezoneName"], meta["dataGranularity"])
    if identity != (symbol, "USD", "America/New_York", "1d"):
        raise ValueError(f"Unexpected daily chart metadata for {symbol}: {identity}")
    index = pd.to_datetime(chart["timestamp"], unit="s", utc=True)
    index = index.tz_convert(market_status.EASTERN).tz_localize(None).normalize()
    if index.empty or index.hasnans or not index.is_unique or not index.is_monotonic_increasing:
        raise ValueError(f"Missing, duplicate or unordered archive dates for {symbol}")
    indicators = chart["indicators"]
    quote = pd.DataFrame(indicators["quote"][0], index=index, dtype=float)[["open", "high", "low", "close"]]
    adjusted = pd.Series(indicators["adjclose"][0]["adjclose"], index=index, dtype=float)
    adjusted = adjusted.where(np.isfinite(adjusted) & adjusted.gt(0))
    quote = quote.where(np.isfinite(quote) & quote.gt(0))
    factor = adjusted / quote["close"]
    bars = quote[["open", "high", "low"]].mul(factor, axis=0)
    bars["close"] = adjusted
    return bars.rename(columns=str.title)


def labels(dates):
    return [date.date().isoformat() for date in dates]


def date_range(dates):
    return {"first": labels(dates[:1])[0], "last": labels(dates[-1:])[0], "count": len(dates)}


def historical_signals(bars, sessions):
    """Call production indicator and scoring logic with a bounded, close-only window."""
    previous = 0.0
    previous_trend = False
    rows = []

    def historical_fetch(symbol, period):
        if period != "1y":
            raise RuntimeError(f"Unexpected production lookback: {period}")
        frame = bars[symbol]
        start = frame.index.searchsorted(lower, side="right")
        end = frame.index.searchsorted(session, side="right")
        return frame.iloc[start:end]

    with patch.object(market_status, "_fetch_with_retry", new=historical_fetch):
        for session in sessions:
            lower = session - pd.DateOffset(years=1)
            spy = market_status._fetch_index_data("SPY", "标普500", session.date(), verbose=False)
            qqq = market_status._fetch_index_data("QQQ", "纳指100", session.date(), verbose=False)
            _, _, description, position, _, _, _ = market_status._evaluate_status(spy, qqq)
            # The one-input benchmark can still compute its signal when
            # the production rule rejects a high or needs additional history.
            closes = historical_fetch("SPY", "1y")["Close"].tail(200)
            above200 = None
            if (len(closes) == 200 and closes.index[-1] == session
                    and (np.isfinite(closes) & closes.gt(0)).all()):
                above200 = bool(closes.iloc[-1] > closes.mean())
            if position is not None:
                previous = position / 100
            if above200 is not None:
                previous_trend = above200
            rows.append((position, previous, above200, previous_trend,
                         description if position is None else None))
    return pd.DataFrame(rows, index=sessions,
                        columns=["position_pct", "rule", "above200", "trend_state", "failure"])


def fit_training(signals):
    if signals.empty or not signals["above200"].notna().any():
        raise ValueError("No 200-session comparisons in the training period")
    return signals["rule"].mean(), signals["above200"].dropna().astype(bool).mean()


def targets(signals, constant, p):
    trend = (constant + 0.30 * (signals["trend_state"].astype(float) - p)).clip(0, 1)
    return pd.DataFrame({"rule": signals["rule"], "constant": constant, "sma200": trend,
                         "spy": 1.0, "bil": 0.0}, index=signals.index)


def execution_intervals(bars, fold_signals):
    """Match t close to t+1 open and t+2 open within a single fold."""
    sessions = fold_signals.index
    if len(sessions) < 3:
        raise ValueError("Validation fold must contain at least three observations")
    opens = pd.DataFrame({symbol: bars[symbol]["Open"].reindex(sessions[1:])
                          for symbol in ("SPY", "BIL")})
    for symbol, series in opens.items():
        bad = series.index[~(np.isfinite(series) & series.gt(0))]
        if len(bad):
            raise ValueError(f"Broken {symbol} execution-price continuity: {', '.join(labels(bad))}")
    sleeve_returns = opens.to_numpy()[1:] / opens.to_numpy()[:-1] - 1
    return pd.DataFrame(sleeve_returns, index=sessions[:-2], columns=opens.columns)


@dataclass
class Simulation:
    returns: pd.DataFrame
    turnover: pd.DataFrame
    exposure: pd.DataFrame


def simulate(sleeve_returns, stock_targets, fee_bp):
    """Trade from drifted sleeve weights using self-financing, per-leg fees."""
    if not sleeve_returns.index.equals(stock_targets.index):
        raise ValueError("Signal dates and execution returns must match")
    fee = fee_bp / 10_000
    before = np.zeros((2, stock_targets.shape[1]))
    net, traded = [], []
    for growth, equity in zip(1 + sleeve_returns.to_numpy(), stock_targets.to_numpy()):
        allocation = np.array([equity, 1 - equity])
        capital = np.ones_like(equity)
        # Fees reduce capital available for the target. The fixed point is
        # a contraction by at most the fee rate on the two funded sleeves.
        while True:
            notional = np.abs(allocation * capital - before).sum(axis=0)
            after_fee = 1 - fee * notional
            if np.max(np.abs(after_fee - capital)) <= 1e-15:
                break
            capital = after_fee
        holdings = allocation * growth[:, None]
        gross = holdings.sum(axis=0)
        before = holdings / gross
        net.append(after_fee * gross - 1)
        traded.append(notional)
    return Simulation(
        pd.DataFrame(net, index=stock_targets.index, columns=stock_targets.columns),
        pd.DataFrame(traded, index=stock_targets.index, columns=stock_targets.columns),
        stock_targets,
    )


def certainty_equivalent(returns):
    return SESSIONS_PER_YEAR * (returns.mean() - RISK_PENALTY * returns.var(ddof=1))


def metrics(simulation):
    result = {}
    for name, returns in simulation.returns.items():
        wealth = np.r_[1, (1 + returns).cumprod()]
        cagr = wealth[-1] ** (SESSIONS_PER_YEAR / len(returns)) - 1
        result[name] = {
            "cagr_pct": 100 * cagr,
            "volatility_annual_pct": 100 * returns.std(ddof=1) * np.sqrt(SESSIONS_PER_YEAR),
            "max_drawdown_pct": 100 * np.min(wealth / np.maximum.accumulate(wealth) - 1),
            "mean_spy_exposure_pct": 100 * simulation.exposure[name].mean(),
            "mean_daily_two_leg_turnover_pct": 100 * simulation.turnover[name].mean(),
            "annual_two_leg_turnover_pct": 100 * SESSIONS_PER_YEAR * simulation.turnover[name].mean(),
            "net_ce_annual_pct": 100 * certainty_equivalent(returns),
            "cumulative_net_return_pct": 100 * (wealth[-1] - 1),
        }
    return result


def circular_indices(n, rng, draws=BOOTSTRAP_DRAWS, block_size=BLOCK_SIZE):
    starts = rng.integers(n, size=(draws, (n + block_size - 1) // block_size))
    return ((starts[:, :, None] + np.arange(block_size)) % n).reshape(draws, -1)[:, :n]


def bootstrap_moments(returns, indices):
    sums, squares = [], []
    for name in ("rule", *COMPARATORS):
        sample = returns[name].to_numpy()[indices]
        sums.append(sample.sum(axis=1))
        squares.append(np.square(sample).sum(axis=1))
    return indices.shape[1], np.array(sums), np.array(squares)


def paired_intervals(moments):
    n = sum(part[0] for part in moments)
    total = sum(part[1] for part in moments)
    squares = sum(part[2] for part in moments)
    mean = total / n
    variance = (squares - total * mean) / (n - 1)
    ce = SESSIONS_PER_YEAR * (mean - RISK_PENALTY * variance)
    return {name: np.quantile(100 * (ce[0] - ce[i]), [0.025, 0.975]).tolist()
            for i, name in enumerate(COMPARATORS, start=1)}


def summarize(simulation, moments):
    stats = metrics(simulation)
    rule = stats["rule"]
    intervals = paired_intervals(moments)
    return {
        "strategies": stats,
        "rule_minus_comparator": {
            name: {
                "net_ce_annual_pp": rule["net_ce_annual_pct"] - stats[name]["net_ce_annual_pct"],
                "paired_95_interval_pp": intervals[name],
                "mean_spy_exposure_pp": rule["mean_spy_exposure_pct"] - stats[name]["mean_spy_exposure_pct"],
            }
            for name in COMPARATORS
        },
        "rule_opportunity_cost_vs_spy": {
            "spy_minus_rule_cagr_pp": stats["spy"]["cagr_pct"] - rule["cagr_pct"],
            "spy_minus_rule_ending_wealth_usd_per_initial_100": (
                stats["spy"]["cumulative_net_return_pct"] - rule["cumulative_net_return_pct"]
            ),
        },
    }


def observed(signals):
    good = signals["position_pct"].notna()
    return {
        "observation_days": date_range(signals.index),
        "successful_signals": int(good.sum()),
        "signal_coverage_pct": 100 * good.mean(),
        "failures_by_date": dict(zip(labels(signals.index[~good]), signals.loc[~good, "failure"])),
        "valid_production_position_counts_pct_weights": {
            str(int(weight)): int(count) for weight, count in signals.loc[good, "position_pct"].value_counts().items()
        },
    }


def validation_results(bars, signals, constant, p):
    rng = np.random.default_rng(SEED)
    folds, simulations = {}, {}
    for name, (first, last) in FOLDS.items():
        fold_signals = signals.loc[first:last]
        sleeve_returns = execution_intervals(bars, fold_signals)
        indices = circular_indices(len(sleeve_returns), rng)
        stock_targets = targets(fold_signals, constant, p).loc[sleeve_returns.index]
        sessions = fold_signals.index
        folds[name] = {
            "requested_date_range": [first, last],
            **observed(fold_signals),
            "executable_signal_days": date_range(sleeve_returns.index),
            "execution_entry_opens": date_range(sessions[1:-1]),
            "execution_exit_opens": date_range(sessions[2:]),
            "boundary_excluded_signal_dates": labels(sessions[-2:]),
            "executable_signal_coverage_pct": 100 * fold_signals.loc[
                sleeve_returns.index, "position_pct"
            ].notna().mean(),
        }
        simulations[name] = {}
        for fee in COSTS_BP:
            simulation = simulate(sleeve_returns, stock_targets, fee)
            simulations[name][fee] = simulation, bootstrap_moments(simulation.returns, indices)
    result = {}
    for fee in COSTS_BP:
        fee_folds = {}
        fold_simulations, fold_moments = [], []
        for name, metadata in folds.items():
            simulation, moments = simulations[name][fee]
            fee_folds[name] = {**metadata, **summarize(simulation, [moments])}
            fold_simulations.append(simulation)
            fold_moments.append(moments)
        pooled = Simulation(*(pd.concat([getattr(item, attr) for item in fold_simulations])
                              for attr in ("returns", "turnover", "exposure")))
        result[f"{fee}_bp"] = {
            "folds": fee_folds,
            "pooled": {"execution_intervals": len(pooled.returns), **summarize(pooled, fold_moments)},
        }
    return result


def gate(primary):
    checks = {
        "coverage_by_fold": {
            name: bool(fold["signal_coverage_pct"] >= 100 * MIN_COVERAGE)
            for name, fold in primary["folds"].items()
        },
        "positive_ce_by_fold": {
            name: {strategy: bool(data["net_ce_annual_pp"] > 0)
                   for strategy, data in fold["rule_minus_comparator"].items()}
            for name, fold in primary["folds"].items()
        },
        "pooled_gain_threshold": {
            strategy: bool(data["net_ce_annual_pp"] >= MIN_POOLED_GAIN_PP)
            for strategy, data in primary["pooled"]["rule_minus_comparator"].items()
        },
        "pooled_paired_lower_limit_positive": {
            strategy: data["paired_95_interval_pp"][0] > 0
            for strategy, data in primary["pooled"]["rule_minus_comparator"].items()
        },
    }
    checks["passed"] = bool(
        all(checks["coverage_by_fold"].values())
        and all(all(fold.values()) for fold in checks["positive_ce_by_fold"].values())
        and all(checks["pooled_gain_threshold"].values())
        and all(checks["pooled_paired_lower_limit_positive"].values())
    )
    return checks


def run(archive):
    protocol_sha = verify_protocol()
    inputs = {symbol: archive / f"px_{symbol}.json.gz" for symbol in SYMBOLS}
    code = [Path(__file__), *(ROOT / name for name in (
        "market_status.py", "data_validator.py", "index_market_sessions.py", "equity_asia_sessions.py"
    ))]
    code_sha = {str(path.relative_to(ROOT)): sha256(path.read_bytes()) for path in code}
    bars, archive_sha = {}, {}
    for symbol, path in inputs.items():
        payload = path.read_bytes()
        archive_sha[path.name] = sha256(payload)
        bars[symbol] = read_chart(payload, symbol)
    sessions = bars["SPY"].index
    cutoff = max(last for _, last in FOLDS.values())
    if pd.Timestamp(cutoff) not in sessions or any(
        bars[symbol].index[0] > pd.Timestamp(TRAINING[0]) - pd.DateOffset(years=1)
        for symbol in ("SPY", "QQQ")
    ):
        raise ValueError("Archive lacks the SPY cutoff session or a full initial signal lookback")
    sessions = sessions[(sessions >= TRAINING[0]) & (sessions <= cutoff)]
    signals = historical_signals(bars, sessions)
    training = signals.loc[TRAINING[0]:TRAINING[1]]
    constant, p = fit_training(training)
    results = validation_results(bars, signals, constant, p)
    if (verify_protocol() != protocol_sha
            or archive_sha != {path.name: sha256(path.read_bytes()) for path in inputs.values()}
            or code_sha != {str(path.relative_to(ROOT)): sha256(path.read_bytes()) for path in code}):
        raise RuntimeError("Evaluation inputs or code changed during the run")
    return {
        "scope": "Retrospective SPY/BIL allocation replay with SPY/QQQ signals on the frozen horizon.",
        "archive_directory": archive.resolve().name,
        "archive_sha256": archive_sha,
        "archive_bar_dates": {symbol: date_range(frame.index) for symbol, frame in bars.items()},
        "protocol_sha256": protocol_sha,
        "code_sha256": code_sha,
        "versions": {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__},
        "training": {
            "requested_date_range": list(TRAINING),
            **observed(training),
            "mean_spy_target_pct": 100 * constant,
            "spy_above_200_session_mean_pct": 100 * p,
            "valid_spy_above200_observations": int(training["above200"].notna().sum()),
        },
        "methods": {
            "signal_window": "Strictly after t minus one calendar year through completed close t.",
            "execution": "Adjusted t+1 open to adjusted t+2 open, both opens and the signal in the same fold.",
            "adjustments": "Archived raw OHLC scaled with adjusted close / raw close; no separate dividends.",
            "data_vintage": "Single retrospective back-adjusted archive; inputs within each signal are date-capped.",
            "failed_signals": "Carry the last target, initialized to 0% SPY. The SMA comparator carries the last SPY trend flag if missing, initially False.",
            "training": "Mean of all daily rule targets; p uses all valid SPY-only flags based on 200 consecutive adjusted closes.",
            "costs": "Each fold starts in cash. Fees apply to each actual traded sleeve notional including initial purchases. Turnover sums both legs over pre-trade NAV.",
            "cost_scope": "Funding, taxes and market impact are outside the simulation.",
            "exposure": "Arithmetic mean of post-trade SPY weights at entry opens.",
            "pooled": "Concatenated validation returns, with each fold retaining its initial fees.",
            "annualization": "252 sessions; sample variance and standard deviation.",
            "paired_bootstrap": {"draws": BOOTSTRAP_DRAWS, "block_sessions": BLOCK_SIZE, "seed": SEED,
                                 "interval": "95% percentile; circular blocks drawn within each fold."},
            "primary_cost_bp": COSTS_BP[0],
            "gates": {"minimum_signal_coverage_pct": 100 * MIN_COVERAGE,
                      "minimum_pooled_annual_ce_gain_pp": MIN_POOLED_GAIN_PP},
        },
        "cost_scenarios": results,
        "historical_gate": gate(results["5_bp"]),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", required=True, type=Path, help="directory of frozen px_SYMBOL.json.gz charts")
    args = parser.parse_args()
    print(json.dumps(run(args.archive), ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
