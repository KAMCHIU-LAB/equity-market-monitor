#!/opt/homebrew/bin/python3.12
"""
股票多维分析系统 — 主入口
===========================

维度覆盖：
  1.  技术指标 — MA / BOLL / RSI / MACD / KDJ / 量价 / K线形态
  2.  基本面   — 估值 / 增长 / 盈利 / 分析师评级
  3.  新闻情绪 — 财经新闻关键词分析
  4.  期权资金 — P/C 比率 / 异常大单 / 最大痛点
  5.  市场背景 — 大盘 / 行业对标（GICS 自动匹配 ETF）
  6.  关键价位 — 支撑 / 阻力 / Fibonacci / 场景推演
  7.  历史估值 — PE 分位 / 价格分位 / PE Band
  8.  数据验证 — 全链路质量检查 + 交叉验证
  9.  行业轮动 — 11 个 SPDR 行业 ETF 多周期动量排名 + 资金流向判定
  10. 大盘状态 — SPY/QQQ MA50/MA200 交叉信号 + 仓位建议
  11. 自选股配置 — JSON/TXT 外部文件 + 中英文名称自动解析

Usage:
    python3.12 main.py                         # analyze all stocks in watchlist.json
    python3.12 main.py -s MSFT                 # single stock
    python3.12 main.py -s ADBE MSFT CRM        # multiple stocks
    python3.12 main.py -s MSFT --json          # JSON output
    python3.12 main.py -s MSFT --interval 60   # refresh every 60 min
    python3.12 main.py --sector                # sector rotation ranking
    python3.12 main.py --market-status         # market regime indicator
    python3.12 main.py --watchlist mylist.json # custom watchlist file
    python3.12 main.py --init-watchlist        # generate example watchlist.json
"""

import argparse
from contextlib import nullcontext, redirect_stdout
import json
import math
import time
import sys
from datetime import datetime, timezone

from config import SYMBOLS
import pandas as pd
import yfinance as yf
from multi_fetcher import fetch_stock_data_multi, detect_market
from local_data import load_local_data
from indicators import calc_all_indicators
from patterns import detect_all_patterns
from signals import detect_all_signals as detect_technical_signals
from stock_risk import volatility_snapshot
from index_market_sessions import EASTERN
from fundamentals import get_fundamental_data
from fundamentals_cn import get_fundamental_data_cn
from sentiment import get_news_sentiment
from options_flow import get_options_analysis
from market_context import get_market_context, get_market_context_cn_hk
from levels import find_support_resistance
from valuation_history import get_historical_valuation, get_historical_valuation_cn_hk
from data_validator import (validate_all, print_validation_log, generate_health_banner,
                            _calendar_zone, _scheduled_session, _session_dates)
from analyzer import directional_votes, full_analysis
from report import (
    generate_report, generate_summary_table, console,
    print_sector_rotation_report, print_market_status_report, print_watchlist_header,
)
from watchlist_loader import load_watchlist, get_watchlist_source_info, create_example_watchlist
from sector_rotation import get_sector_rotation
from market_status import get_market_status


def _completed_history(symbol, df, info, live_price, data_mode):
    """A provider may append today's unfinished candle to a valid daily history."""
    report = validate_all(symbol, df, info, live_price)
    expected = report.metrics.get("expected_session")
    if data_mode != "provider" or report.can_analyze or not expected or len(df) < 2:
        return df, report, None
    failures = [c["name"] for c in report.checks if not c["passed"] and c["severity"] == "error"]
    if failures != ["数据时效性"]:
        return df, report, None
    zone = _calendar_zone(symbol, info)
    now = datetime.fromisoformat(report.metrics["as_of"])
    dates = _session_dates(df.index, zone)
    last, previous = dates[-1].date(), dates[-2].date()
    if (zone is not None and last == now.astimezone(zone).date() and last > previous
            and previous.isoformat() == expected
            and _scheduled_session(symbol, info, last, now) in ("pending", "trading")):
        completed = df.iloc[:-1]
        checked = validate_all(symbol, completed, info, live_price, as_of=now)
        if checked.can_analyze:
            checked.add_check("未确认日线", False,
                              f"{last} 的日线尚未确认，日线指标使用 {expected}", "warning")
            return completed, checked, last.isoformat()
    return df, report, None


