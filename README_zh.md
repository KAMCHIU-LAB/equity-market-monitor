# Equity Market Monitor · 多维股票技术分析系统

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)
[![Stars](https://img.shields.io/github/stars/KAMCHIU-LAB/equity-market-monitor?style=social)](https://github.com/KAMCHIU-LAB/equity-market-monitor)

[English](README.md) | **简体中文**

面向 **美股 / A股 / 港股** 三大市场的规则分析引擎。汇总技术面、基本面、历史估值、新闻、期权、大盘对标和关键价位信号生成评分；数据检查、行业轮动和大盘状态报告提供辅助信息与核验提示。

个股报告基于 Python 3.10+、yfinance 和 akshare，无需 API Key。前向观察和个人决策对照按需使用本地 SQLite。

评分是规则汇总，不是校准后的概率或经验证的收益预测。数据检查范围与方法限制见[数据质量说明](AUDIT.md)。

## 快速开始

### 安装依赖

以下命令适用于 macOS 或 Linux 上的 Python 3.10+。

```bash
git clone https://github.com/KAMCHIU-LAB/equity-market-monitor.git
cd equity-market-monitor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 配置自选股

在项目根目录创建 `watchlist.json`(或运行 `python main.py --init-watchlist` 自动生成):

```json
{
  "_说明": "以 _ 开头的字段是注释,不会被加载",
  "core_index": ["SPY", "QQQ", "IWM"],
  "mag7": ["MSFT", "AAPL", "NVDA", "GOOGL", "AMZN", "META", "TSLA"],
  "hk": ["0700.HK", "9988.HK"]
}
```

支持股票代码与中英文名称混输(由 `ticker_alias.py` 自动解析)。

也支持纯文本格式 `watchlist.txt`:每行一个代码,`#` 开头为注释。

### 运行

```bash
python main.py                         # watchlist.json → watchlist.txt → config.py 默认列表
python main.py -s MSFT GOOGL AAPL      # 只分析指定股票
python main.py -s MSFT --json          # JSON 格式结果
python main.py --watchlist mylist.json # 指定 JSON/TXT 自选股文件
python main.py -s MSFT --local         # 离线样例演示
python main.py -s MSFT --interval 60   # 每 60 分钟自动刷新
python main.py --sector                # 行业轮动排名
python main.py --market-status         # 大盘状态灯
python main.py --all                   # 一键全量分析
```

`--local` 读取 `.cache/<symbol>.csv`，缺少文件时生成合成样例。这两种模式均跳过外部个股数据。`data_mode` 区分行情接口 `provider`、本地 CSV `local_csv` 和合成样例 `synthetic`。缺少来源标记的旧文件也归为 `local_csv`，需要单独核实来源及复权口径。`--sector`、`--market-status`、`--all` 需要联网，单独运行。

个股 JSON 按标的返回结果。发布当前分数需要有效且足够新的日线，以及至少 60 条可用观测。行情无效、历史不足或确认全天停牌时，分别返回 `score_status=invalid_data`、`insufficient_history` 或 `suspended`，并省略 `score`。完成评分的标的标记为 `score_status=descriptive`，可据 `bar_date`、`observed_at` 和逐票 `signal_votes` 核对日期与方向权重。同一批次的其他标的仍可出结果。比较分数前先看[方向分档](#评分与标签映射)和 [`score_evidence`](analyzer.py)。

默认的 `watchlist.json`、`watchlist.txt` 和 `.cache/` 已被 gitignore 排除。自定义名称的自选股文件及导出报告不会自动排除；提交或分享前应检查是否包含私人持仓。

---

## ✨ 核心亮点

- 🌏 **三市场一体** —— 美股走 yfinance,A股/港股走 akshare,按代码格式自动识别市场,无需手动配置
- 📐 **按信号权重评分** —— 汇总多空信号权重；行业轮动、大盘状态与数据检查独立展示
- 🚦 **大盘红绿灯** —— 基于 SPY/QQQ 趋势、动量与风险规则，输出绿/黄/红状态
- 🔄 **行业轮动雷达** —— 11 个 SPDR 行业 ETF 多周期涨幅与动量 + 基于价格的 Risk-On/Off 标签
- 🀄 **中英文名直接输入** —— `"茅台"`、`"腾讯"`、`"Microsoft"` 都能自动解析成股票代码(内置 216 个别名)
- 📊 **终端报告** —— 数据核对卡、关键价位推演、信号冲突预警；支持 JSON 格式结果

---

## 系统架构

```mermaid
flowchart LR
    Entry["main.py · 命令行或自选股"] --> Mode{"运行模式"}
    Mode -->|个股分析| Symbols["watchlist_loader / ticker_alias"]
    Symbols -->|联网| Online["multi_fetcher · 美股、A 股或港股行情"]
    Symbols -->|--local| Local["local_data · CSV 或模拟行情"]
    Online --> Compute["指标、数据核对与信号"]
    Local --> Compute
    Online --> Extra["各市场可用的数据与信号"]
    Extra --> Score["levels / analyzer · 关键价位与规则评分"]
    Compute --> Score
    Score --> Output["Rich 终端报告或标准输出中的 JSON"]
    Mode -->|大盘状态或行业轮动| Market["market_status / sector_rotation"]
    Market --> Output
    Compute -->|行情无效或不足| Output
    WL["自选股和 SPY 复权行情"] --> DOWNS["evaluation/watchlist_stress.py"] --> MATRIX["同跌日期与逐股收益"]
    POS["持仓市值与历史行情变动"] --> RISK["portfolio_scenarios.py 的逐笔人民币贡献"]
    Output --> PAIR["decision_pair.py 对照原计划与读报告后的决定"]
```

| 层次 | 职责 |
|---|---|
| 入口与调度 | [main.py](main.py) 通过 [watchlist_loader.py](watchlist_loader.py) 和 [ticker_alias.py](ticker_alias.py) 读取命令行代码或自选股。`--all` 依次运行大盘状态、行业轮动和个股分析。 |
| 数据适配 | [multi_fetcher.py](multi_fetcher.py) 统一历史行情格式。美股使用 yfinance，A 股和港股使用 akshare。[local_data.py](local_data.py) 提供个股离线演示。实时大盘和行业轮动需联网。 |
| 分析与输出 | [data_validator.py](data_validator.py) 提供数据核对，[levels.py](levels.py) 计算关键价位，[analyzer.py](analyzer.py) 汇总技术信号和各市场可用信号。[report.py](report.py) 渲染终端报告。使用 `--json` 时，每个执行阶段分别在标准输出中打印一份 JSON。 |

[requirements.txt](requirements.txt) 列出 pandas、NumPy、SciPy、Rich 和数据源客户端等 Python 依赖。各数据读取辅助函数按需使用本地缓存。参见[数据流水线](#数据流水线)和[数据质量审计](AUDIT.md)了解缓存行为与评分的适用范围。

## 评分模型

### 个股方向分可以信到什么程度？

在报告里查看 `evidence_robustness`，可以看到逐票移除、去掉整个投票维度、或合并去掉依赖同一已标注输入的票后，20 个交易日的方向分档是否改变。例如，技术指标和相对强弱可以共用个股日线，两条估值规则也可能共用同一项滚动市盈率。每次移除都保留当日的趋势条件，另列仅取消趋势封顶的结果。报告同时列出未标注来源的票数、输入覆盖和质量告警。「所测档位不变」只覆盖这些演算。实时报告的上涨概率字段 `forecast_probability` 保持空值。

在四只训练股的 7,941 个样本上，三个分档估出的上涨概率落在 50.1% 到 51.4% 之间。把这些数值固定后，换另外六只美股，分别在两个较晚时段检验。下表为概率与实际结果的平均平方误差（Brier），数值越低越好。

| 验证时段 | 可比较的股票日 | 评分分档预测 | 固定用训练期上涨率 | 用该股最近 252 个已到期结果的上涨率 |
|---|---:|---:|---:|---:|
| 2021–2023 | 4,377 | 0.24919 | 0.24929 | 0.26003 |
| 2024 至 2026-12-04 | 4,287 | 0.24882 | 0.24908 | 0.25755 |

四项误差改善的配对 95% 区间全部包含零。较近时段内，60 分及以上的实际上涨比例为 57.08%，低于 40 分的反而是 60.44%。这项历史检验覆盖存续美国大盘股的技术面与关键价位，相邻股票日的 20 日结果会重叠。[检验方案](evaluation/probability_validation_protocol.md) · [各档计数、误差与区间](evaluation/probability_validation_result.json)

在项目根目录运行下列命令，可用随仓库发布的方向分、涨跌标记与历史计数，离线复算训练概率、误差和日期区块置信区间。每次比较使用完全相同的股票和日期。添加 `--block-sensitivity` 可查看更换区块长度后的区间。区块改为 10、40 或 80 个交易日时，两段对固定训练期上涨率的改善区间仍都包含零。

```sh
python -m evaluation.verify_probability_result
```

从原始价格重跑时，需要完整 Git 克隆及 11 份与公示哈希一致的行情归档。下面的历史版本包含冻结评分源码。之前的四股迁移检验也可在该历史工作树内运行 `python -m evaluation.score_transfer --raw /path/to/quote-archive`。

```sh
git worktree add --detach ../equity-score-frozen 7e08b0a
python -m evaluation.probability_validation --raw /path/to/quote-archive --scorer-root ../equity-score-frozen
```

### 综合评分

`direction-v2` 描述现有数据触发的规则偏向。技术面、基本面、历史估值、新闻、期权、市场背景和关键价位均可提供信号。沪深港股的新闻和期权目前不贡献方向信号。离线模式评估技术面和关键价位。[评分实现](analyzer.py)

个股日线指标以报告采用的最近已完成交易日为准。计算历史价格分位时，用该日收盘与此前窗口的收盘比较。历史覆盖不足或缺少当日估值收盘，相应分位留空、贡献零票。美股相对强弱按完全相同的交易日比较个股和 SPY（20 个交易日）或 QQQ（5 个交易日）。沪深港股的市场背景仅展示当地指数观察值。[价格分位](valuation_history.py) · [市场背景](market_context.py)

```
原始分 = 将 int(50 + 3 × (看多权重合计 − 看空权重合计)) 限制在 0–100
```

每条方向信号按自身权重计票，中性观察贡献零票。多空双方各有至少一条权重 ≥3 的信号时，报告标出强冲突，方向分仍按净权重计算。同一维度内部也可以触发冲突。「强势下跌」触发独立的 45 分上限。系数、上限和分档阈值均为固定规则。行业轮动、大盘状态另有独立报告。

### 技术趋势分类

收盘高于或低于 MA50 时，相应方向获两票。MA50 相隔十个观测的变化超过 +0.5% 或低于 −0.5% 时，相应方向获一票。MACD DIF 的正负可再贡献一票。相等时记零票。布林中轨位置作为补充信息。价格持续不变、MA50 走平且 DIF 为零时，趋势归为横盘。[趋势实现](analyzer.py)

### 评分与标签映射

| 最终分数 | 方向标签 | 方向代码 |
| --- | --- | --- |
| 80–100 | 强偏多 | `STRONG_BULLISH` |
| 60–79 | 偏多 | `BULLISH` |
| 40–59 | 中性 | `NEUTRAL` |
| 20–39 | 偏空 | `BEARISH` |
| 0–19 | 强偏空 | `STRONG_BEARISH` |

个股 JSON 的 `score_evidence` 列出规则版本、多空权重、原始分 `raw_score`、强冲突和趋势封顶标记。`directional_dimensions` 仅列出实际贡献非零方向权重的维度。同一对象中的 `field_coverage` 分别标记已返回字段、缺少数据、未请求及当地市场不支持的来源。50 分既可能来自多空权重抵消，也可能是没有任何方向票，结合两侧权重和维度列表即可区分。`forecast_status` 为 `unvalidated`。历史对照须核对规则版本，旧版采用冲突缩分和买卖标签。[分档阈值](config.py)

美股后段六只股票回放共发出 131 次方向判断，20 日命中率为 49.62%，对同一批样本恒判上涨的命中率为 67.18%。本次技术面与关键价位回放未通过预测门槛。[回放协议](evaluation/protocol.md) · [各周期结果](evaluation/score_replay.json) · [前向观察记录](evaluation/forward_observations.md)

另外四只股票 GE、IBM、KO、T 在 2013–2023 年产生 5,577 次判断，命中率为 48.13%，同批恒判上涨为 51.84%。配对差为 −3.71 个百分点，95% 区间为 −11.20 至 +3.32 个百分点。方向分继续用于解释触发的规则。[冻结协议](evaluation/score_transfer_protocol.md) · [混淆矩阵与各股结果](evaluation/score_transfer_result.json)

美股个股报告另列过去 20 个已完成交易日的已实现年化波动率，使用含拆股与现金分配调整的收盘价。在 10 只股票的近期回放中，短窗口估计未来 20 日波动的平均绝对误差为 7.29 个年化波动百分点，一年基线为 6.38。字段 `snapshot.realized_volatility_20d_annualized_pct` 只描述已发生波动。[波动检验协议](evaluation/volatility_protocol.md) · [分期误差](evaluation/volatility_result.json)

固定六股前向观察可持续采集、自动归档到期价格，并在 120 个入场日之后进行一次完整审核。进度包含漏采和不可核验的样本。运行方式见[前向采集与结算](evaluation/forward_observations.md)及[期末审核协议](evaluation/forward_review_protocol.md)。

固定六只美股的前向采集命令会在本地目录保存各标的的入账或拒绝结果。

```sh
python -m evaluation.observe_cohort --directory "$HOME/equity-observations"
```

该命令可建立独立的本地观察账本。已登记的前向试验仅采纳原始冻结采集器及账本中符合条件的记录。[前向审核条件](evaluation/forward_review_protocol.md)

## 用实际持仓和决定检验工具

把同一天的持仓人民币市值与一个历史情景的逐只涨跌幅交给 `python -m evaluation.portfolio_scenarios /path/to/scenarios.json`。每笔持仓都有独立编号，同一上市证券可跨账户合并解读。输出包含已覆盖盈亏、占券商证券小计的比例、缺行情的金额和对账尾差。只有现金、证券和净值均核齐时才输出全账户情景收益。各情景固定汇率和现金价值。[输入字段与计算](evaluation/portfolio_scenarios.py) · [可运行的虚构示例](tests/test_portfolio_scenarios.py)

运行 `python -m evaluation.decision_pair --help` 查看美股个人决策对照命令。阅读报告前登记原计划、起始仓位、交易窗口和费用，读后在入场前登记决定；维持原计划也保留。两条路径按相同开盘、收盘和交易费率估值。结果表示仓位决定在这些假设下带来的收益差，实际成交、股息、税费、现金利息及滑点需另核。账本请放在仓库外的个人目录。[命令与时间规则](evaluation/decision_pair.py) · [对照与迟录测试](tests/test_decision_pair.py)


## 行业轮动算法

### 多周期动量评分

$$
\text{Momentum} = 3 \times R_5 + 2 \times R_{20} + R_{60}
$$

$R_n$ 为 n 个观测间隔的价格涨跌幅百分比，缺失周期不计入。[`sector_rotation.py`](sector_rotation.py) 同时计算此数值及独立的 5/20/60 周期涨幅排名。终端表格按 20 周期涨幅排序；动量值未归一化至 0–100。

### 基于价格的市场风格标签

```mermaid
flowchart LR
    BREADTH["20日板块涨跌广度与平均收益"] --> ON["Risk-On / Risk-Off"]
    SPREAD["收益离散度与周期/防御组差值"] --> ROT["轮动"]
```

| 条件 | 信号 | 解读 |
|------|------|------|
| 可用板块中 ≥70% 上涨，且 20 日平均涨幅 >2% | Risk-On | 广泛正向价格动量 |
| ≥70% 下跌，且 20 日平均涨幅 <−2% | Risk-Off | 广泛负向价格动量 |
| 涨跌幅标准差 >4 个百分点，且组间均值差 >3 个百分点 | 转向周期 / 防御 | 周期组 XLY/XLI/XLE/XLB；防御组 XLP/XLV/XLU |
| 标准差 >4 个百分点，且两组均未达到上述领先条件 | 轮动 | 板块分化 |
| 其余情况 | 中性 | 未命中以上规则 |

规则按表格顺序判断。这些标签根据价格收益推断市场风格，并未测量实际资金流入或流出。

## 大盘状态灯

规则综合 SPY 的均线位置、斜率、交叉、回撤和波动，以及 QQQ 的均线位置与动量。两只指数都要覆盖最近应有的完整交易日，SPY 至少有 220 根有效收盘价，QQQ 至少有 200 根。输入不足时返回 `light="unknown"`、`position_advice=null`，操作清单为空。行情齐全时，下表百分比用于规则研究。[大盘算法](market_status.py) · [仓位择时回测](evaluation/market_timing_result.json)

| 大盘分数 | 状态 | 规则中的股票仓位 |
| --- | --- | ---: |
| ≥5 | 牛市趋势 | 85% |
| 2 至 4 | 温和偏多 | 75% |
| −1 至 1 | 震荡 | 60% |
| −4 至 −2 | 温和偏空 | 45% |
| ≤−5 | 熊市趋势 | 30% |

## 自选股在大盘下跌日的表现

在项目根目录运行下列命令。报告取最近 120 个已完成美股交易日中 SPY 跌幅最大的五天，逐只列出自选股同期复权收盘收益、同跌家数及完整 120 日相对 SPY 的 β。缺少行情或超出美股范围的标的单列。指定新的私人目录即可保存行情原件、结果和中文报告。

```sh
python -m evaluation.watchlist_stress --watchlist watchlist.example.json --archive my-stress-review
```

个股报告的 `score_sensitivity` 逐次移除一条实际方向票，保持其他票和趋势封顶规则固定。终端和 JSON 会列出哪些票的移除会改变显示档位或 20 日看多、看空判断。共用同一滚动市盈率的两条规则注明相同来源。[两项冻结检验](evaluation/investment_use_protocol.md) · [风险排序回测](evaluation/stress_persistence_result.json)

在两段独立于训练期的历史样本中，五档仓位规则回撤较浅，费后年化收益均低于固定仓位对照。十只历史大盘股的 14 对窗口中，五日跌幅预测后续风险排序的表现低于 120 日 β。两项规则都未达到事前门槛。[验收结果](AUDIT.md)

## 数据流水线

```mermaid
flowchart LR
    SYM["股票代码"] --> DETECT{"detect_market()"}
    DETECT --> |".SS / .SZ"| AK_CN["akshare A股"]
    DETECT --> |".HK"| AK_HK["akshare 港股"]
    DETECT --> |"其他"| YF_US["yfinance 美股"]

    AK_CN --> MERGE["multi_fetcher\n统一数据结构"]
    AK_HK --> MERGE
    YF_US --> MERGE

    MERGE --> VALIDATE["data_validator\n异常筛查"]
    VALIDATE --> ANALYZE["指标与信号分析"]
```

`multi_fetcher.py` 的统一历史行情入口直接调用供应商。`data_fetcher.py` 中的其他辅助函数使用 `cache.py`，TTL 由调用方决定；上述流水线没有统一的 30 分钟缓存层。

---

## 股票代码格式

| 市场 | 格式 | 示例 |
|------|------|------|
| 美股 | 直接写代码 | `MSFT`, `NVDA`, `AAPL` |
| A股(上海) | 代码 + `.SS` | `600519.SS` (茅台), `601318.SS` (平安) |
| A股(深圳) | 代码 + `.SZ` | `000858.SZ` (五粮液), `300750.SZ` (宁德) |
| 港股 | 代码 + `.HK` | `0700.HK` (腾讯), `9988.HK` (阿里) |

### 名称解析

支持代码与公司名称混合输入(中文/英文均可):

```json
{
  "my_stocks": ["MSFT", "微软", "Tencent", "0700.HK", "茅台"]
}
```

所有名称在分析前都会被解析为标准股票代码。别名库覆盖美股巨头、港股蓝筹、A股龙头和主流 ETF,共 216 条。

### 常用代码速查

```
美股巨头:
  AAPL  苹果          MSFT  微软          GOOGL Alphabet
  AMZN  亚马逊        NVDA  英伟达        META  Meta
  TSLA  特斯拉

美股其他:
  NFLX  奈飞          AMD   AMD           CRM   Salesforce
  AVGO  博通          ORCL  甲骨文        JPM   摩根大通
  BRK.B 伯克希尔      V     Visa          COST  好市多

指数 / ETF:
  SPY   标普500       QQQ   纳指100       IWM   罗素2000
  DIA   道琼斯        ARKK  ARK创新       SOXX  半导体

行业 ETF(轮动跟踪):
  XLK   科技          XLF   金融          XLE   能源
  XLV   医疗          XLY   可选消费      XLP   必需消费
  XLI   工业          XLB   材料          XLRE  房地产
  XLU   公用事业      XLC   通信服务

港股:
  0700.HK  腾讯       9988.HK  阿里巴巴   9888.HK  百度
  3690.HK  美团       1810.HK  小米       9618.HK  京东

A股:
  600519.SS  贵州茅台  000858.SZ  五粮液  300750.SZ  宁德时代
  601318.SS  中国平安  002594.SZ  比亚迪  600036.SS  招商银行
```

---

## 报告结构

### 数据核对卡

评分前逐行校验日线，检查必需字段、四价的有限性与正值、开收盘价的日内范围、成交量及交易日期。输入无效或明显过期时，该标的返回错误。交易日历覆盖期内按最近应收市的交易日检查时效，因此周末或假日期间上一交易日收盘仍可有效。日历覆盖以外，应查看日期及报告中的不确定性说明。行情源若附上当日尚未完成的日线，在能核实最近完整交易日时，报告使用完整日线、标出警告并通过 `ignored_partial_bar` 记录排除的当日记录。本地 CSV 按原始输入校验。终端和个股 JSON 均保留校验结果。

交易日零成交量、交易状态未确认时的零成交量均标黄。已确认休市或全天停牌的平价零量会注明原因，同样情形若有日内价格波动则标黄。指数可能没有对应成交量。内置工作日日历覆盖美股 2026–2028 年、沪深港股 2026 年。本地 CSV 可用逐行 `session_status` 标记 `trading`、`closed` 或 `halted`。覆盖期外的工作日若无法确认状态，零成交量仍标黄。离线回归命令为 `python -m unittest discover -s tests`。

每份报告顶部展示，供人工与券商或另一来源核对。程序执行异常筛查及字段一致性检查，并未自动与独立供应商核验价格。

| 字段 | 说明 |
|------|------|
| 数据日期 | 拉取数据的最后交易日 |
| 收盘价 | 数据源结算价 |
| 实时价 | 实时报价(盘前/盘后可能与收盘价不同) |
| 货币 | USD / HKD / CNY |
| 市场状态 | 盘前 / 盘后 / 盘中 |

### 综合评分

以 50 分为例。若 `bullish_weight` 和 `bearish_weight` 都为零且 `directional_dimensions` 为空，代表没有触发方向信号。若两侧权重都为 6，则是多空意见互相抵消。两者的分数相同，依据不同。两种情况下的 `forecast_status` 均为 `unvalidated`。

### 关键价位

```
Current:  $373.51
R1:       $376.00 (前高, +0.7%)
R2:       $386.31 (斐波那契, +3.4%)
S1:       $372.66 (斐波那契, -0.2%)
S2:       $361.63 (斐波那契, -3.2%)
S3:       $355.00 (期权最大痛点, -5.0%)

Upside:   突破 $376 → 目标 $386 → $400
Downside: 跌破 $373 → 支撑 $362 → $355
R/R:      1.1:1
```

---

## 推荐工作流

```bash
# 1. 先看大盘状态 —— 绿灯、黄灯还是红灯?
python3 main.py --market-status

# 2. 比较板块价格动量
python3 main.py --sector

# 3. 分析你的自选股
python3 main.py

# 或者一条命令跑完全部:
python3 main.py --all
```

## 数据源

| 市场 | 数据源 | 需要 API Key |
|------|--------|:----:|
| 美股 | yfinance (Yahoo Finance) | 否 |
| A股 | akshare (新浪 / 东方财富) | 否 |
| 港股 | akshare (新浪 / 腾讯) | 否 |

---

## 项目结构

```
equity-market-monitor/
├── main.py                # 入口,命令行解析
├── config.py              # 指标参数、方向分档阈值
├── watchlist.json         # 自选股配置(已 gitignore)
├── watchlist.example.json # 自选股模板
├── watchlist_loader.py    # 自选股加载器(JSON/TXT + 别名解析)
├── ticker_alias.py        # 名称→代码解析(216 个别名)
├── sector_rotation.py     # 行业动量:11 个 SPDR ETF、价格规则标签
├── market_status.py       # 大盘状态:趋势、动量与风险规则
├── analyzer.py            # 信号权重评分、冲突检测、趋势分类
├── indicators.py          # MA / BOLL / RSI / MACD / KDJ 计算
├── signals.py             # 信号检测(金叉死叉 / 背离)
├── patterns.py            # K线形态识别
├── report.py              # Rich 终端报告渲染
├── levels.py              # 支撑 / 阻力 / 斐波那契 / 情景推演
├── fundamentals.py        # 美股基本面 (PE/PEG/ROE)
├── fundamentals_cn.py     # A股 / 港股基本面
├── sentiment.py           # 新闻情绪分析
├── options_flow.py        # 期权资金流 (P/C 比率、异常活动)
├── market_context.py      # 大盘对标、相对强度
├── valuation_history.py   # 历史估值分位
├── data_validator.py      # 日线行情与数据源校验
├── multi_fetcher.py       # 多数据源分发器
├── data_fetcher.py        # 原始数据拉取(含重试)
├── cache.py               # 本地文件缓存(TTL 由调用方决定)
├── local_data.py          # CSV 样例 / 合成离线演示数据
├── alert_config.py        # 告警规则配置
├── LICENSE                # MIT 许可证
└── README.md              # 项目文档
```

## 常见问题

**"Too Many Requests"** —— Yahoo Finance 频率限制。等 15 分钟重试,或用 `--local` 离线模式测试。

**数据与券商软件对不上** —— 查看报告顶部的数据核对卡，并对齐交易日、时段、货币与复权口径。报价延迟、盘前/盘后字段和数据回填均可能影响比较；本项目未测定各字段的更新延迟。

**自定义指标参数** —— 直接编辑 `config.py`(例如 `RSI_PERIOD = 9`)。

**A股/港股数据** —— 由 akshare 提供,免费无需注册。单只股票拉取失败不影响其他标的分析。

---

## 许可证

MIT License,详见 [LICENSE](LICENSE)。

## 免责声明

本系统仅供学习和研究使用,不构成任何投资建议。数据来自第三方免费 API,不保证 100% 准确。历史表现不代表未来收益,投资有风险,入市需谨慎。

---

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=KAMCHIU-LAB/equity-market-monitor&type=Date)](https://star-history.com/#KAMCHIU-LAB/equity-market-monitor&Date)

如果 Stock Monitor 对你的分析有帮助,欢迎点个 ⭐,让更多人发现这个项目。
