"""
综合报告输出模块
=================
仿富途牛牛的多维分区报告：热点事件、交易情况、财报分析、技术指标、关键价位。
"""

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.text import Text
from rich import box

from analyzer import get_recommendation

console = Console()
_cur = "$"  # module-level currency symbol, set by generate_report
_DATA_SOURCE_LABELS = {"synthetic": "模拟行情", "local_csv": "本地 CSV", "provider": "行情接口"}
_PROTOCOL_20D_LABELS = {"up": "看多", "down": "看空", "neutral": "无判断"}
_ROBUSTNESS_LABELS = {
    "no_votes": "无方向票",
    "band_sensitive": "档位有变化",
    "unchanged_in_tested_cases": "所测档位不变",
}


def _score_color(score: int) -> str:
    if score >= 80: return "bright_green"
    elif score >= 60: return "green"
    elif score >= 40: return "yellow"
    elif score >= 20: return "red"
    return "bright_red"


def _sig_type_icon(t: str) -> str:
    return {"bullish": "🟢", "bearish": "🔴", "neutral": "🟡"}.get(t, "⚪")


def _sig_type_color(t: str) -> str:
    return {"bullish": "green", "bearish": "red", "neutral": "yellow"}.get(t, "white")


# ═══════════════════════════════════════════════════════════════
#  主报告入口
# ═══════════════════════════════════════════════════════════════

def generate_report(analysis: dict):
    """输出个股方向、触发规则与行情核对信息。"""
    global _cur
    symbol = analysis["symbol"]
    market = analysis.get("market", "us")
    _cur = "¥" if market == "cn" else ("HK$" if market == "hk" else "$")

    _print_banner(symbol, analysis)
    _print_verdict(analysis)
    _print_data_completeness(analysis)

    # 日线字段与质量告警
    qr = analysis.get("quality_report")
    if qr and qr.cross_check_card:
        _print_cross_check_card(qr)

    # 2. 关键价位（支撑/阻力/场景）
    _print_key_levels(analysis.get("levels_data"))

    # 3. 热点事件（新闻情绪）
    _print_news_section(analysis.get("sentiment_data"))

    # 4. 技术指标快照
    _print_technical_snapshot(analysis["snapshot"])

    # 5. 基本面（估值/增长/盈利/分析师）
    _print_fundamental_section(analysis.get("fundamental_data"))

    # 6. 期权资金
    _print_options_section(analysis.get("options_data"))

    # 7. 市场背景
    _print_market_context(analysis.get("context_data"))

    # 7.5 历史估值分位
    _print_valuation_history(analysis.get("valuation_data"))

    # 8. 多空信号汇总
    _print_signals_by_dimension(analysis.get("signals_by_dimension", {}))

    # 9. 信号冲突警告
    _print_conflicts(analysis.get("conflicts", []))


def generate_summary_table(results: dict[str, dict]):
    """汇总每个标的的描述性读数，保留其依据差异。"""
    excluded = {}
    table = Table(box=box.ROUNDED, border_style="cyan",
                  caption="方向分反映触发的规则。各标的参与计算的信息可能不同。")
    for heading in ("代码 / 来源", "价格", "5日", "方向分", "规则偏向", "有效方向维度", "强冲突", "20 日档位检验"):
        table.add_column(heading)

    for sym, a in results.items():
        if "error" in a or a.get("score") is None:
            excluded[sym] = a.get("error") or "缺少可用评分"
            continue
        source = _DATA_SOURCE_LABELS.get(a.get("data_mode"), "来源未记录")
        identity = Text(f"{sym}\n{source}")
        currency = {"cn": "¥", "hk": "HK$"}.get(a.get("market"), "$")
        snapshot = a["snapshot"]
        change = snapshot.get("change_5d")
        score = a["score"]
        evidence = a.get("score_evidence", {})
        dimension_count = len(evidence["directional_dimensions"]) if "directional_dimensions" in evidence else None
        conflict = "有" if evidence.get("strong_conflict") else "无"
        robustness = a.get("evidence_robustness") or {}
        if (robustness.get("scope") or {}).get("data_quality_status") == "warning":
            identity.append(" · 质量告警", style="yellow")
        table.add_row(identity,
                      f"{currency}{snapshot['price']:.2f}" if snapshot.get("price") is not None else "—",
                      f"{change:+.1f}%" if change is not None else "—",
                      f"[{_score_color(score)}]{score}[/]",
                      a["recommendation"][1] if evidence else "旧版规则",
                      str(dimension_count) if dimension_count is not None else "—",
                      conflict if evidence else "—",
                      _ROBUSTNESS_LABELS.get(robustness.get("status"), "—"))
    table.title = f"自选股方向对比 · 已评分 {len(results) - len(excluded)}/{len(results)}"
    console.print(table if table.rows else Text(table.title, style="bold cyan"))
    for sym, reason in excluded.items():
        console.print(Text(f"未纳入对比 · {sym}：{reason}", style="yellow"))


# ═══════════════════════════════════════════════════════════════
#  各分区
# ═══════════════════════════════════════════════════════════════

