# Frozen test of the 20-session direction score on four additional stocks

Registered on 2026-12-07 UTC before calculating any direction-v2 outcomes on this panel. The registration SHA-256 is included in the result. This is a retrospective test of transfer across tickers and dates.

## Sample and objective

Use every US stock in the separate frozen ten-stock archive that is absent from the earlier 30-stock direction replay, in alphabetical order: GE, IBM, KO, T. The archive selected the ten largest SPY positions on 2011-09-30. Use all regular sessions from 2013-01-02 to 2023-12-29 inclusive for signals and exits, with six calendar months of preceding observations. These dates follow the disclosed original ten-stock list and end before the previous direction-v2 replay. The four-stock difference itself is determined using a 2026 list. The archive contains large surviving US companies and was used for other strategy research.

The sole outcome is a directional call at the twentieth session's close relative to the next session's open. Use exactly the existing direction-v2 technical and support/resistance rules, data quality gate, split-unit restoration, and score boundaries (at least 60 calls up, below 40 calls down). Disable online features. Use all four names on the SPY session calendar. Halt on missing sessions, unverified archive files or drift in the frozen replay code. No additional candidates, threshold search, trading P&L or parameter updates.

## Outcome accounting

Use open and close in the archived Yahoo quote series, which exclude ordinary cash dividends. Report quality rejections, right-censored windows, excluded spin-off windows, missing or zero outcomes, abstentions and all four cells of the up/down confusion matrix. The primary comparison is always-up on precisely the same called, scored, nonzero outcomes. Aggregate stocks together and report the pooled difference with the original paired 2,000-draw, 20-session circular date-block bootstrap, seed 8311. Report each stock's counts and point estimates to show concentration.

The archive records share distributions as quote adjustments. Exclude an outcome from the primary calculation if its first executable open strictly precedes and its exit close reaches or follows a spin-off: GE on 2019-02-26, 2023-01-04 and 2024-04-02, IBM on 2021-11-04 and T on 2022-04-11. A holder purchasing at the ex-date open already buys the ex-distribution shares. Ordinary splits (including GE's 2021 reverse split) stay eligible. Keep the normal indicator warm-up across all corporate actions so the test exercises the frozen score. The adjusted quote is not a holder's dividend-inclusive return.

Report the pre-existing diagnostic criteria of at least 250 nonzero calls over 60 distinct called dates, both directions present, a positive lower paired bound, and a greater positive-return share for scores 60+ than for scores below 40. For this band comparison only, include eligible flat outcomes in each denominator as in the previous protocol. A pass on this old four-stock panel cannot upgrade the live forecast status.

## Frozen inputs

Use the files with these SHA-256 fingerprints. The production rule fingerprints are checked against the original score_replay.json.

| Filename | SHA-256 |
| --- | --- |
| px_SPY.json.gz | f0550b5460da9956ce9316d3447cdaf9d63fff481f3d7519f7cf3f3c31f67cac |
| px_GE.json.gz | 3a7c92927976a33c8e02b84a46d9fecac2c6b812456e7b2a667bd397b1dcc4de |
| px_IBM.json.gz | 2b8e5fb6fe5c027db001c0fde36d0f9f09882ef678c90f37e6ee5942f80f3ecc |
| px_KO.json.gz | 7e16ee9e7ec2015e96e4a897ac94ef58f981996bcaccb330b14e8ec406b575a8 |
| px_T.json.gz | 413ca3ffeca69735b1b925103363fe340c6be5a44331bbf373d2b65c8591b354 |
| replay_score.py | 4a816eb291f4a569505eb78aaf45b5e5c363d6d23a06f33b3e9812d457c94edb |