def _field_coverage(analysis, use_local, market):
    """State whether an inspectable field was returned for each source."""
    fundamental = analysis.get("fundamental_data") or {}
    valuation = analysis.get("valuation_data") or {}
    options = analysis.get("options_data") or {}
    levels = analysis.get("levels_data") or {}
    recommendation = (fundamental.get("analyst") or {}).get("Recommendation")
    pcr_observed = any(
        isinstance(value, (float, int)) and math.isfinite(value)
        for key in ("put_call_ratio_near", "put_call_ratio_monthly")
        for field, value in (options.get(key) or {}).items()
        if field in ("volume_pcr", "oi_pcr", "total_call_volume", "total_put_volume")
    )
    fields = {
        "技术面": analysis["snapshot"].get("MA50") is not None,
        "关键价位": bool(levels.get("supports") or levels.get("resistances")),
        "基本面": any(isinstance(v, (int, float)) and math.isfinite(v)
                    for section in ("valuation", "growth", "profitability", "analyst")
                    for v in (fundamental.get(section) or {}).values())
               or str(recommendation or "").strip().lower() in (
                   "strong_buy", "buy", "hold", "sell", "strong_sell", "underperform", "outperform"),
        "新闻情绪": bool((analysis.get("sentiment_data") or {}).get("articles")),
        "期权资金": bool(options.get("available") and (
            options.get("max_pain") is not None or pcr_observed or options.get("unusual_activity"))),
        "市场背景": bool((analysis.get("context_data") or {}).get("benchmarks")),
        "历史估值": any(valuation.get(field) is not None for field in (
            "current_pe", "forward_pe", "price_percentile_1y", "price_percentile_3y",
            "price_percentile_5y", "price_vs_ma200")),
    }
    coverage = {name: "observed" if present else "no_data" for name, present in fields.items()}
    if use_local:
        for name in ("基本面", "新闻情绪", "期权资金", "市场背景", "历史估值"):
            coverage[name] = "not_requested"
    elif market in ("cn", "hk"):
        coverage.update({"新闻情绪": "unsupported", "期权资金": "unsupported"})
    return coverage