def _print_banner(symbol: str, analysis: dict):
    from data_validator import generate_health_banner

    name = (analysis.get("fundamental_data") or {}).get("company_name") or symbol
    qr = analysis.get("quality_report")
    date = qr.metrics.get("last_data_date", "未知") if qr else "未知"
    health = generate_health_banner(qr) if qr else "⚪ 未验证"
    source = _DATA_SOURCE_LABELS.get(analysis.get("data_mode"), "未记录")
    title = f"{name} ({symbol})" if name != symbol else symbol
    console.print(Panel(Text(f"数据来源：{source}   日线日期：{date}\n{health}"),
                        title=Text(title), border_style="cyan"))


def _print_verdict(analysis: dict):
    score = analysis["score"]
    display_band, label, color = analysis["recommendation"]
    trend = analysis["trend"]
    evidence = analysis.get("score_evidence", {})
    content = Text()
    content.append(f"规则方向分  {score}/100", style=f"bold {_score_color(score)}")
    if evidence:
        content.append(f"   {label}\n", style=color)
        content.append(f"看多权重 {evidence['bullish_weight']}   看空权重 {evidence['bearish_weight']}\n")
        dims = evidence["directional_dimensions"]
        if dims:
            content.append(f"有效方向维度 {len(dims)} 个 · {'、'.join(dims)}\n")
        else:
            content.append("有效方向维度 0 个 · 本次没有带方向的非零权重信号\n")
        if evidence["trend_capped"]:
            content.append(f"原始方向分 {evidence['raw_score']}，{analysis['trend_cap_reason']}\n")
        content.append("多空冲突：有（双方均有权重至少为 3 的信号）\n" if evidence["strong_conflict"]
                       else "多空冲突：未发现高权重对立信号\n")
    else:
        content.append("   旧版快照缺少权重与维度明细\n", style="dim")
    content.append(f"技术趋势：{trend['direction']}")
    if trend.get("details"):
        content.append(" · " + "；".join(trend["details"][:3]), style="dim")
    content.append("\n预测状态：未验证。方向分描述当前规则偏向。", style="bold")
    if robustness := analysis.get("evidence_robustness"):
        _append_evidence_robustness(content, robustness, score)
    sensitivity = analysis.get("score_sensitivity")
    if sensitivity is not None:
        tested = sensitivity["votes_tested"]
        protocol_band = sensitivity["protocol_20d_band"]
        content.append(f"\n\n逐票敏感性演算（{tested} 票）。保留其他票和趋势封顶规则，按原权重（每点 3 分）重算。"
                       "此演算不提供胜率。")
        content.append(f"\n按 20 日协议阈值分档：{_PROTOCOL_20D_LABELS[protocol_band]}")
        if not sensitivity["changes"]:
            content.append("\n单票移除均未改变档位。" if tested else "\n本次没有实际方向票。")
        for change in sensitivity["changes"]:
            content.append(f"\n移除第 {change['vote_index']} 票 · {change['dimension']} · {_vote_text(change)}")
            content.append(f"\n  {score} → {change['score']} 分")
            if change["trend_capped"]:
                content.append(f"（原始 {change['raw_score']}，趋势封顶）")
            if change["display_band"] != display_band:
                content.append(f" · 显示档 {label} → {get_recommendation(change['score'])[1]}")
            if change["protocol_20d_band"] != protocol_band:
                content.append(f" · 20 日协议 {_PROTOCOL_20D_LABELS[protocol_band]} → "
                               f"{_PROTOCOL_20D_LABELS[change['protocol_20d_band']]}")
    console.print(Panel(content, title="方向与依据", border_style=color))


def _append_evidence_robustness(content: Text, robustness: dict, score: int):
    band = robustness["protocol_20d_band"]
    label = _PROTOCOL_20D_LABELS[band]
    status = robustness["status"]
    content.append(f"\n\n20 日档位检验：{label} · {_ROBUSTNESS_LABELS[status]}")
    cap = robustness["trend_cap"]
    if status != "no_votes":
        low, high = robustness["fixed_cap_score_range"]
        condition = f"保留{cap['condition']} {cap['limit']} 分封顶" if cap["applies"] else "当前趋势不触发封顶"
        content.append(f"\n逐票或逐组移除的分数范围（含原分）：{low}–{high} · {condition}")
        if robustness["single_vote_band_changes"]:
            content.append(f" · {len(robustness['single_vote_band_changes'])} 票单独移除会翻档")
        if robustness["unannotated_votes"]:
            content.append(f" · {robustness['unannotated_votes']} 票来源关系未标注")
        if robustness["opposing_votes"] and not robustness["strong_conflict"]:
            content.append(" · 同时有多空票")
        for axis, title in (("source_groups", "共同来源"), ("dimensions", "投票维度")):
            tests = robustness[axis]
            changed = [case for case in tests["cases"] if case["protocol_20d_band"] != band]
            if changed:
                changed.sort(key=lambda case: abs(case["score"] - score), reverse=True)
                entries = [f"{case['name']}（{label} → {_PROTOCOL_20D_LABELS[case['protocol_20d_band']]}, "
                           f"{score} → {case['score']} 分）" for case in changed[:2]]
                if len(changed) > 2:
                    entries.append(f"另有 {len(changed) - 2} 项")
                content.append(f"\n移除{title}改变档位：{'、'.join(entries)}")
            elif tests["dominant"]:
                primary = "、".join(tests["dominant"][:2])
                content.append(f"\n{title}中分数变化最大：{primary}（档位不变）")
    if cap["binding"]:
        uncapped_label = _PROTOCOL_20D_LABELS[cap["uncapped_protocol_20d_band"]]
        result = f"{label} → {uncapped_label}" if cap["removal_changes_band"] else "档位不变"
        content.append(f"\n仅取消趋势封顶：{score} → {cap['uncapped_score']} 分 · {result}")


