# 个股方向分的前向观察

在行情报告生成时保存观察，再使用随后发生的价格核对方向。观察覆盖由操作者预先选定的美国交易所上市股票或 ETF。固定股票名单和采集频率，并保留接口失败、漏采、退市和停牌的记录。手动选样的结果仅描述实际入账的样本。

## 记录与状态

从仓库根目录手动采集固定六标的时，优先使用以下命令。每次运行会记录各标的的入账或拒绝理由以及总数。请将观察目录和供应商价格快照保存在仓库之外的私人目录。

```sh
python -m evaluation.observe_cohort --directory "$HOME/equity-observations"
python -m evaluation.forward_observations status --db "$HOME/equity-observations/direction-v2.sqlite3"
```

需要记录自选标的时，使用以下命令。`--symbol` 可重复使用，目标目录须已创建。

```sh
python main.py -s AAPL SPY --json | python -m evaluation.forward_observations capture --db "$HOME/equity-observations/custom.sqlite3" --report - --symbol AAPL --symbol SPY
python -m evaluation.forward_observations status --db "$HOME/equity-observations/custom.sqlite3"
```

示例从标准输入读取报告，也可使用 `--report 报告文件路径`。每个标的必须来自真实接口，具有成功计算的 `direction-v2` 描述分与完整的投票、字段覆盖和数据质量结果。账本保存 `ok` 或 `warning` 质量状态，具体警告可在原始报告中核对。每次自选采集在单一数据库事务内执行，任一标的不合格，整个批次保持原状。

记录端从本机 UTC 时钟取得时间。报告时间须处于此前十分钟内。日线必须是报告生成和入账时均已发布的最新常规交易日日线，按收市后 30 分钟判断。盘中接口若附有当日尚未收盘的日线，主程序在核实上一已完成交易日且通过行情复验时会排除当日记录，在 `ignored_partial_bar` 中保存排除日期。账本可接受该笔带警告的报告，但仍核对报告及入账两时点的最新已发布日线；若无法核实，须在日线发布后重新取数。交易日及提前收盘时间沿用项目内已核对的 2026–2028 年美股日历。 [美股交易日历](../index_market_sessions.py)

第一笔可执行价格取严格晚于入账时间的首个常规交易日开盘价。在开盘时刻或盘中入账，起算点是下一交易日开盘。每个规则版本、标的和行情日只能记录一条，每个版本和标的对应同一可执行开盘也只能记录一条。在捕获时限内重试完全相同的报告时计为 `identical`。不同报告争用同一条目时，命令会报错。

SQLite 保存报告时间、入账时间、行情日、预定开盘日、分数、多空权重、规则版本、覆盖明细、质量状态和整条报告的 SHA-256。账本使用本机时钟和本地文件权限。第三方独立核验需另行保存原始报告、提供方快照和可信时间记录。

## 用后续价格结算

准备 UTF-8 CSV，列为 `symbol,date,open,close`。日期为美东常规交易日，整个文件应处于日历覆盖期内。同一标的和日期只能出现一次。开盘、收盘必须采用同一供应商、同一币种（USD）、同一拆股调整基准，口径为价格回报，不计分红。若带有 `high,low,volume` 列，程序还会核对价格范围和成交量。缺乏可核对的调整依据时，保留为待结算。

清单 `prices-manifest.json` 保存价格快照的指纹与来源。按实际来源填写 `source` 和 `adjustment_evidence`，然后用 `shasum -a 256 prices.csv` 获取 CSV 文件的 SHA-256。

```json
{
  "source": "<供应商、数据版本或可复核的快照出处>",
  "adjustment_evidence": "<供应商关于开盘和收盘同口径处理拆股的说明或处理记录>",
  "csv_sha256": "<prices.csv 的 SHA-256>",
  "price_basis": "split_adjusted_ohlc",
  "session": "regular",
  "currency": "USD"
}
```

```sh
python -m evaluation.forward_observations settle --db "$HOME/equity-observations/direction-v2.sqlite3" --prices prices.csv --manifest prices-manifest.json
```

每个观察分别追踪第 1、5、20 个交易日收盘相对首个可执行开盘的涨跌。该周期内的每个交易日都要有可用价格，最后一个交易日须已完成并经过 30 分钟发布等待期。窗口未到期记为 `pending`，到期但缺少价格记为 `awaiting_prices`。缺少股票交易记录、临时停市等情况会列出缺失日期。若后来报价与旧结算不一致，程序保留首次结算和原件。涉及修订日或无法复核原价的新窗口会单列待核对，同一股票其余证据完整的窗口继续结算。供应商整套历史基准调整时，请保留原快照和修订说明。

## 对照指标

正式账本的 `status`、`refresh_forward` 和归档摘要日常只报告覆盖数量、缺价和修订冲突。命中统计由期末审核入口在冻结时点产生。独立研究账本可在显式指定不同的数据库文件后使用 `--diagnostics` 查看其指标。方向标准为 ≥60 判涨、低于 40 判跌，中间档保持中性。

结果始终带 `forecast_status=unvalidated`。同一标的相邻日期可能共享未来价格窗口，多只股票也可能同向波动。扩大样本量不自动提供独立验证或交易收益证据。该入口仅记录与结算，数据获取、授权来源和采集时段由操作者决定。

## 运行固定六股的连续验证

同一条命令适合手动运行或由本机日程触发。DIR 是存有首批原始报告和正式账本的私有目录，FROZEN_REPO 是首批评分程序的干净、固定版本。先在当前项目根目录设置这两个路径。启动前核对运行环境能读取两个目录。

```sh
python -m evaluation.forward_cycle --directory "$DIR" --capture-repo "$FROZEN_REPO"
python -m evaluation.review_forward --directory "$DIR"
```

每次循环按美东交易时段检查名单，重复运行保留已登记的观察；收市日线发布后或下一交易日开盘前补采。到期行情取自 Yahoo 常规时段的开盘、收盘价和公司行动，原始响应和派生 CSV 均归档并校验哈希。在某只股票缺价或供应商修订历史时，会留下待核验记录，其他股票仍可继续。只运行到期价格刷新可用 `python -m evaluation.refresh_forward --directory "$DIR"`。

进度写入 DIR 下的 `forward-status.md` 和 `forward-latest.json`。状态只显示观察和结算数量。按冻结日历，最后入场日为 2027-06-01，最后一个 20 日标签在 2027-06-29 收盘后到期，补价截止及唯一正式审核时点为 2027-07-07 16:30 美东时间。期末证据与判定保存在 `reviews/`；循环另存 `forward-final.json`，之后停止采集和结算。运行依赖电脑登录、行情连接与可用的本地档案。[完整冻结规则](forward_review_protocol.md)
