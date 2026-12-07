# Twenty-session volatility persistence experiment

Frozen 2026-12-07 at 17:14 UTC before computing either model’s errors. The candidate and comparison each produce a numerical estimate of how large daily movements will be over the following twenty US equity trading sessions.

## Universe and periods

Use all ten equity holdings in the September 30, 2011 SPY top-ten table: AAPL, CVX, GE, IBM, JNJ, KO, MSFT, PG, T and XOM. Use the session index from SPY in the same frozen Yahoo chart archive. Preserve every name throughout. Derivative securities and portfolio reconstitution are outside this comparison. Earlier data supply warm-up observations. Estimate and verify each target within its own fixed period: January 2, 2013 through December 29, 2023, and January 2, 2024 through December 4, 2026. The origin and all twenty target closes must lie within the period. Both periods are retrospective. The fixed concentration in US large caps limits generalization. [September 2011 holding table, SEC filing PS-50](https://www.sec.gov/Archives/edgar/data/19617/000089109211006680/e45637_424b2.htm)

## Inputs, eligibility and measurement

Use dividend- and split-adjusted closes from each chart’s `indicators.adjclose`, matching the provider-mode US equity CLI’s auto-adjusted history. Scale that day’s raw open, high and low by its adjusted/raw close ratio for the signal-time quality gate. Store the eleven archive hashes. An origin sees only information through the last confirmed close. Provider historical corrections and corporate distribution conventions, including spin-offs, can affect these retrospective series. Subsequent common rescaling of all prices in a window cancels in log returns. This experiment uses adjusted returns and does not model how a holder reinvests a spin-off.

Require a complete ordered sequence of 253 finite, positive adjusted closes ending at the origin and 21 for the target (including the origin) on the SPY session axis. Never forward-fill. Duplicate or nonmonotone dates fail the input. Apply the normal six-calendar-month signal-time OHLCV validation, including the 20% jump gate, as of 23:00 UTC on the origin. Only completed sessions enter the candidate. Unusual observed future returns remain in the target, including jumps. Record quality omissions separately from unavailable history, targets and boundaries. Zero volatility is valid.

For adjacent closes define daily movements as the natural log of the close ratio. The estimate equals 100 times the square root of 252 times the mean squared daily movement. At origin t, the candidate uses 20 close-to-close log returns ending at t; the comparator uses 252 ending at t. The target uses 20 returns starting strictly after t and ending at t+20. All three use the same units of annualized percentage points. This statistic uses a zero mean reference rather than a fitted sample mean.

## Decision and reporting

The sole primary metric is short-window MAE minus long-window MAE across the same eligible stock-origins. Negative differences favor the candidate. Group stocks by date and use 2,000 paired circular moving-block bootstrap draws of 20 session dates, RNG seed 8311, with the full chronological eligible-origin session axis and empty-date weights retained. Recompute the ratio of total differences to observed stock-origins in each draw and report percentile 95% limits. Limits are approximate under dependence across more than twenty sessions. Report both periods even if the criterion fails, including paired counts, exclusions, per-stock counts and MAEs, and descriptive per-stock differences. No subgroup or alternate window can substitute for the primary result.

Historical support for limited trial use requires a strictly lower pooled MAE in both periods plus an upper 95% bound strictly below zero in the recent period. Do not change horizons, assets, loss function or cutoffs after seeing results. A passing result does not establish directional skill, a future error guarantee, performance for untested markets, or a prediction interval for a single stock.