def _print_key_levels(levels_data: dict):
    """打印关键价位——用户最关心的支撑位/阻力位/目标位"""
    if not levels_data:
        return

    current = levels_data.get("current_price", 0)
    supports = levels_data.get("supports", [])[:3]
    resistances = levels_data.get("resistances", [])[:3]
    rr = levels_data.get("risk_reward", {})

    # 价位表格
    table = Table(title="📍 关键价位分析", box=box.ROUNDED, border_style="magenta")
    table.add_column("类型", width=8, style="bold")
    table.add_column("价位", width=12)
    table.add_column("来源", width=28)
    table.add_column("强度", width=8)

    # 当前价
    table.add_row("💰 现价", f"[bold white]{_cur}{current:.2f}[/bold white]", "—", "—")

    # 阻力位（从近到远）
    for i, r in enumerate(resistances):
        dist = (r["price"] - current) / current * 100
        icon = "🔴" if i == 0 else "⬆️"
        table.add_row(
            f"{icon} 阻力{i+1}",
            f"[red]{_cur}{r['price']:.2f}[/red] (+{dist:.1f}%)",
            r["method"],
            r["strength"],
        )

    # 支撑位（从近到远）
    for i, s in enumerate(supports):
        dist = (current - s["price"]) / current * 100
        icon = "🟢" if i == 0 else "⬇️"
        table.add_row(
            f"{icon} 支撑{i+1}",
            f"[green]{_cur}{s['price']:.2f}[/green] (-{dist:.1f}%)",
            s["method"],
            s["strength"],
        )

    console.print(table)

    for scenario in levels_data.get("break_scenarios", []):
        trigger = scenario.get("trigger")
        if trigger:
            distance = scenario.get("upside_pct", scenario.get("downside_pct"))
            detail = f" · 距现价 {distance:.1f}%" if distance is not None else ""
            console.print(Text(f"  观察条件：{trigger.replace('$', _cur)}{detail}"))

    # 距离采用当前支撑、阻力报价，仅描述已观测的价格位置。
    if rr.get("ratio") is not None:
        console.print(f"  上方阻力距离 / 下方支撑距离：{rr['ratio']:.2f}")
    console.print()


def _print_news_section(sentiment_data: dict):
    """热点事件——仿富途的新闻聚合区"""
    if not sentiment_data:
        return

    articles = sentiment_data.get("articles", [])
    overall = sentiment_data.get("overall_sentiment", "neutral")
    score = sentiment_data.get("sentiment_score", 0)

    emoji = {"bullish": "🟢", "bearish": "🔴", "neutral": "🟡"}.get(overall, "⚪")
    label = {"bullish": "看好", "bearish": "看空", "neutral": "中性"}.get(overall, "—")
    source = sentiment_data.get("source", "未知来源")

    title_text = f"📰 新闻情绪 {label} {emoji} · 词项净分 {score:+d} · {source}"

    if not articles:
        console.print(f"[dim]新闻情绪：没有可供分析的文章（{source}）[/dim]")
        return

    # 展示前 5 条
    lines = []
    for a in articles[:5]:
        sentiment_icon = "🟢" if a["net"] > 0 else "🔴" if a["net"] < 0 else "⚪"
        time_str = f"[dim]{a.get('time', '')}[/dim] " if a.get("time") else ""
        lines.append(f"{sentiment_icon} {time_str}{a['title'][:80]}")
        if a.get("publisher"):
            lines[-1] += f" [dim]({a['publisher']})[/dim]"

    console.print(Panel("\n".join(lines), title=title_text, border_style="cyan"))