def analyze_symbol(symbol: str, verbose: bool = True, use_local: bool = False, *,
                   skip_fundamentals=False, skip_options=False) -> dict:
    """
    核验日线，汇总单只股票可取得的方向信号。
    """
    # ===== 0. 判断市场 & 选择数据源 =====
    market = detect_market(symbol)

    currency = {"us": "USD", "cn": "CNY", "hk": "HKD"}[market]
    live_info = {"symbol": symbol, "market_state": "UNKNOWN", "live_price": None,
                 "currency": currency}
    ticker_info = {"currency": currency}
    if use_local:
        df = load_local_data(symbol)
        data_mode = df.attrs.get("data_mode", "local_csv")
        source = "模拟样例" if data_mode == "synthetic" else "本地 CSV（来源待核验）"
    else:
        data_mode = "provider"
        source = "Yahoo Finance" if market == "us" else "akshare"
        try:
            df = fetch_stock_data_multi(symbol)
        except Exception as exc:
            raise ValueError(f"无法获取 {symbol} 的日线（{source}）: {exc}") from exc
        if market == "us":
            # A quote outage should not erase a successfully fetched daily history.
            try:
                ticker_info.update(yf.Ticker(symbol).info or {})
            except Exception:
                pass
            live_info.update({
                "market_state": ticker_info.get("marketState", "UNKNOWN"),
                "live_price": ticker_info.get("regularMarketPrice") or ticker_info.get("currentPrice"),
                "currency": ticker_info.get("currency", currency),
                "exchange": ticker_info.get("exchange"),
                "previous_close": ticker_info.get("previousClose"),
            })
    live_price = live_info["live_price"]
    market_state = live_info["market_state"]

    if verbose:
        console.print(f"\n[dim]⏳ 正在分析 {symbol}…（数据源: {source} | {market}市场）[/dim]")

    # 先校验原始日线，避免错误的价格或成交量进入评分。
    df, quality_report, ignored = _completed_history(symbol, df, ticker_info, live_price, data_mode)
    metadata = {"symbol": symbol, "quality_report": quality_report, "data_mode": data_mode,
                "bar_date": quality_report.metrics.get("last_data_date"), "market": market}
    if ignored:
        metadata["ignored_partial_bar"] = ignored
    if not quality_report.can_analyze:
        detail = " / ".join(quality_report.errors)
        return {**metadata, "score_status": "invalid_data",
                "error": f"{generate_health_banner(quality_report)} {detail}。已跳过评分。"}

    df = df.copy()
    df.index = _session_dates(df.index, _calendar_zone(symbol, ticker_info))
    cols = ["open", "high", "low", "close", "volume"]
    df[cols] = df[cols].apply(pd.to_numeric)
    now = datetime.fromisoformat(quality_report.metrics["as_of"])
    if "session_status" in df:
        status = df["session_status"].astype(str).str.lower().str.strip()
        if status.iloc[-1] == "halted":
            return {**metadata, "score_status": "suspended", "error": "最新日线标记为全天停牌，已跳过评分。"}
        df = df.loc[~status.isin(["closed", "halted"])]
    # Older holiday placeholders in a CSV do not count as trading observations.
    zeros = df.index[df["volume"].eq(0) & df["high"].eq(df["low"])]
    closed = [stamp for stamp in zeros
              if _scheduled_session(symbol, ticker_info, stamp.date(), now) == "closed"]
    df = df.drop(index=closed)
    if len(df):
        metadata["bar_date"] = df.index[-1].date().isoformat()
    expected = quality_report.metrics.get("expected_session")
    if len(df) and expected and metadata["bar_date"] < expected:
        return {**metadata, "score_status": "insufficient_history",
                "error": f"最近可用的交易观测为 {metadata['bar_date']}，缺少 {expected} 的日线。"}
    if len(df) < 60:
        return {**metadata, "score_status": "insufficient_history",
                "error": f"有效日线 {len(df)} 根，计算 MA50 与十日斜率至少需要 60 根。已跳过评分。"}

    if verbose:
        print_validation_log(quality_report)
        _cur = "¥" if market == "cn" else ("HK$" if market == "hk" else "$")
        console.print(f"  [dim]市场状态: {market_state} | 实时价: {_cur}{live_price or 'N/A'}[/dim]")

    # ===== 2. 计算技术指标 + K线形态识别 =====
    df = calc_all_indicators(df)
    df = detect_all_patterns(df)

    # ===== 4. 技术面信号 =====
    tech_signals = detect_technical_signals(df)

    # ===== 5-N. 外部数据模块（本地模式下跳过 yfinance 依赖）=====
    if use_local:
        fundamental_data = {"signals": [{"name": "🔧 本地模式：跳过基本面（需联网）", "type": "neutral", "weight": 0}]}
        sentiment_data = {"signals": [{"name": "🔧 本地模式：跳过新闻（需联网）", "type": "neutral", "weight": 0}]}
        options_data = {"available": False, "signals": [{"name": "🔧 本地模式：跳过期权（需联网）", "type": "neutral", "weight": 0}]}
        context_data = {"signals": [{"name": "🔧 本地模式：跳过市场背景（需联网）", "type": "neutral", "weight": 0}]}
        valuation_data = {"signals": [{"name": "🔧 本地模式：跳过历史估值（需联网）", "type": "neutral", "weight": 0}]}
    else:
        # ===== 5. 基本面分析 =====
        try:
            # 根据市场选择基本面数据源
            if skip_fundamentals:
                fundamental_data = {}
            elif market in ("cn", "hk"):
                fundamental_data = get_fundamental_data_cn(symbol, market)
            else:
                fundamental_data = get_fundamental_data(symbol)
        except Exception as e:
            fundamental_data = {"signals": [{"name": f"基本面数据获取失败: {e}", "type": "neutral", "weight": 0}]}

        # ===== 6. 新闻情绪 =====
        try:
            if market in ("cn", "hk"):
                sentiment_data = {"signals": [{"name": "🔧 新闻情绪: A股/港股暂不支持自动新闻分析", "type": "neutral", "weight": 0}], "articles": [], "overall_sentiment": "neutral", "sentiment_score": 0, "source": "N/A"}
            else:
                sentiment_data = get_news_sentiment(symbol)
        except Exception as e:
            sentiment_data = {"signals": [{"name": f"新闻数据获取失败: {e}", "type": "neutral", "weight": 0}]}

        # ===== 7. 期权分析 =====
        try:
            if skip_options:
                options_data = {}
            elif market in ("cn", "hk"):
                options_data = {"available": False, "signals": [{"name": "🔧 期权分析: A股/港股无期权数据", "type": "neutral", "weight": 0}]}
            else:
                options_data = get_options_analysis(symbol)
        except Exception as e:
            options_data = {"available": False, "signals": [{"name": f"期权数据获取失败: {e}", "type": "neutral", "weight": 0}]}

        # ===== 8. 市场背景 =====
        try:
            if market in ("cn", "hk"):
                context_data = get_market_context_cn_hk(symbol, market, as_of=df.index[-1])
            else:
                context_data = get_market_context(symbol, as_of=df.index[-1], stock_history=df)
        except Exception as e:
            context_data = {"signals": [{"name": f"市场背景获取失败: {e}", "type": "neutral", "weight": 0}]}

        # ===== 10. 历史估值分位 =====
        try:
            if market in ("cn", "hk"):
                valuation_data = get_historical_valuation_cn_hk(symbol, market, df)
            else:
                valuation_data = get_historical_valuation(symbol, as_of=df.index[-1])
        except Exception as e:
            valuation_data = {"signals": [{"name": f"历史估值数据获取失败: {e}", "type": "neutral", "weight": 0}]}

    # ===== 9. 关键价位（本地模式也可用）=====
    try:
        levels_data = find_support_resistance(df, options_data)
    except Exception as e:
        levels_data = None

    # ===== 11. 综合评分 =====
    analysis = full_analysis(
        symbol=symbol,
        df=df,
        fundamental_data=fundamental_data,
        sentiment_data=sentiment_data,
        options_data=options_data,
        context_data=context_data,
        levels_data=levels_data,
        valuation_data=valuation_data,
        technical_signals=tech_signals,
    )

    # 附加验证和历史估值数据
    analysis.update(metadata)
    verified_us_equity = (data_mode == "provider" and market == "us" and ticker_info.get("quoteType") == "EQUITY"
                          and ticker_info.get("currency") == "USD"
                          and ticker_info.get("exchange") not in (None, "", "LOCAL", "N/A", "us")
                          and _calendar_zone(symbol, ticker_info) == EASTERN)
    analysis["snapshot"]["realized_volatility_20d_annualized_pct"] = volatility_snapshot(df) if verified_us_equity else None
    analysis["score_status"] = "descriptive"
    analysis["observed_at"] = datetime.now(timezone.utc).isoformat()
    analysis["live_info"] = live_info
    analysis["valuation_data"] = valuation_data
    coverage = _field_coverage(analysis, use_local, market)
    if skip_fundamentals:
        coverage["基本面"] = "not_requested"
    if skip_options:
        coverage["期权资金"] = "not_requested"
    analysis["score_evidence"]["field_coverage"] = coverage
    analysis["evidence_robustness"]["scope"] = {
        "data_mode": data_mode,
        "data_quality_status": quality_report.as_dict()["status"],
        "field_coverage": coverage,
    }

    return analysis


