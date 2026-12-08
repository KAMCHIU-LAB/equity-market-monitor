# Data quality and interpretation

**English** · [简体中文](AUDIT.md) · [Project overview](README.md)

Equity Market Monitor checks incoming observations, calculates indicators and combines rule-based signals. Each result states its data origin, evidence and validation status.

## Direction score verification

**Rule checks.** For 124 identical OHLC bars at 100, the trend is sideways, the score is 50 and the directional-dimension list is empty. Changing only an analyst rating from hold to sell adds bearish weight while disclosing any strong conflict separately. A high-volume selloff counts once at the strongest applicable weight. Run `python -m unittest discover -s tests -p test_score_rules.py` to reproduce the cases. [Rule regression tests](tests/test_score_rules.py)

**Market replay.** The 30-stock historical sample and a separately frozen US date extension test the technical and price-level inputs available for replay. Scores ≥60 call up and scores below 40 call down. The comparison uses an always-up call on the same stock/dates. The primary outcome runs from the next open to the twentieth session's close. A separate one-session diagnostic compares the bullish basket with an equal-weight basket of eligible stocks on the same dates and at the same invested fraction, before costs. The full live input set and the mainland Chinese and Hong Kong markets still require separate validation. [Frozen protocol](evaluation/protocol.md) · [Results by horizon](evaluation/score_replay.json)

| Sample window | Stocks | Directional calls | 20-session hit rate | Always-up hit rate on those calls |
| --- | ---: | ---: | ---: | ---: |
| 2024–2025 | 30 | 7,017 | 46.34% | 56.93% |
| 2026-01-01 to 2026-08-27 | 30 | 2,160 | 45.14% | 53.52% |
| 2026-08-28 to 2026-12-04 | 6 | 131 | 49.62% | 67.18% |

The six-stock extension used previously frozen prices. It had 131 calls across 49 dates out of 294 eligible outcomes. The 20-session accuracy difference was −17.56 percentage points, with a paired date-block 95% interval of −28.78 to −5.22 points. Both the minimum sample requirement and the relative-accuracy requirement failed. This extension is retrospective. For a new observation, record inputs and direction before its outcome is available. [Forward observation log](evaluation/forward_observations.md)

**Fundamental inputs.** Trailing and forward P/E are recorded separately. A loss or missing trailing earnings cannot generate a cheap-P/E vote. For comparable cumulative income statement figures, mainland TTM revenue and profit use the previous fiscal year plus current year-to-date minus prior-year year-to-date. Kweichow Moutai’s consolidated operating revenue for the twelve months through 2026-09-30 independently reconciles to CNY 174,433,934,764.98. Hong Kong profitability ratios use their stated percentage units. Revenue without a verified currency is left unavailable. [2025 annual report, p. 61](https://static.cninfo.com.cn/finalpage/2026-04-17/1225114741.PDF#page=61) · [2026 third-quarter report, p. 8](https://static.cninfo.com.cn/finalpage/2026-10-31/1225649896.PDF#page=8) · [Provider fields](https://akshare.akfamily.xyz/data/stock/stock_quote.html)

## Additional checks and ongoing observations

The transfer test, volatility study and forward review have separate frozen samples, targets and criteria. Direction uses the price change from first executable open to twentieth close. Volatility uses log returns on adjusted closing prices. File fingerprints and paired intervals appear in the [transfer results](evaluation/score_transfer_result.json), [volatility results](evaluation/volatility_result.json) and [forward review protocol](evaluation/forward_review_protocol.md).

## Review the inputs

Historical prices and fundamentals are retrieved through third-party interfaces. Match the instrument, session, timestamp, currency and adjustment convention before comparing two series. For earnings and valuations, check the fiscal period, trailing or forward basis, and any one-off items. Analyst consensus depends on coverage and update dates. Option volume and open interest need the expiry and observation time to be meaningful. The market dispatcher selects a source for each market. The cross-check card prompts the reader to inspect the data. [Fetcher](multi_fetcher.py) · [Cache](cache.py)

The validator checks required fields, finite positive OHLC prices, the daily high–low range, volume validity, session context for zero volume, unusually large daily moves, session recency and comparability of quote and history fields. Within calendar coverage, the expected latest completed session is checked in exchange time. Closed days do not create a missing session. Large price moves can reflect genuine events or splits. Agreement between two fields from one provider leaves independent verification open. Inspect the individual results and warnings alongside the overall health flag. [Validation rules](data_validator.py)

A replay of six archived 124-bar windows used the original daily data and a clock fixed to each observation date. Five out-of-range opens (CAT on 2021-05-05 and 2023-06-05, and MA, MCD and PLD on 2023-01-24) stopped scoring. NEE on 2019-11-18 had a flat bar and zero volume and received a warning because its session status was unconfirmed. Both local CLIs agreed in terminal and JSON output. [Daily bar tests](tests/test_daily_bar_quality.py)

## Reproduce an indicator

Fix the input history, parameters, package versions and missing-value handling. Moving averages depend on the window and inclusion of the current close. Bollinger Bands use the rolling standard deviation. RSI uses exponential smoothing with `alpha=1/period` and `adjust=False`. MACD displays twice the difference between DIF and DEA. KDJ depends on rolling high/low prices and the smoothing initialization. Comparison with a broker's chart requires aligning those conventions. [Indicator implementation](indicators.py)

## Read the score

Each price percentile compares the confirmed session close with earlier valid closes in its own window. The percentile is 100 times (the number of earlier closes below the current close plus half the number of ties), divided by the number of earlier valid closes. The first available date must be within 14 calendar days of the anniversary, each year must contain at least 200 valid observations, and gaps between consecutive dates must be at most 21 calendar days. A flat series ranks at 50 and a new low can rank at 0. A missing close for the confirmed date or insufficient coverage leaves the corresponding percentile empty and contributes no percentile vote. US history supports one, three and five years. Mainland China and Hong Kong support one and three years. [Valuation calculation](valuation_history.py)

`direction-v2` starts at 50 and adds three times the difference between the weights of bullish and bearish signals, truncated to an integer and clipped to 0–100. Opposing signals of weight ≥3 on both sides set the strong-conflict flag. A strong-downtrend classification independently caps the final score at 45. Thresholds of 80, 60, 40 and 20 separate the five directional bands. Sector rotation and market status have their own reports. [Scoring implementation](analyzer.py) · [Thresholds](config.py)

US relative performance uses 21 closes for the 20-session SPY comparison and six closes for the five-session QQQ comparison. Stock and benchmark dates must agree throughout the window and end on the confirmed stock session. Incomplete or misaligned comparisons remain empty. Mainland China and Hong Kong stock reports show local index observations with no market-context direction votes. [Market context](market_context.py)

Read `data_mode`, the date and `data_quality` before interpreting the score. `score_evidence` reports which dimensions contributed directional weight, the weights on each side and the effects of the trend cap. Correlated signals can contribute multiple votes. Unavailable dimensions change the available evidence. `forecast_status=unvalidated` records the status of the complete live forecast.

Closely related signals can count similar information more than once. Missing data can change which signals participate. News sentiment uses Chinese and English keywords. Positioning and hedging can both contribute to option volume. Sector rotation labels describe observed price moves and breadth. Distances to support or resistance do not establish the probability of reaching either level.

## Evidence still needed

Indicator parity needs frozen inputs and a numerical reference. Cross-provider agreement requires matched samples and missing-data statistics. Claims of predictive value require time-separated out-of-sample evaluation against a baseline. Claims about trading performance additionally require costs, liquidity and feasible execution times.