def _print_technical_snapshot(snapshot: dict):
    """技术指标一览"""
    table = Table(title="📈 技术指标快照", box=box.ROUNDED, border_style="blue")
    table.add_column("指标", style="cyan", width=14)
    table.add_column("数值", width=14)
    table.add_column("状态", width=28)

    def _add(label, value, status="", warn=False):
        style = "bold red" if warn else "white"
        table.add_row(label, f"[{style}]{value}[/{style}]", status)

    s = snapshot

    # 价格
    change = s.get("change_5d")
    chg = f"{change:+.2f}%" if change is not None else "—"
    _add("最新价", f"{_cur}{s.get('price', 'N/A')}", f"5日涨跌 {chg}")

    if "realized_volatility_20d_annualized_pct" in s:
        vol = s["realized_volatility_20d_annualized_pct"]
        _add("已实现波动率", f"{vol:.2f}%" if vol is not None else "—",
             "近20个交易日 · 年化" if vol is not None else "需完整的美股复权收盘价")

    for field in ("MA50", "MA200"):
        mean = s.get(field)
        if mean is None or s.get("price") is None:
            continue
        position = "股价与均线持平"
        if s["price"] > mean:
            position = "股价高于均线"
        elif s["price"] < mean:
            position = "股价低于均线"
        _add(field, f"{_cur}{mean}", position)

    # RSI
    if s.get("RSI") is not None:
        rsi = s["RSI"]
        if rsi > 80:
            _add("RSI (14)", f"{rsi}", "极度超买 🚨", warn=True)
        elif rsi > 70:
            _add("RSI (14)", f"{rsi}", "超买区 ⚠️", warn=True)
        elif rsi < 20:
            _add("RSI (14)", f"{rsi}", "极度超卖")
        elif rsi < 30:
            _add("RSI (14)", f"{rsi}", "超卖区")
        else:
            _add("RSI (14)", f"{rsi}", "正常区间")

    # MACD
    if s.get("MACD_HIST") is not None:
        h = s["MACD_HIST"]
        _add("MACD 柱", f"{h:.4f}", "多头动能" if h > 0 else "空头动能" if h < 0 else "零轴")

    # KDJ
    if s.get("KDJ_J") is not None:
        j = s["KDJ_J"]
        if j > 100:
            _add("KDJ J值", f"{j:.1f}", "极度超买 🚨", warn=True)
        elif j < 0:
            _add("KDJ J值", f"{j:.1f}", "极度超卖")
        else:
            _add("KDJ J值", f"{j:.1f}", "")

    # BOLL
    if s.get("BOLL_PCTB") is not None:
        pctb = s["BOLL_PCTB"]
        if pctb > 1.0:
            _add("布林 %B", f"{pctb}", "突破上轨（过热）", warn=True)
        elif pctb < 0:
            _add("布林 %B", f"{pctb}", "跌破下轨（超跌）")
        else:
            _add("布林 %B", f"{pctb}", "通道内")

    # 量比
    if s.get("VOL_RATIO") is not None:
        vr = s["VOL_RATIO"]
        if vr > 2:
            _add("量比", f"{vr:.1f}x", "巨量🔥")
        elif vr > 1.5:
            _add("量比", f"{vr:.1f}x", "放量")
        elif vr < 0.5:
            _add("量比", f"{vr:.1f}x", "极度缩量")
        else:
            _add("量比", f"{vr:.1f}x", "正常")

    # K线形态
    if s.get("pattern"):
        _add("K线形态", s["pattern"], "")

    console.print(table)


def _print_fundamental_section(fd: dict):
    """基本面——仿富途财报分析区"""
    if not fd:
        return

    if not any(fd.get(group) for group in ("valuation", "growth", "profitability", "analyst")):
        return
    # 公司信息
    info_table = Table(title="🏢 基本面 · 估值与增长", box=box.ROUNDED, border_style="green")
    info_table.add_column("指标", style="cyan", width=18)
    info_table.add_column("数值", width=16)
    info_table.add_column("指标", style="cyan", width=18)
    info_table.add_column("数值", width=16)

    val = fd.get("valuation", {})
    growth = fd.get("growth", {})
    prof = fd.get("profitability", {})
    analyst = fd.get("analyst", {})
    company = fd.get("company_name", "")
    sector = fd.get("sector", "")

    # 公司概况
    if company or sector:
        name_short = company[:25] + ("…" if len(company) > 25 else "")
        console.print(f"  [bold]{name_short}[/bold] · {sector} · {fd.get('industry', 'N/A')}")

    def display(value, suffix=""):
        return "—" if value is None else f"{value}{suffix}"

    rows = [
        ("PE (TTM)", display(val.get("PE")), "Forward PE", display(val.get("ForwardPE"))),
        ("PEG", display(val.get("PEG")), "PS", display(val.get("PS"))),
        ("营收 YoY", display(growth.get("RevenueGrowth_YoY"), "%"), "盈利 YoY", display(growth.get("EarningsGrowth_YoY"), "%")),
        ("毛利率", display(prof.get("GrossMargin"), "%"), "净利率", display(prof.get("NetMargin"), "%")),
        ("ROE", display(prof.get("ROE"), "%"), "FCF", display(prof.get("FCF"))),
        ("分析师评级", display(analyst.get("Recommendation")), "上行空间", display(analyst.get("Upside"), "%")),
    ]
    for r in rows:
        info_table.add_row(r[0], r[1], r[2], r[3])

    console.print(info_table)


def _print_options_section(od: dict):
    """期权资金流——仿富途期权异动区"""
    if not od or not od.get("available"):
        return

    table = Table(title="📊 期权资金流", box=box.ROUNDED, border_style="yellow")
    table.add_column("指标", style="cyan", width=18)
    table.add_column("数值", width=40)

    pcr_near = od.get("put_call_ratio_near") or {}
    max_pain = od.get("max_pain")
    unusual = od.get("unusual_activity", [])

    if pcr_near.get("volume_pcr") is not None:
        table.add_row("P/C 成交量比 (近期)", str(pcr_near["volume_pcr"]))

    if pcr_near.get("oi_pcr") is not None:
        table.add_row("P/C 持仓比 (近期)", f"{pcr_near['oi_pcr']}")

    if max_pain:
        table.add_row("最大痛点", f"{_cur}{max_pain:.0f}")

    for key, label in (("total_call_volume", "Call 总成交量"), ("total_put_volume", "Put 总成交量")):
        if pcr_near.get(key) is not None:
            table.add_row(label, f"{pcr_near[key]:,}张")

    console.print(table)

    # 异常大单
    if unusual:
        u_table = Table(title="⚠️ 期权异动大单", box=box.SIMPLE, border_style="yellow")
        u_table.add_column("方向", width=6)
        u_table.add_column("行权价", width=8)
        u_table.add_column("成交量", width=8)
        u_table.add_column("持仓量", width=8)
        u_table.add_column("涉资", width=10)
        u_table.add_column("信号", width=30)

        for u in unusual[:4]:
            icon = "🟢" if u["type"] == "CALL" else "🔴"
            u_table.add_row(
                f"{icon} {u['type']}",
                f"{_cur}{u['strike']:.0f}",
                f"{u['volume']:,}",
                f"{u['open_interest']:,}",
                u["premium"],
                u["signal"],
            )
        console.print(u_table)


