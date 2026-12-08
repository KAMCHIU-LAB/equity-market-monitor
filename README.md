# Equity Market Monitor · Multi-Dimension Technical Analysis System

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Stars](https://img.shields.io/github/stars/KAMCHIU-LAB/equity-market-monitor?style=social)](https://github.com/KAMCHIU-LAB/equity-market-monitor)

**English** | [简体中文](README_zh.md)

Rule-based analysis engine for **US / A-share / HK equity markets**. Combines technical, fundamental, valuation, news, options, market comparison, and key-level signals into a score. Data checks, sector rotation, and market regime reports add context and review prompts.

Stock reports run on Python 3.10+ with yfinance and akshare. The optional forward and personal decision journals use local SQLite.

Scores are heuristic summaries, not calibrated probabilities or validated return forecasts. See [data quality and method limitations](AUDIT.en.md).

## Quick Start

### Install

Use Python 3.10+ on macOS or Linux.

```bash
git clone https://github.com/KAMCHIU-LAB/equity-market-monitor.git
cd equity-market-monitor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### Configure Watchlist

Create `watchlist.json` in the project root (or run `python main.py --init-watchlist`):

```json
{
  "_note": "Fields starting with _ are metadata, not loaded",
  "core_index": ["SPY", "QQQ", "IWM"],
  "mag7": ["MSFT", "AAPL", "NVDA", "GOOGL", "AMZN", "META", "TSLA"],
  "hk": ["0700.HK", "9988.HK"]
}
```

Supports ticker symbols and names in Chinese / English (auto-resolved via `ticker_alias.py`).

Plain text format also supported: `watchlist.txt` — one symbol per line, `#` for comments.

### Run

```bash
python main.py                         # watchlist.json → watchlist.txt → config.py defaults
python main.py -s MSFT GOOGL AAPL      # specific stocks
python main.py -s MSFT --json          # JSON-formatted results
python main.py --watchlist mylist.json # custom JSON/TXT watchlist
python main.py -s MSFT --local         # offline fixture demo
python main.py -s MSFT --interval 60   # refresh every 60 min
python main.py --sector                # sector rotation ranking
python main.py --market-status         # market regime indicator
python main.py --all                   # full analysis pipeline
```

`--local` reads `.cache/<symbol>.csv` or generates a synthetic sample if the file is absent. Both run without external per-stock inputs. Check `data_mode` in the output to distinguish provider data (`provider`), a local CSV (`local_csv`), and synthetic data (`synthetic`). The `local_csv` label also covers older files with no origin marker. Verify their source and adjustment convention before use. Use `--sector`, `--market-status` and `--all` with network access and without `--local`.

For per-stock JSON, inspect each symbol separately. A current score requires valid, sufficiently recent daily bars and at least 60 usable observations. Invalid bars, too little history or a confirmed full-day suspension produce `score_status=invalid_data`, `insufficient_history` or `suspended` respectively, with the score omitted. A scored symbol reports `score_status=descriptive`. Use `bar_date`, `observed_at` and the individual `signal_votes` to check when it was observed and how the directional weights add up. Other symbols in the batch can still produce results. Read the [score bands](#score-to-label-mapping) and [`score_evidence`](analyzer.py) before comparing numbers.

The default `watchlist.json`, `watchlist.txt`, and `.cache/` are gitignored. Custom watchlist filenames and exported reports are not automatically ignored; keep private holdings out of commits and shared output.

---

## Highlights

- 🌏 **Three markets in one engine** — US stocks via yfinance, A-shares & HK stocks via akshare, market auto-detected from ticker format
- 📐 **Signal-based scoring** — combines bullish and bearish signal weights; sector rotation, market regime, and data checks are reported separately
- 🚦 **Market regime traffic light** — SPY/QQQ trend, momentum, and risk rules → green / yellow / red status
- 🔄 **Sector rotation radar** — multi-period returns and momentum across 11 SPDR sector ETFs + price-based risk-on / risk-off labels
- 🀄 **Type stock names in plain Chinese or English** — `"茅台"`, `"Tencent"`, `"Microsoft"` all resolve to tickers (216 built-in aliases)
- 📊 **Rich terminal reports** — data review card, key support/resistance levels, signal conflict warnings; JSON-formatted results

---

## Architecture

```mermaid
flowchart LR
    Entry["main.py · CLI or watchlist"] --> Mode{"Run mode"}
    Mode -->|Stock analysis| Symbols["watchlist_loader / ticker_alias"]
    Symbols -->|Online| Online["multi_fetcher · US, A-share or HK data"]
    Symbols -->|--local| Local["local_data · CSV or synthetic prices"]
    Online --> Compute["Indicators, data checks and signals"]
    Local --> Compute
    Online --> Extra["Market-specific data and signals"]
    Extra --> Score["levels / analyzer · key levels and rule-based score"]
    Compute --> Score
    Score --> Output["Rich report or JSON on stdout"]
    Mode -->|Market status or sector rotation| Market["market_status / sector_rotation"]
    Market --> Output
    Compute -->|Invalid or insufficient history| Output
    WL["Watchlist and SPY adjusted prices"] --> DOWNS["evaluation/watchlist_stress.py"] --> MATRIX["Event dates and stock returns"]
    POS["Holding values and historical returns"] --> RISK["portfolio_scenarios.py reports contributions in RMB"]
    Output --> PAIR["decision_pair.py compares original and post-report plans"]
```

| Layer | Responsibility |
|---|---|
| Entry and dispatch | [main.py](main.py) resolves CLI symbols and watchlists through [watchlist_loader.py](watchlist_loader.py) and [ticker_alias.py](ticker_alias.py). `--all` runs market status, sector rotation, then individual stocks. |
| Source adapters | [multi_fetcher.py](multi_fetcher.py) normalizes online history from yfinance for US equities and akshare for A-share and HK equities. [local_data.py](local_data.py) serves the offline per-stock demo. Live market and sector stages require network access. |
| Analysis and output | [data_validator.py](data_validator.py) provides data checks, [levels.py](levels.py) calculates key levels, and [analyzer.py](analyzer.py) combines technical and available market-specific signals. [report.py](report.py) renders terminal views. With `--json`, the CLI writes a JSON document per stage to stdout. |

[requirements.txt](requirements.txt) lists Python dependencies, including pandas, NumPy, SciPy, Rich and the provider clients. Local caches are scoped to individual data helpers. See the [data pipeline](#data-pipeline) for cache behavior and the [data-quality audit](AUDIT.en.md) for what the scores support.

## Scoring Model

### How much can you trust a stock score?

Use `evidence_robustness` to see whether today's 20-session direction band survives removing one vote, all votes in a dimension, or votes sharing a tagged input. Examples include the stock's daily bars used by technical and relative-strength rules and trailing P/E used by two valuation rules. Each omission keeps the observed trend condition fixed. A separate case removes only the trend cap. The report lists untagged votes, input coverage and data quality. “Unchanged in tested cases” covers these checks only. The live `forecast_probability` field stays null.

In a four-stock training sample with 7,941 observations, the three fitted probabilities fell between 50.1% and 51.4%. We applied them unchanged to the same six different US stocks in two later windows. Brier loss measures the squared error of the assigned probability; lower values are better.

| Test period | Evaluable stock-dates | Score-band forecast | Fixed training up rate | Stock's trailing up rate |
|---|---:|---:|---:|---:|
| 2021–2023 | 4,377 | 0.24919 | 0.24929 | 0.26003 |
| 2024 through Dec 4, 2026 | 4,287 | 0.24882 | 0.24908 | 0.25755 |

All four paired 95% intervals for the improvement include zero. In the later period the observed up frequency was 57.08% at scores of 60 or higher and 60.44% below 40. This retrospective test covers technical and price-level inputs on surviving US large caps. Each stock-date can overlap neighboring 20-session outcomes. [Protocol](evaluation/probability_validation_protocol.md) · [Sample counts, losses and intervals](evaluation/probability_validation_result.json)

Check the fitted values, losses and date-block intervals offline with the bundled scores, outcome signs and rolling counts. Each comparison uses identical stock-dates. For block-length sensitivity, add `--block-sensitivity`. At 10, 40 and 80 sessions the paired intervals against the fixed training rate still include zero in both periods.

```sh
python -m evaluation.verify_probability_result
```

To regenerate the study from prices, use a full Git clone, the 11 quote archives matching the published hashes, and the historical scorer. The earlier transfer study can also run from that frozen worktree with `python -m evaluation.score_transfer --raw /path/to/quote-archive`.

```sh
git worktree add --detach ../equity-score-frozen 7e08b0a
python -m evaluation.probability_validation --raw /path/to/quote-archive --scorer-root ../equity-score-frozen
```

### Composite Score

`direction-v2` summarizes the direction of the rules triggered by the available data. Technical indicators, fundamentals, historical valuation, news, options, market context and price levels can supply signals. A-share and Hong Kong news and options currently supply no directional signals. Offline mode evaluates technical and price-level inputs. [Scoring engine](analyzer.py)

Daily indicators use the report’s latest confirmed close. Historical price percentiles compare that close with earlier closes in the window. A window with insufficient coverage or a missing valuation close for the confirmed session gives no percentile or percentile vote. US relative strength compares the stock with SPY over 20 sessions or QQQ over five, using matching session dates throughout. Mainland China and Hong Kong stock reports show local index observations without casting a market-context vote. [Price percentiles](valuation_history.py) · [Market context](market_context.py)

```
raw_score = clip(int(50 + 3 × (bullish_weight − bearish_weight)), 0, 100)
```

Each directional signal contributes its own weight. Neutral observations carry no directional vote. If both sides have at least one signal with weight ≥3, the report flags a strong conflict and keeps the directional tally. This also applies when both signals come from the same dimension. The strong-downtrend rule caps the final score at 45. The multiplier, cap and band boundaries are fixed heuristics. Sector rotation and market-regime readings have separate reports.

### Technical Trend Classification

A close above or below MA50 gives two votes to that side. A ten-observation change in MA50 above +0.5% or below −0.5% gives one vote. The MACD DIF sign can give one more. Equality casts no directional vote. The Bollinger mid-band adds context. A flat price series with a flat MA50 and zero DIF is classified as sideways. [Trend rules](analyzer.py)

### Score-to-Label Mapping

| Final score | Direction shown in the terminal | Direction code |
| --- | --- | --- |
| 80–100 | Strongly bullish · 强偏多 | `STRONG_BULLISH` |
| 60–79 | Bullish · 偏多 | `BULLISH` |
| 40–59 | Neutral · 中性 | `NEUTRAL` |
| 20–39 | Bearish · 偏空 | `BEARISH` |
| 0–19 | Strongly bearish · 强偏空 | `STRONG_BEARISH` |

In per-symbol JSON, `score_evidence` gives the rule version, the weights on each side, `raw_score`, the conflict and trend-cap flags, and `directional_dimensions`. This list contains only dimensions with a nonzero directional contribution. In the same object, `field_coverage` distinguishes an observed field, missing data, an unrequested source and an unsupported source. The value 50 can arise from opposing weights balancing or from no directional votes. Use the two weights and dimension list to tell which occurred. `forecast_status` is `unvalidated`. Compare historical scores only after checking the rule version. Earlier releases used conflict shrinkage and trading-action labels. [Band thresholds](config.py)

The later six-stock US replay made 131 directional calls. At 20 sessions it was correct on 49.62%, compared with 67.18% for always-up on the same calls. The forecast gate failed. The replay used technical signals and price levels. [Protocol](evaluation/protocol.md) · [Results by horizon](evaluation/score_replay.json) · [Forward observation log](evaluation/forward_observations.md)

A separate historical transfer check on GE, IBM, KO and T produced 5,577 directional calls over 2013–2023. Accuracy was 48.13% against 51.84% for always-up on the same observations. The paired difference was −3.71 percentage points, with a 95% interval of −11.20 to +3.32. The score remains a description of triggered rules. [Frozen protocol](evaluation/score_transfer_protocol.md) · [Confusion matrix and per-stock results](evaluation/score_transfer_result.json)

US equity reports also show annualized realized volatility over 20 completed sessions, using dividend- and split-adjusted closes. In the recent ten-stock check, the short-window estimate of volatility over the next 20 sessions had a mean absolute error of 7.29 annualized volatility points versus 6.38 for the one-year baseline. The output field `snapshot.realized_volatility_20d_annualized_pct` describes observed volatility. [Volatility protocol](evaluation/volatility_protocol.md) · [Errors by period](evaluation/volatility_result.json)

The fixed six-stock forward study supports recurring capture, archiving of matured prices, and a single review after 120 entry dates. Progress includes missed and unverifiable observations. [Collection and settlement](evaluation/forward_observations.md) · [Final review protocol](evaluation/forward_review_protocol.md)

To collect the fixed six-stock US cohort, run the following from the project root. The local directory retains each symbol’s capture or rejection.

```sh
python -m evaluation.observe_cohort --directory "$HOME/equity-observations"
```

This command opens an independent local observation journal. The registered trial accepts records from its original pinned collector and journal. [Forward review criteria](evaluation/forward_review_protocol.md)

## Evaluate holdings and personal decisions

Run `python -m evaluation.portfolio_scenarios /path/to/scenarios.json` with RMB market values from one snapshot and dated fractional returns for each listing. Separate lot IDs retain cross-account holdings. The output shows covered P&L, its share of the broker securities total, missing exposure and the reconciliation difference. Whole-account scenario returns require complete marks, cash and reconciled NAV. FX and cash values stay fixed in each scenario. [Input fields and calculation](evaluation/portfolio_scenarios.py) · [Runnable synthetic example](tests/test_portfolio_scenarios.py)

Run `python -m evaluation.decision_pair --help` for the US personal decision ledger. Register starting exposure, intended exposure, dates and fees before reading the report. Record the subsequent decision before entry, including unchanged decisions. Both paths use the same open, close and fee rate. Their modeled return difference excludes execution differences, dividends, taxes, cash interest and slippage. Keep the ledger in a private directory outside the repository. [Commands and timing](evaluation/decision_pair.py) · [Paired outcomes and timing tests](tests/test_decision_pair.py)


## Sector Rotation Algorithm

### Multi-Period Momentum Scoring

$$
\text{Momentum} = 3 \times R_5 + 2 \times R_{20} + R_{60}
$$

$R_n$ is the n-observation percentage price change. Missing periods add no contribution. [`sector_rotation.py`](sector_rotation.py) computes this value alongside separate 5/20/60-period return rankings. The terminal table ranks by 20-period return; the momentum value is not normalized to 0–100.

### Price-Based Market Style Labels

```mermaid
flowchart LR
    BREADTH["20-day Sector Breadth + Mean Return"] --> ON["Risk-On / Risk-Off"]
    SPREAD["Return Dispersion + Cyclical/Defensive Difference"] --> ROT["Rotation"]
```

| Condition | Signal | Interpretation |
|-----------|--------|----------------|
| ≥70% of available sectors rise and mean 20-day return >2% | Risk-On | Broad positive price momentum |
| ≥70% fall and mean 20-day return <−2% | Risk-Off | Broad negative price momentum |
| Return standard deviation >4 percentage points; group mean difference >3 points | Cyclical / defensive rotation | Cyclicals: XLY/XLI/XLE/XLB; defensives: XLP/XLV/XLU |
| Standard deviation >4 points without either group lead | Rotation | Sector dispersion |
| Remaining cases | Neutral | No rule above matched |

The rules run in table order. These labels infer market style from price returns; they do not measure actual fund inflows or outflows.

## Market Regime Detection

The rule combines SPY trend, crossovers, drawdown and volatility with QQQ trend and momentum. It requires both indices to cover the expected completed session, with at least 220 valid SPY closes and 200 QQQ closes. Unusable inputs produce `light="unknown"`, `position_advice=null` and no action checklist. On valid inputs the following allocations are fixed research scenarios. [Market rule](market_status.py) · [Historical timing test](evaluation/market_timing_result.json)

| Market rule score | Regime | Equity weight in the rule |
| --- | --- | ---: |
| ≥5 | Bull trend | 85% |
| 2–4 | Mild bull | 75% |
| −1 to 1 | Consolidation | 60% |
| −4 to −2 | Mild bear | 45% |
| ≤−5 | Bear trend | 30% |

## Review a watchlist on market down days

Run the following command from the repository root. It shows the five largest SPY down days in the last 120 completed US sessions, each supported symbol's adjusted close-to-close return on the same dates, the number that fell together, and 120-session beta against SPY when all prices are available. It keeps unsupported or missing symbols in the report. Use a new private archive directory to preserve the original quotes and analysis.

```sh
python -m evaluation.watchlist_stress --watchlist watchlist.example.json --archive my-stress-review
```

Individual stock reports also include `score_sensitivity`. Each nonzero directional vote is removed in turn, holding other votes and the trend rule fixed. The terminal and JSON list the votes whose removal changes the displayed band or the 20-session direction call. Votes based on the same trailing PE carry a shared source label. [Two frozen historical tests](evaluation/investment_use_protocol.md) · [Downside ranking results](evaluation/stress_persistence_result.json)

Across two post-training periods the regime rule had shallower drawdowns and lower net annualized returns than the fixed allocation. Across 14 pairs of windows on ten historical US large caps the five-day downside ranking trailed 120-day beta. Both missed the predeclared gates. [Evaluation results](AUDIT.md)

## Data Pipeline

```mermaid
flowchart LR
    SYM["Ticker Symbol"] --> DETECT{"detect_market()"}
    DETECT --> |".SS / .SZ"| AK_CN["akshare A-share"]
    DETECT --> |".HK"| AK_HK["akshare HK"]
    DETECT --> |"other"| YF_US["yfinance US"]

    AK_CN --> MERGE["multi_fetcher\nUnified Schema"]
    AK_HK --> MERGE
    YF_US --> MERGE

    MERGE --> VALIDATE["data_validator\nAnomaly Checks"]
    VALIDATE --> ANALYZE["Indicators + Signal Analysis"]
```

The unified history path in `multi_fetcher.py` calls providers directly. Separate helpers in `data_fetcher.py` use `cache.py` with caller-specific TTLs; there is no universal 30-minute cache over this pipeline.

---

## Ticker Symbol Format

| Market | Format | Example |
|--------|--------|---------|
| US | Ticker symbol | `MSFT`, `AAPL`, `NVDA` |
| A-share (Shanghai) | Code + `.SS` | `600519.SS` (Moutai), `601318.SS` (Ping An) |
| A-share (Shenzhen) | Code + `.SZ` | `000858.SZ` (Wuliangye), `300750.SZ` (CATL) |
| Hong Kong | Code + `.HK` | `0700.HK` (Tencent), `9988.HK` (Alibaba) |

### Name Resolution

The system supports mixed input of ticker codes and company names (Chinese / English):

```json
{
  "my_stocks": ["MSFT", "微软", "Tencent", "0700.HK", "茅台"]
}
```

All names are resolved to standard ticker symbols before analysis. Alias dictionary covers 216 entries across US mega-caps, HK blue chips, A-share leaders, and major ETFs.

### Common Tickers Reference

```
US Mega-Caps:
  AAPL  Apple           MSFT  Microsoft       GOOGL Alphabet
  AMZN  Amazon          NVDA  NVIDIA          META  Meta
  TSLA  Tesla

US Notable:
  NFLX  Netflix         AMD   AMD             CRM   Salesforce
  AVGO  Broadcom        ORCL  Oracle          JPM   JPMorgan
  BRK.B Berkshire       V     Visa            COST  Costco

Index / ETF:
  SPY   S&P 500         QQQ   Nasdaq 100      IWM   Russell 2000
  DIA   Dow Jones       ARKK  ARK Innovation  SOXX  Semiconductors

Sector ETFs (rotation tracking):
  XLK   Technology      XLF   Financials      XLE   Energy
  XLV   Healthcare      XLY   Cons. Disc.     XLP   Cons. Staples
  XLI   Industrials     XLB   Materials       XLRE  Real Estate
  XLU   Utilities       XLC   Comm. Services

Hong Kong:
  0700.HK  Tencent      9988.HK  Alibaba      9888.HK  Baidu
  3690.HK  Meituan      1810.HK  Xiaomi       9618.HK  JD.com

A-Share:
  600519.SS  Moutai     000858.SZ  Wuliangye  300750.SZ  CATL
  601318.SS  Ping An    002594.SZ  BYD        600036.SS  CMB
```

---

## Report Structure

### Data Review Card

Scoring starts after daily-bar validation. The report checks required columns, finite positive prices, open and close inside the low–high range, volume and session dates. Invalid data or a clearly stale history produces an error for that symbol. Freshness uses the last expected completed session where the exchange calendar is covered, so a weekend or holiday can legitimately leave the previous close current. Outside calendar coverage, inspect the date and the stated uncertainty. If the provider includes an unfinished current-session row and the latest complete session can be verified, the report uses the complete bar, shows a warning and records the excluded row in `ignored_partial_bar`. Local CSV inputs go through validation as supplied. The terminal and per-symbol JSON retain the quality findings.

Zero volume on a scheduled session or an unconfirmed date gives a warning. Flat bars on a confirmed closure or full-day suspension are identified in the report. A moving price on either is flagged. Indices can have no reported volume. The built-in weekday calendars cover US equities in 2026–2028 and mainland China and Hong Kong equities in 2026. A local CSV can supply `session_status` per row as `trading`, `closed` or `halted`. Outside calendar coverage, an unconfirmed weekday zero stays yellow. Run the offline regression tests with `python -m unittest discover -s tests`.

Displayed at the top of every report for manual comparison with a broker or another source. The program checks anomalies and field consistency; it does not automatically verify prices against an independent provider.

| Field | Description |
|-------|-------------|
| Data Date | Last trading day of fetched data |
| Close Price | Last reported daily close |
| Live Price | Provider quote when available |
| Currency | USD / HKD / CNY |
| Market State | PRE / POST / REGULAR |

### Composite Score

Example interpretation of a 50-point observation. If `bullish_weight` and `bearish_weight` are both zero and `directional_dimensions` is empty, the rules cast no directional votes. If both weights are six, the votes offset. The same number has different supporting observations. In both cases `forecast_status` is `unvalidated`.

### Key Levels

```
Current:  $373.51
R1:       $376.00 (previous high, +0.7%)
R2:       $386.31 (Fibonacci, +3.4%)
S1:       $372.66 (Fibonacci, -0.2%)
S2:       $361.63 (Fibonacci, -3.2%)
S3:       $355.00 (options max pain, -5.0%)

Upside:   break $376 → target $386 → $400
Downside: break $373 → support $362 → $355
R/R:      1.1:1
```

---

## Recommended Workflow

```bash
# 1. Check market regime — green, yellow, or red?
python3 main.py --market-status

# 2. Compare sector price momentum
python3 main.py --sector

# 3. Analyze your watchlist
python3 main.py

# Or run the full pipeline in one command:
python3 main.py --all
```

## Data Sources

| Market | Source | API Key Required |
|--------|--------|:----------------:|
| US | yfinance (Yahoo Finance) | No |
| A-share | akshare (Sina / East Money) | No |
| Hong Kong | akshare (Sina / Tencent) | No |

---

## Project Structure

```
equity-market-monitor/
├── main.py                # Entry point, CLI argument parsing
├── config.py              # Indicator parameters and direction bands
├── watchlist.json         # Watchlist configuration (gitignored)
├── watchlist.example.json # Watchlist template
├── watchlist_loader.py    # Watchlist loader (JSON/TXT + alias resolution)
├── ticker_alias.py        # Name-to-ticker resolution (216 aliases)
├── sector_rotation.py     # Sector momentum: 11 SPDR ETFs, price-based labels
├── market_status.py       # Market regime: trend, momentum, risk rules
├── analyzer.py            # Signal-weight score, conflicts, trend classification
├── indicators.py          # MA / BOLL / RSI / MACD / KDJ computation
├── signals.py             # Signal detection (cross / divergence)
├── patterns.py            # Candlestick pattern recognition
├── report.py              # Rich terminal report rendering
├── levels.py              # Support / resistance / Fibonacci / scenarios
├── fundamentals.py        # US equity fundamentals (PE/PEG/ROE)
├── fundamentals_cn.py     # A-share / HK fundamentals
├── sentiment.py           # News sentiment analysis
├── options_flow.py        # Options flow (P/C ratio, unusual activity)
├── market_context.py      # Benchmark comparison, relative strength
├── valuation_history.py   # Historical valuation percentile
├── data_validator.py      # Daily bar and source quality checks
├── multi_fetcher.py       # Multi-source data dispatcher
├── data_fetcher.py        # Raw data fetching with retry logic
├── cache.py               # Local file cache (caller-specific TTL)
├── local_data.py          # CSV fixtures / synthetic offline demo data
├── alert_config.py        # Alert rule configuration
├── LICENSE                # MIT License
└── README.md              # This file
```

## Troubleshooting

**"Too Many Requests"** — Yahoo Finance rate limit. Wait 15 minutes and retry, or use `--local` for offline testing.

**Data mismatch with broker** — Use the report's data review card and align trading date, session, currency, and adjustment method. Quote delays, pre/post-market fields, and price backfill can affect the comparison; this project has not measured update delays for each field.

**Custom indicator parameters** — Edit `config.py` directly (e.g., `RSI_PERIOD = 9`).

---

## License

MIT License. See [LICENSE](LICENSE).

## Disclaimer

This system is for educational and research purposes only. It does not constitute investment advice. Data is sourced from third-party free APIs and may not be 100% accurate. Past performance does not guarantee future results. Invest at your own risk.

---

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=KAMCHIU-LAB/equity-market-monitor&type=Date)](https://star-history.com/#KAMCHIU-LAB/equity-market-monitor&Date)

If Stock Monitor helps your analysis, consider giving it a ⭐ — it helps more people find this project.