def run(symbols: list[str], verbose: bool = True, json_output: bool = False, use_local: bool = False,
        *, skip_fundamentals=False, skip_options=False) -> dict:
    """批量运行"""
    results = {}

    if verbose and not json_output:
        if use_local:
            source = "本地测试模式"
        else:
            markets = set(detect_market(s) for s in symbols)
            src_map = {"us": "Yahoo Finance", "cn": "akshare(东方财富)", "hk": "akshare(新浪)"}
            source = " / ".join(src_map.get(m, "?") for m in sorted(markets))
        console.print(f"\n[bold cyan]╔══════════════════════════════════════════════════════════╗[/bold cyan]")
        console.print(f"[bold cyan]║[/bold cyan]   📊 股票多维分析系统  |  标的: {', '.join(symbols):<30s} [bold cyan]║[/bold cyan]")
        console.print(f"[bold cyan]║[/bold cyan]   数据源: {source:<44s} [bold cyan]║[/bold cyan]")
        console.print(f"[bold cyan]╚══════════════════════════════════════════════════════════╝[/bold cyan]")

    for symbol in symbols:
        try:
            with redirect_stdout(sys.stderr) if json_output else nullcontext():
                analysis = analyze_symbol(symbol, verbose=verbose, use_local=use_local,
                                          skip_fundamentals=skip_fundamentals, skip_options=skip_options)
            results[symbol] = analysis
        except Exception as e:
            results[symbol] = {"error": str(e), "symbol": symbol}

    if json_output:
        print(json.dumps(_to_json(results), indent=2, ensure_ascii=False))
    else:
        for symbol, analysis in results.items():
            if "error" in analysis or analysis.get("score") is None:
                if len(results) == 1:
                    reason = analysis.get("error") or "缺少可用评分"
                    console.print(f"{symbol}: {reason}", style="red", markup=False)
                continue
            generate_report(analysis)

        if len(results) > 1:
            generate_summary_table(results)

    return results