def _print_market_context(cd: dict):
    """市场背景（含行业对标信息）"""
    if not cd:
        return

    regime = cd.get("market_regime", {})
    benchmarks = cd.get("benchmarks", {})
    rs = cd.get("relative_strength", {})
    sector_etf = cd.get("sector_etf", "")
    sector_name = cd.get("sector_etf_name", "")

    if not (regime.get("description") or benchmarks or rs):
        return

    title = "🌍 市场背景"
    if sector_etf:
        title += f" · 行业对标: {sector_etf}（{sector_name}）"

    table = Table(title=title, box=box.ROUNDED, border_style="blue")
    table.add_column("指数", style="bold", width=20)
    table.add_column("点位", width=10)
    table.add_column("5日", width=8)
    table.add_column("20日", width=8)

    for etf, data in benchmarks.items():
        table.add_row(
            f"{etf} ({data['name']})",
            f"{_cur}{data['price']:.2f}" if data.get("price") else "N/A",
            f"{data['change_5d']:+.1f}%" if data.get("change_5d") is not None else "—",
            f"{data['change_20d']:+.1f}%" if data.get("change_20d") is not None else "—",
        )

    if benchmarks:
        console.print(table)

    # 相对强弱
    if rs:
        for key, val in rs.items():
            excess = val["excess_return"]
            icon = "🟢" if excess > 0 else "🔴" if excess < 0 else "⚪"
            console.print(
                f"  {icon} {key}: 个股 {val['stock_change']:+.1f}% vs 基准 {val['benchmark_change']:+.1f}%"
                f" （相差 {excess:+.1f} 个百分点）"
            )

    # 市场状态
    if regime.get("description"):
        console.print(f"  [bold]市场状态[/bold]: {regime['description']}")
    console.print()


def _print_valuation_history(vd: dict):
    """历史估值分位"""
    if not vd:
        return

    table = Table(title="📐 历史估值分位", box=box.ROUNDED, border_style="magenta")
    table.add_column("指标", style="cyan", width=20)
    table.add_column("数值", width=18)
    table.add_column("判断", width=30)

    if not any(vd.get(key) is not None for key in ("current_pe", "forward_pe", "price_percentile_1y",
                                                       "price_percentile_3y", "price_percentile_5y", "price_vs_ma200")):
        return

    # PE
    pe = vd.get("current_pe")
    fpe = vd.get("forward_pe")
    if pe is not None:
        table.add_row("当前 PE (TTM)", f"{pe}", vd.get("pe_assessment", ""))
    if fpe is not None:
        table.add_row("Forward PE", f"{fpe}", "")

    # 价格分位
    for period in ["1y", "3y", "5y"]:
        pct = vd.get(f"price_percentile_{period}")
        if pct is not None:
            bar = "▓" * int(pct / 10) + "░" * (10 - int(pct / 10))
            if pct > 80:
                assessment = "接近历史高位 ⚠️"
            elif pct < 20:
                assessment = "接近历史低位 💡"
            else:
                assessment = "正常区间"
            table.add_row(f"价格分位 ({period})", f"{bar} {pct}%", assessment)

    # vs MA200
    vs200 = vd.get("price_vs_ma200")
    if vs200 is not None:
        if abs(vs200) > 30:
            note = "大幅偏离均值，警惕回归 🚨"
        elif abs(vs200) > 15:
            note = "偏离均值"
        else:
            note = "正常"
        table.add_row(f"偏离 MA200", f"{vs200:+.1f}%", note)

    console.print(table)
    console.print()


def _vote_text(signal):
    sign = "+" if signal["type"] == "bullish" else "−"
    source = f"（共同来源 {signal['source_group']}）" if signal.get("source_group") else ""
    return f"{sign}{signal['weight']}  {signal['name']}{source}"


def _print_signals_by_dimension(signals_by_dim: dict):
    """按维度分组展示多空信号"""
    if not signals_by_dim:
        return

    table = Table(title="各维度触发规则", box=box.SIMPLE, border_style="cyan")
    table.add_column("维度", style="bold", no_wrap=True)
    table.add_column("带权方向信号")
    for dimension, signals in signals_by_dim.items():
        contributions = []
        for side in ("bullish", "bearish"):
            for signal in signals[side]:
                if signal["weight"]:
                    contributions.append(_vote_text(signal))
        if not contributions:
            neutral = signals["neutral"]
            contributions.append(neutral[0]["name"] if neutral else "无带权方向信号")
        table.add_row(dimension, Text("\n".join(contributions)))
    console.print(table)


def _print_conflicts(conflicts: list):
    for conflict in conflicts:
        lines = [
            "同时触发的看多规则：" + "、".join(conflict["bull_signals"]),
            "同时触发的看空规则：" + "、".join(conflict["bear_signals"]),
        ]
        console.print(Panel(Text("\n".join(lines)), title="多空冲突明细", border_style="yellow"))


