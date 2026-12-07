# Data quality and interpretation

**English** · [简体中文](AUDIT.md) · [Project overview](README.md)

Equity Market Monitor checks incoming observations, calculates indicators and combines rule-based signals. It does not publish a measured forecast accuracy or an independently reconciled quote history.

## Review the inputs

Historical prices and fundamentals are retrieved through third-party interfaces. Match the instrument, session, timestamp, currency and adjustment convention before comparing two series. For earnings and valuations, check the fiscal period, trailing or forward basis, and any one-off items. Analyst consensus depends on coverage and update dates. Option volume and open interest need the expiry and observation time to be meaningful. The market dispatcher selects a source for each market. The cross-check card prompts the reader to inspect the data. [Fetcher](multi_fetcher.py) · [Cache](cache.py)

The validator checks required fields, finite positive OHLC prices, the daily high–low range, volume validity, session context for zero volume, unusually large daily moves, quote age and differences between quote and history fields. Weekends and holidays affect its elapsed-hours freshness rule. Large price moves can reflect genuine events or splits. Agreement between two fields from one provider leaves independent verification open. Inspect the individual results and warnings alongside the overall health flag. [Validation rules](data_validator.py)

A replay of six archived 124-bar windows used the original daily data and a clock fixed to each observation date. Five out-of-range opens (CAT on 2021-05-05 and 2023-06-05, and MA, MCD and PLD on 2023-01-24) stopped scoring. NEE on 2019-11-18 had a flat bar and zero volume and received a warning because its session status was unconfirmed. Both local CLIs agreed in terminal and JSON output. [Daily bar tests](tests/test_daily_bar_quality.py)

## Reproduce an indicator

Fix the input history, parameters, package versions and missing-value handling. Moving averages depend on the window and inclusion of the current close. Bollinger Bands use the rolling standard deviation. RSI uses exponential smoothing with `alpha=1/period` and `adjust=False`. MACD displays twice the difference between DIF and DEA. KDJ depends on rolling high/low prices and the smoothing initialization. Comparison with a broker's chart requires aligning those conventions. [Indicator implementation](indicators.py)

## Read the score

The base score is 50 plus three times the difference between bullish and bearish signal weights, truncated to an integer and clipped to 0–100. Neutral signals leave it unchanged. Opposing signals with weights of at least three on both sides pull the score toward 50. A strong-downtrend classification caps the final score at 45. The scoring bands use thresholds of 80, 60, 40 and 20. The separate sector rotation and market-status reports do not feed that score. [Scoring implementation](analyzer.py) · [Thresholds](config.py)

Closely related signals can count similar information more than once. Missing data can change which signals participate. News sentiment uses Chinese and English keywords. Positioning and hedging can both contribute to option volume. Sector rotation labels describe observed price moves and breadth. Distances to support or resistance do not establish the probability of reaching either level.

## Evidence still needed

Indicator parity needs frozen inputs and a numerical reference. Cross-provider agreement requires matched samples and missing-data statistics. Claims of predictive value require time-separated out-of-sample evaluation against a baseline. Claims about trading performance additionally require costs, liquidity and feasible execution times.