def _to_json(results: dict) -> dict:
    """转 JSON"""
    out = {}
    for sym, a in results.items():
        if "error" in a or a.get("score") is None:
            out[sym] = {key: a[key] for key in ("error", "score_status", "data_mode", "bar_date", "ignored_partial_bar") if key in a}
            if not out[sym].get("error"):
                out[sym]["error"] = "缺少可用评分"
            if "quality_report" in a:
                out[sym]["data_quality"] = a["quality_report"].as_dict()
            continue
        fundamental = a.get("fundamental_data") or {}
        valuation = a.get("valuation_data") or {}
        context = a.get("context_data") or {}
        out[sym] = {
            "data_quality": a["quality_report"].as_dict(),
            "data_mode": a["data_mode"],
            "market": a.get("market"),
            "currency": (a.get("live_info") or {}).get("currency"),
            "bar_date": a["bar_date"],
            "observed_at": a["observed_at"],
            **({"ignored_partial_bar": a["ignored_partial_bar"]} if a.get("ignored_partial_bar") else {}),
            "score_status": a["score_status"],
            "score_evidence": a["score_evidence"],
            **({"score_sensitivity": a["score_sensitivity"]} if "score_sensitivity" in a else {}),
            **({"evidence_robustness": a["evidence_robustness"]} if "evidence_robustness" in a else {}),
            "fundamentals": {key: fundamental[key] for key in (
                "report_period", "growth_basis", "ttm", "roe_basis", "valuation", "growth",
                "profitability", "analyst", "report_notes") if key in fundamental},
            "valuation_history": {key: v for key, v in valuation.items() if key != "signals"},
            "market_context": {key: context[key] for key in (
                "benchmarks", "relative_strength", "market_regime") if key in context},
            "signal_votes": directional_votes(a["all_signals"]),
            "price": a["snapshot"]["price"],
            "score": a["score"],
            "recommendation": a["recommendation"][1],
            "trend": a["trend"],
            "snapshot": a["snapshot"],
            "bearish_signals": [s["name"] for s in a.get("bearish_signals", [])],
            "bullish_signals": [s["name"] for s in a.get("bullish_signals", [])],
            "levels": {
                "supports": a.get("levels_data", {}).get("supports", []) if a.get("levels_data") else [],
                "resistances": a.get("levels_data", {}).get("resistances", []) if a.get("levels_data") else [],
                "scenarios": a.get("levels_data", {}).get("break_scenarios", []) if a.get("levels_data") else [],
            } if a.get("levels_data") else None,
        }
    return out