def _print_cross_check_card(report):
    """展示本次输入和质量告警。"""
    card = report.cross_check_card
    if not card:
        return

    table = Table(title="日线核对字段", box=box.SIMPLE)
    table.add_column("字段", style="cyan")
    table.add_column("输入值")
    fields = {"数据日期": "数据日期", "收盘价(yf)": "末行收盘价", "实时价(yf)": "报价",
              "货币": "货币", "交易所": "交易所", "市场状态": "市场状态"}
    for key, label in fields.items():
        if key in card and card[key] not in (None, "N/A", "UNKNOWN", "?"):
            table.add_row(label, str(card[key]))
    console.print(table)

    if report.metrics.get("zero_volume_rows"):
        for check in report.checks:
            if check["name"] == "零成交量" and check["passed"]:
                console.print(f"  [dim]零成交量 · {check['detail']}[/dim]")

    # 如果有告警，直接标出来
    for e in report.errors:
        console.print(f"  🚨 [red bold]{e}[/red bold]")
    for w in report.warnings:
        console.print(f"  ⚠️  [yellow]{w}[/yellow]")



def _print_data_completeness(analysis: dict):
    """按分析入口记录的来源状态展示数据覆盖。"""
    coverage = (analysis.get("score_evidence") or {}).get("field_coverage")
    if not coverage:
        return
    labels = {
        "observed": "已返回数据",
        "no_data": "缺少数据",
        "not_requested": "未请求",
        "unsupported": "暂不支持",
    }
    lines = []
    for status, label in labels.items():
        dimensions = [name for name, value in coverage.items() if value == status]
        if dimensions:
            lines.append(f"{label}：{'、'.join(dimensions)}")
    if lines:
        console.print("   ".join(lines))


def _print_footer():
    ver = "N/A"
    try:
        import yfinance
        ver = yfinance.__version__
    except Exception:
        pass
    console.print(f"\n[dim]{'─'*70}[/dim]")
    console.print(f"[dim]yfinance v{ver} | 数据来源: Yahoo Finance | 仅供参考，不构成投资建议 | 投资有风险，入市需谨慎[/dim]")
    console.print(f"[dim]{'─'*70}[/dim]\n")


# ═══════════════════════════════════════════════════════════════
#  行业轮动报告
# ═══════════════════════════════════════════════════════════════

def print_sector_rotation_report(result: dict):
    """打印行业轮动排名报告"""
    console.print(f"\n[bold cyan]╔══════════════════════════════════════════════════════════╗[/bold cyan]")
    console.print(f"[bold cyan]║[/bold cyan]   🔄 行业轮动排名  |  {result['timestamp']:<32s} [bold cyan]║[/bold cyan]")
    console.print(f"[bold cyan]╚══════════════════════════════════════════════════════════╝[/bold cyan]")

    # 1. 资金流向总览
    flow = result["flow"]
    flow_desc = result["flow_description"]
    flow_color = {
        "risk_on": "green",
        "risk_off": "red",
        "rotation_to_cyclical": "yellow",
        "rotation_to_defensive": "yellow",
        "rotation": "yellow",
        "neutral": "yellow",
    }.get(flow, "white")

    console.print(Panel(
        f"[{flow_color} bold]{flow_desc}[/{flow_color} bold]",
        title="💰 资金流向",
        border_style=flow_color,
    ))

    # 2. 行业排名表
    table = Table(title="📊 行业板块排名（按20日涨幅）", box=box.ROUNDED, border_style="cyan")
    table.add_column("排名", width=5, style="bold")
    table.add_column("板块", width=12)
    table.add_column("ETF", width=6, style="bold cyan")
    table.add_column("价格", width=10)
    table.add_column("5日", width=8)
    table.add_column("20日", width=8)
    table.add_column("60日", width=8)
    table.add_column("动量", width=8)
    table.add_column("趋势", width=10)

    # 按 20 日涨幅排名
    sorted_sectors = sorted(
        result["sectors"],
        key=lambda x: x.get("change_20d") or -999,
        reverse=True,
    )

    for i, s in enumerate(sorted_sectors):
        rank = i + 1
        # 排名颜色
        if rank <= 3:
            rank_style = "bold green"
        elif rank >= len(sorted_sectors) - 2:
            rank_style = "bold red"
        else:
            rank_style = "white"

        # 涨跌颜色
        def chg_cell(val):
            if val is None:
                return "—"
            color = "green" if val > 0 else "red" if val < 0 else "white"
            return f"[{color}]{val:+.1f}%[/{color}]"

        # 动量得分
        mom = s.get("momentum_score", 0)
        mom_color = "green" if mom > 0 else "red" if mom < 0 else "white"

        # 趋势标记
        ma20 = s.get("ma20_above")
        ma50 = s.get("ma50_above")
        if ma20 and ma50:
            trend = "[green]强势[/green]"
        elif ma20 and not ma50:
            trend = "[yellow]反弹[/yellow]"
        elif not ma20 and ma50:
            trend = "[yellow]回调[/yellow]"
        else:
            trend = "[red]弱势[/red]"

        table.add_row(
            f"[{rank_style}]{rank}[/{rank_style}]",
            s["name"],
            s["symbol"],
            f"${s['price']:.2f}",
            chg_cell(s.get("change_5d")),
            chg_cell(s.get("change_20d")),
            chg_cell(s.get("change_60d")),
            f"[{mom_color}]{mom:.0f}[/{mom_color}]",
            trend,
        )

    console.print(table)

    # 3. 基准指数对比
    if result["benchmarks"]:
        bench_table = Table(title="📈 基准指数", box=box.ROUNDED, border_style="blue")
        bench_table.add_column("指数", width=16, style="bold")
        bench_table.add_column("价格", width=10)
        bench_table.add_column("5日", width=8)
        bench_table.add_column("20日", width=8)
        bench_table.add_column("60日", width=8)

        for b in result["benchmarks"]:
            def chg_cell(val):
                if val is None:
                    return "—"
                color = "green" if val > 0 else "red" if val < 0 else "white"
                return f"[{color}]{val:+.1f}%[/{color}]"

            bench_table.add_row(
                f"{b['symbol']} ({b['name']})",
                f"${b['price']:.2f}",
                chg_cell(b.get("change_5d")),
                chg_cell(b.get("change_20d")),
                chg_cell(b.get("change_60d")),
            )
        console.print(bench_table)

    # 4. 领涨/领跌摘要
    leaders = result.get("leaders", [])
    laggards = result.get("laggards", [])

    if leaders or laggards:
        lines = []
        if leaders:
            leader_str = "、".join(
                f"{l['name']}({l['symbol']}) {l['change_20d']:+.1f}%"
                for l in leaders if l.get("change_20d") is not None
            )
            lines.append(f"  🟢 [bold green]领涨[/bold green]: {leader_str}")
        if laggards:
            laggard_str = "、".join(
                f"{l['name']}({l['symbol']}) {l['change_20d']:+.1f}%"
                for l in laggards if l.get("change_20d") is not None
            )
            lines.append(f"  🔴 [bold red]领跌[/bold red]: {laggard_str}")

        console.print(Panel("\n".join(lines), title="🏆 领涨 vs 领跌", border_style="magenta"))

    # 5. 操作建议
    advice = _sector_rotation_advice(result)
    console.print(Panel(advice, title="💡 行业轮动操作建议", border_style="yellow"))

    _print_footer()


