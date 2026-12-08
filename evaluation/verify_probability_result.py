"""Recalculate the published holdout metrics from score and outcome rows, offline."""

import argparse
import csv
import gzip
import json
import math
from collections import Counter
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path

import numpy as np


HERE = Path(__file__).resolve().parent
BANDS = ("<40", "40–59", ">=60")
PERIODS = ("2021–23", "2024–26")


def check(got, expected, name):
    if expected is None or not math.isclose(got, expected, rel_tol=1e-10, abs_tol=1e-12):
        raise ValueError(f"{name}: calculated {got}, published {expected}")


def session_axis(start, end, closed_weekdays):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    closed = set(closed_weekdays)
    days = (first + timedelta(days=i) for i in range((last - first).days + 1))
    return [day.isoformat() for day in days if day.weekday() < 5 and day.isoformat() not in closed]


def intervals(daily, block):
    n = len(daily)
    rng = np.random.default_rng(8311)
    samples = np.empty((2000, 2))
    for draw in range(len(samples)):
        starts = rng.integers(n, size=(n + block - 1) // block)
        indices = ((starts[:, None] + np.arange(block)) % n).ravel()[:n]
        total = np.bincount(indices, minlength=n) @ daily
        samples[draw] = (total[2:] - total[1]) / total[0]
    return np.quantile(samples, [.025, .975], axis=0)


def verify(block_sensitivity=False):
    report = json.loads((HERE / "probability_validation_result.json").read_text())
    for name, key in (("probability_validation.py", "evaluator_sha256"),
                      ("probability_validation_protocol.md", "protocol_sha256")):
        if sha256((HERE / name).read_bytes()).hexdigest() != report[key]:
            raise ValueError(f"Fingerprint mismatch for {name}")
    calendars = {p: session_axis(*bounds, report["weekday_closures"][p])
                 for p, bounds in report["periods"].items()}
    with gzip.open(HERE / "probability_evidence.csv.gz", "rt", newline="") as source:
        rows = list(csv.DictReader(source))
    seen = set()
    counts = Counter()
    ups = Counter()
    paired = {period: [] for period in PERIODS}
    train_names = {"GE", "IBM", "KO", "T"}
    test_names = {"AAPL", "CVX", "JNJ", "MSFT", "PG", "XOM"}
    for row in rows:
        period = row["period"].replace("-", "–")
        date, symbol = row["signal_date"], row["symbol"]
        index, score, up, past, n = (int(row[k]) for k in
                                     ("session_index", "score", "up", "past_up", "past_count"))
        key = (date, symbol)
        start, end = report["periods"][period]
        names = train_names if period == "train" else test_names
        if (key in seen or symbol not in names or not start <= date <= end
                or not 0 <= score <= 100 or up not in (0, 1)
                or not 0 <= index < len(calendars[period]) or calendars[period][index] != date):
            raise ValueError(f"Unexpected or duplicate evidence row {key}")
        seen.add(key)
        band = BANDS[0] if score < 40 else BANDS[1] if score < 60 else BANDS[2]
        counts[period, band] += 1
        ups[period, band] += up
        if period != "train":
            if n != 252 or not 0 <= past <= n:
                raise ValueError(f"Incomplete rolling baseline {key}")
            paired[period].append((index, band, up, past / n))

    n_train = sum(counts["train", b] for b in BANDS)
    prior = sum(ups["train", b] for b in BANDS) / n_train
    check(prior, report["training"]["overall_up_share"], "training rate")
    forecasts = {}
    for b in BANDS:
        count, positives = counts["train", b], ups["train", b]
        published = report["training"]["bands"][b]
        check(count, published["n"], "training count")
        check(positives, published["up"], "training up count")
        forecasts[b] = (positives + 50 * prior) / (count + 50)
        check(forecasts[b], published["probability"], "forecast")

    passed = []
    for period, examples in paired.items():
        fold = report["holdouts"][period]
        check(len(examples), fold["counts"]["paired"], "paired coverage")
        check(len({day for day, *_ in examples}), fold["paired_dates"], "paired dates")
        for band in BANDS:
            count = counts[period, band]
            check(count, fold["bands"][band]["paired_n"], "paired band count")
            check(count, fold["bands"][band]["eligible_n"], "eligible band count")
            check(ups[period, band] / count, fold["bands"][band]["observed_up_share"], "band up share")

        n = len(calendars[period])
        check(n, fold["sessions"], "session count")
        daily = np.zeros((n, 4))  # Count, candidate loss, training-rate loss, rolling loss.
        for day, band, up, rolling in examples:
            daily[day] += (1, (forecasts[band] - up) ** 2, (prior - up) ** 2, (rolling - up) ** 2)
        totals = daily.sum(axis=0)
        losses = totals[1:] / totals[0]
        brier = fold["brier"]
        check(losses[0], brier["calibrated"], "candidate loss")
        # Reconstruct each bootstrap sample with per-date multiplicities.
        limits = intervals(daily, 20)
        if block_sensitivity:
            for block in (10, 20, 40, 80):
                result = limits if block == 20 else intervals(daily, block)
                print(f"{period}, {block}-session blocks: constant and trailing paired intervals {result.T.tolist()}")
        for i, name in enumerate(("constant_training", "trailing_same_stock")):
            baseline = brier[name]
            check(losses[i + 1], baseline["loss"], name)
            check(losses[i + 1] - losses[0], baseline["gain"], name)
            for value, expected in zip(limits[:, i], baseline["paired_95_interval"], strict=True):
                check(value, expected, f"{name} interval")
            flag = bool(limits[0, i] > 0)
            if flag != report["positive_bounds"][period][name]:
                raise ValueError(f"Inconsistent decision for {period} {name}")
            passed.append(flag)
        print(f"{period}: {len(examples)} paired rows, candidate Brier {losses[0]:.6f}")
    if all(passed) != report["research_gate_passed"] or report["live_forecast_status"] != "unvalidated":
        raise ValueError("Inconsistent historical or live decision")
    print(f"Verified {len(rows)} rows, training fit, four paired comparisons and their 95% intervals.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--block-sensitivity", action="store_true", help="also display exploratory block lengths")
    verify(parser.parse_args().block_sensitivity)