def run_sector_rotation(verbose: bool = True, json_output: bool = False):
    """运行行业轮动排名分析"""
    result = get_sector_rotation(verbose=verbose)

    if json_output:
        # JSON 模式：简化输出
        out = {
            "timestamp": result["timestamp"],
            "flow": result["flow"],
            "flow_description": result["flow_description"],
            "rankings_20d": result["rankings"].get("20d", []),
            "leaders": [{"symbol": l["symbol"], "name": l["name"], "change_20d": l["change_20d"]} for l in result["leaders"]],
            "laggards": [{"symbol": l["symbol"], "name": l["name"], "change_20d": l["change_20d"]} for l in result["laggards"]],
            "sectors": [{k: v for k, v in s.items()} for s in result["sectors"]],
        }
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print_sector_rotation_report(result)

    return result


def run_market_status(verbose: bool = True, json_output: bool = False):
    """运行大盘状态灯分析"""
    status = get_market_status(verbose=verbose)

    if json_output:
        print(json.dumps(status, indent=2, ensure_ascii=False, default=str))
    else:
        print_market_status_report(status)

    return status


def main():
    parser = argparse.ArgumentParser(
        description="股票行情与方向信号分析",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python3.12 main.py                         # 分析 watchlist.json 中全部股票
  python3.12 main.py -s MSFT                 # 单只深度分析
  python3.12 main.py -s ADBE MSFT --json     # JSON 输出
  python3.12 main.py -s MSFT --interval 60   # 每小时刷新
  python3.12 main.py --sector                # 行业轮动排名
  python3.12 main.py --market-status         # 大盘状态灯
  python3.12 main.py --watchlist mylist.json # 指定自选股文件
  python3.12 main.py --init-watchlist        # 生成示例 watchlist.json
  python3.12 main.py --all                   # 全部跑一遍（大盘+行业+个股）
        """,
    )
    # === 个股分析 ===
    parser.add_argument("-s", "--symbols", nargs="+", help="股票代码")
    parser.add_argument("-i", "--interval", type=int, default=0, help="定时间隔（分钟）")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--no-fundamentals", action="store_true", help="跳过基本面")
    parser.add_argument("--no-options", action="store_true", help="跳过期权分析")
    parser.add_argument("--local", action="store_true", help="使用本地测试数据（不联网）")

    # Watchlist configuration
    parser.add_argument("--watchlist", type=str, default=None,
                        help="指定自选股配置文件路径（.json 或 .txt）")
    parser.add_argument("--init-watchlist", action="store_true",
                        help="生成示例 watchlist.json 文件")

    # Sector rotation analysis
    parser.add_argument("--sector", action="store_true",
                        help="运行行业轮动排名分析")

    # Market regime indicator
    parser.add_argument("--market-status", action="store_true",
                        help="运行大盘状态灯分析")

    # Full analysis: market + sector + individual stocks
    parser.add_argument("--all", action="store_true",
                        help="全部运行：大盘状态 + 行业轮动 + 个股分析")

    args = parser.parse_args()
    source_options = {"skip_fundamentals": args.no_fundamentals, "skip_options": args.no_options}
    if args.local and (args.sector or args.market_status or args.all):
        parser.error("--local 仅支持个股日线报告，板块和大盘报告需要联网")

    # === 处理 --init-watchlist ===
    if args.init_watchlist:
        path = create_example_watchlist()
        console.print(f"\n[green]✅ 已生成示例配置文件: {path}[/green]")
        console.print(f"[dim]   编辑该文件添加/删除股票，然后运行 python3.12 main.py[/dim]\n")
        return

    # === 确定股票列表 ===
    if args.symbols:
        symbols = args.symbols
        watchlist_file = None
    elif args.watchlist:
        symbols = load_watchlist(args.watchlist, verbose=not args.json)
        watchlist_file = args.watchlist
    else:
        symbols = load_watchlist(verbose=not args.json)  # 自动搜索 watchlist.json → .txt → config.SYMBOLS
        watchlist_file = None

    # Ticker alias resolution for -s arguments
    if args.symbols:
        from ticker_alias import resolve_symbols
        verbose_pre = not args.json
        symbols, _mapping = resolve_symbols(symbols, verbose=verbose_pre)

    verbose = not args.json

    # === 显示 watchlist 来源 ===
    if verbose and not args.sector and not args.market_status:
        source_info = get_watchlist_source_info(watchlist_file)
        print_watchlist_header(source_info)

    # === 处理 --sector ===
    if args.sector:
        run_sector_rotation(verbose=verbose, json_output=args.json)
        return

    # === 处理 --market-status ===
    if args.market_status:
        run_market_status(verbose=verbose, json_output=args.json)
        return

    # === 处理 --all（大盘 + 行业 + 个股）===
    if args.all:
        if verbose:
            console.print(f"\n[bold cyan]{'═'*60}[/bold cyan]")
            console.print(f"[bold cyan]  🚀 全量分析模式：大盘状态 → 行业轮动 → 个股分析[/bold cyan]")
            console.print(f"[bold cyan]{'═'*60}[/bold cyan]")

        # Step 1: 大盘状态
        if verbose:
            console.print(f"\n[bold]━━━ Step 1/3: 大盘状态灯 ━━━[/bold]")
        status = run_market_status(verbose=verbose, json_output=args.json)

        # Step 2: 行业轮动
        if verbose:
            console.print(f"\n[bold]━━━ Step 2/3: 行业轮动排名 ━━━[/bold]")
        rotation = run_sector_rotation(verbose=verbose, json_output=args.json)

        # Step 3: 个股分析（排除 ETF 代码，只分析个股）
        if verbose:
            console.print(f"\n[bold]━━━ Step 3/3: 个股分析 ━━━[/bold]")

        # 过滤掉 ETF 代码（SPY/QQQ/IWM/XLK 等），只保留个股
        etf_codes = {
            "SPY", "QQQ", "IWM", "DIA",
            "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLRE", "XLU", "XLC",
            "IGV", "SOXX", "ARKK",
        }
        individual_symbols = [s for s in symbols if s.upper() not in etf_codes]

        if individual_symbols:
            if args.interval > 0:
                _run_interval(individual_symbols, args.interval, verbose, args.json, args.local, **source_options)
            else:
                run(individual_symbols, verbose=verbose, json_output=args.json, use_local=args.local, **source_options)
        else:
            if verbose:
                console.print("[yellow]⚠️ watchlist 中没有个股代码，跳过个股分析[/yellow]")

        return

    # === 默认模式：个股分析 ===
    if args.interval > 0:
        _run_interval(symbols, args.interval, verbose, args.json, args.local, **source_options)
    else:
        run(symbols, verbose=verbose, json_output=args.json, use_local=args.local, **source_options)


def _run_interval(symbols: list[str], interval: int, verbose: bool, json_output: bool, use_local: bool,
                  **source_options):
    """定时刷新模式"""
    if verbose:
        console.print(f"[dim]⏰ 定时模式：每 {interval} 分钟刷新一次，Ctrl+C 退出[/dim]")
    while True:
        try:
            run(symbols, verbose=verbose, json_output=json_output, use_local=use_local, **source_options)
            if verbose:
                console.print(f"\n[dim]⏰ 下次刷新: {interval} 分钟后[/dim]")
            time.sleep(interval * 60)
        except KeyboardInterrupt:
            if verbose:
                console.print("\n[yellow]👋 已退出[/yellow]")
            break


if __name__ == "__main__":
    main()