def _sector_rotation_advice(result: dict) -> str:
    """根据行业轮动数据生成操作建议"""
    lines = []
    flow = result["flow"]

    if flow == "risk_on":
        lines.append("市场整体偏多，可以积极配置科技/消费周期板块")
        lines.append("关注领涨板块中的个股，顺势做多")
    elif flow == "risk_off":
        lines.append("市场整体偏弱，减少进攻性配置")
        lines.append("考虑增加必需消费/医疗/公用事业等防御板块")
        lines.append("保留现金，等待市场企稳信号")
    elif flow.startswith("rotation"):
        lines.append("板块分化明显，不要追涨杀跌")
        leaders = result.get("leaders", [])
        if leaders:
            top = leaders[0]
            lines.append(f"当前领涨: {top['name']}({top['symbol']})，可关注该板块内强势个股")
    else:
        lines.append("市场方向不明，保持当前配置不变")
        lines.append("等待 20 日涨幅分化 >5% 后再做调仓决策")

    # 补充通用建议
    leaders = result.get("leaders", [])
    laggards = result.get("laggards", [])
    if leaders and laggards:
        leader_20d = leaders[0].get("change_20d", 0)
        laggard_20d = laggards[-1].get("change_20d", 0) if laggards else 0
        spread = leader_20d - laggard_20d
        if spread > 15:
            lines.append(f"\n⚠️ 板块极差 {spread:.0f}%，分化极端，注意轮动风险")

    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════
#  大盘状态灯报告
# ═══════════════════════════════════════════════════════════════

