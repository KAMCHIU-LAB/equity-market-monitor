# Can the direction score support a 20-session probability?

The method below was written on 2026-12-08 before calculating this experiment. Earlier studies had evaluated direction thresholds on portions of these public histories. This is retrospective model assessment. The separate six-stock forward trial keeps its original cutoffs, capture rules, and single terminal review.

## Forecast and sample

Estimate the probability of a positive **non-flat** split-adjusted price move from next regular-session open to the twentieth session close. Use the archived technical and price-level score and its original quality filter. Higher scores remain descriptive in the product. Fees, dividends and the return on a trading strategy are outside this outcome.

Fit three probabilities once on GE, IBM, KO and T, from 2013-01-02 to 2020-12-31. Exclude windows crossing a registered spin-off, missing and flat outcomes, and trades whose exit exceeds the period. For each band (score below 40, 40 through 59, at least 60), use (band up count + 50 × training overall up share) / (band count + 50). Apply the frozen probabilities to AAPL, CVX, JNJ, MSFT, PG and XOM in two separate test windows, calendar years 2021–2023 and 2024 through 2026-12-04. The firms are large surviving US companies. Their market histories have been used in other research. Require exit within each window.

## Comparisons and decision

On identical eligible stock-dates, compare squared probability error (Brier loss, lower is better) against both the training-wide up share and the individual stock's past 252 matured non-flat 20-session outcomes. The rolling comparator may use only outcomes ending on or before the signal close. Require its full 252-outcome history; disclose exclusions. Compare the predicted and observed up frequencies by band with sample counts. Keep all names together on each trading date, resample 20-consecutive-date circular blocks 2,000 times with seed 8311, and report pointwise 95% percentile intervals for the mean paired loss advantage (baseline loss minus candidate loss).

A historical advantage requires a positive lower bound versus both baselines in **both** periods. A passing historical comparison would still require testing with genuinely prospective, point-in-time inputs for the population where probabilities would appear. Failure or insufficient data keeps the live probability unavailable. The protocol freezes one candidate; it does not authorize a search over thresholds or a choice of winning periods.

The Brier loss is a strictly proper binary probability scoring rule. [Gneiting and Raftery](https://stat.uw.edu/research/tech-reports/strictly-proper-scoring-rules-prediction-and-estimation)