def print_market_status_report(status: dict):
    """打印大盘状态灯报告"""
    from rich.markup import escape

    light = status["light"]
    border_color = {"green": "green", "yellow": "yellow", "red": "red", "unknown": "white"}[light]

    console.print(f"\n[bold {border_color}]╔══════════════════════════════════════════════════════════╗[/bold {border_color}]")
    console.print(f"[bold {border_color}]║[/bold {border_color}]   {status['light_emoji']} 大盘状态灯  |  {status['timestamp']:<32s} [bold {border_color}]║[/bold {border_color}]")
    console.print(f"[bold {border_color}]╚══════════════════════════════════════════════════════════╝[/bold {border_color}]")

    # 1. 状态大标题
    console.print(Panel(
        f"\n  [bold {border_color}]{status['title']}[/bold {border_color}]\n\n"
        f"  {escape(status['description'])}\n",
        title="🚦 当前状态",
        border_style=border_color,
        padding=(0, 3),
    ))

    if light == "unknown":
        _print_footer()
        return

    # 2. 仓位规则参考
    pos = status["position_advice"]
    pos_bar = "█" * (pos // 5) + "░" * (20 - pos // 5)
    pos_color = "green" if pos >= 70 else "yellow" if pos >= 50 else "red"

    console.print(Panel(
        f"\n  股票仓位（规则参考）: [{pos_color} bold]{pos}%[/{pos_color} bold]\n"
        f"  [{pos_color}]{pos_bar}[/{pos_color}]\n\n"
        f"  [dim]（含核心指数 + 卫星个股，不含债券/黄金/现金）[/dim]\n",
        title="📊 仓位规则参考",
        border_style=pos_color,
        padding=(0, 3),
    ))

    # 3. 指数详情表
    table = Table(title="📈 指数详情", box=box.ROUNDED, border_style="blue")
    table.add_column("指标", style="cyan", width=18)
    table.add_column("SPY (标普500)", width=22)
    table.add_column("QQQ (纳指100)", width=22)

    spy = status.get("spy", {})
    qqq = status.get("qqq", {})

    def fmt_price(d):
        return f"${d.get('price', 'N/A')}" if d.get("price") else "N/A"

    def fmt_chg(val):
        if val is None:
            return "—"
        color = "green" if val > 0 else "red" if val < 0 else "white"
        return f"[{color}]{val:+.1f}%[/{color}]"

    def fmt_bool(val, true_text="✅", false_text="⚠️"):
        if val is True:
            return f"[green]{true_text}[/green]"
        elif val is False:
            return f"[red]{false_text}[/red]"
        return "—"

    def fmt_slope(val):
        if val is None:
            return "—"
        color = "green" if val > 0 else "red"
        return f"[{color}]{val:+.2f}%[/{color}]"

    table.add_row("日线日期", spy.get("latest_bar_date") or "—", qqq.get("latest_bar_date") or "—")
    table.add_row("最新价", fmt_price(spy), fmt_price(qqq))
    table.add_row("5日涨跌", fmt_chg(spy.get("change_5d")), fmt_chg(qqq.get("change_5d")))
    table.add_row("20日涨跌", fmt_chg(spy.get("change_20d")), fmt_chg(qqq.get("change_20d")))
    table.add_row("60日涨跌", fmt_chg(spy.get("change_60d")), fmt_chg(qqq.get("change_60d")))
    table.add_row("MA20", f"${spy.get('ma20', 'N/A')}" if spy.get("ma20") else "N/A",
                  f"${qqq.get('ma20', 'N/A')}" if qqq.get("ma20") else "N/A")
    table.add_row("MA50", f"${spy.get('ma50', 'N/A')}" if spy.get("ma50") else "N/A",
                  f"${qqq.get('ma50', 'N/A')}" if qqq.get("ma50") else "N/A")
    table.add_row("MA200", f"${spy.get('ma200', 'N/A')}" if spy.get("ma200") else "N/A",
                  f"${qqq.get('ma200', 'N/A')}" if qqq.get("ma200") else "N/A")
    table.add_row("价格 > MA50", fmt_bool(spy.get("above_ma50")), fmt_bool(qqq.get("above_ma50")))
    table.add_row("价格 > MA200", fmt_bool(spy.get("above_ma200")), fmt_bool(qqq.get("above_ma200")))
    table.add_row("MA50 斜率", fmt_slope(spy.get("ma50_slope")), fmt_slope(qqq.get("ma50_slope")))
    table.add_row("MA200 斜率", fmt_slope(spy.get("ma200_slope")), fmt_slope(qqq.get("ma200_slope")))
    table.add_row("距52周高点", f"{spy.get('drawdown_from_high', 'N/A')}%" if spy.get("drawdown_from_high") is not None else "N/A",
                  f"{qqq.get('drawdown_from_high', 'N/A')}%" if qqq.get("drawdown_from_high") is not None else "N/A")
    table.add_row("20日波动率(年化)", f"{spy.get('volatility_20d', 'N/A')}%" if spy.get("volatility_20d") else "N/A",
                  f"{qqq.get('volatility_20d', 'N/A')}%" if qqq.get("volatility_20d") else "N/A")

    console.print(table)

    # 4. 金叉/死叉状态
    cross = spy.get("cross", {})
    if cross.get("description"):
        cross_status = cross.get("status", "")
        cross_color = "green" if "golden" in cross_status or "ma50_above" in cross_status else \
                      "red" if "death" in cross_status or "ma50_below" in cross_status else "yellow"

        console.print(Panel(
            f"\n  [{cross_color}]{cross['description']}[/{cross_color}]\n"
            + (f"  [dim]MA50/MA200 差值: {cross.get('ma50_ma200_diff_pct', 0):+.2f}%[/dim]\n"
               if cross.get("ma50_ma200_diff_pct") is not None else ""),
            title="🔀 MA50/MA200 交叉状态",
            border_style=cross_color,
        ))

    # 5. 操作清单
    checklist = status.get("checklist", [])
    if checklist:
        items = "\n".join(f"  {i+1}. {item}" for i, item in enumerate(checklist))
        console.print(Panel(
            f"\n{items}\n",
            title="📋 操作清单",
            border_style=border_color,
        ))

    # 6. 补充说明
    notes = [
        "🟢 绿灯 = 趋势向上，SPY > MA50 > MA200，MA50 向上倾斜",
        "🟡 黄灯 = 方向不明，均线纠缠或部分条件不满足",
        "🔴 红灯 = 趋势向下，SPY < MA50 < MA200，MA50 向下倾斜",
        "",
        "⚠️ 状态灯是「大环境过滤器」，不代替个股分析",
        "   红灯时即便个股评分高也要谨慎；绿灯时低评分个股仍可能有风险",
    ]
    console.print(Panel("\n".join(notes), title="📖 状态灯说明", border_style="dim"))

    _print_footer()


# ═══════════════════════════════════════════════════════════════
#  Watchlist 来源信息报告头
# ═══════════════════════════════════════════════════════════════

def print_watchlist_header(source_info: dict):
    """在报告头部打印 watchlist 来源信息"""
    from rich.markup import escape
    path_escaped = escape(source_info['path'])
    console.print(
        f"  [dim]📋 自选股来源: {source_info['source']} "
        f"({source_info['count']} 只) "
        f"{path_escaped}[/dim]"
    )
