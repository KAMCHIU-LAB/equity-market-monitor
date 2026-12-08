"""
市场背景分析模块
================
分析个股相对大盘/板块的强弱，以及大盘本身的趋势状态。
"""

import yfinance as yf
import pandas as pd
import numpy as np
from config import PERIOD, INTERVAL
from indicators import STOCK_DAILY_BARS_SOURCE, compare_indicator


# 基准 ETF（始终拉取）
BASE_BENCHMARKS = {
    "SPY": "标普500（大盘）",
    "QQQ": "纳斯达克100（科技股）",
}

# 行业 → 对标 ETF 映射
SECTOR_ETF_MAP = {
    "Technology": "IGV",                    # 软件/科技 → 软件ETF
    "Communication Services": "XLC",        # 通信服务 → 通信ETF
    "Financial Services": "XLF",            # 金融 → 金融ETF
    "Healthcare": "XLV",                    # 医疗 → 医疗ETF
    "Consumer Cyclical": "XLY",            # 消费周期 → 消费ETF
    "Consumer Defensive": "XLP",           # 必需消费 → 必需消费ETF
    "Energy": "XLE",                        # 能源 → 能源ETF
    "Industrials": "XLI",                   # 工业 → 工业ETF
    "Real Estate": "XLRE",                  # 房地产 → 房地产ETF
    "Utilities": "XLU",                     # 公用事业 → 公用事业ETF
    "Basic Materials": "XLB",              # 原材料 → 原材料ETF
}

SECTOR_ETF_NAMES = {
    "IGV": "软件板块 ETF",
    "XLC": "通信服务 ETF",
    "XLF": "金融板块 ETF",
    "XLV": "医疗板块 ETF",
    "XLY": "消费周期 ETF",
    "XLP": "必需消费 ETF",
    "XLE": "能源 ETF",
    "XLI": "工业 ETF",
    "XLRE": "房地产 ETF",
    "XLU": "公用事业 ETF",
    "XLB": "原材料 ETF",
}


def _get_sector_etf(symbol: str) -> tuple[str, str]:
    """
    根据股票的 GICS 行业分类，自动选择最合适的行业 ETF。
    返回: (ETF代码, ETF名称)
    """
    try:
        ticker = yf.Ticker(symbol)
        info = ticker.info or {}
        sector = info.get("sector", "")
        etf = SECTOR_ETF_MAP.get(sector, "")
        return etf, SECTOR_ETF_NAMES.get(etf, "")
    except Exception:
        return "", ""


def _session_day(stamp):
    return pd.Timestamp(stamp).tz_localize(None).normalize()


def _close_series(frame, as_of=None):
    """Retain holes so an incomplete window cannot masquerade as a full return."""
    empty = pd.Series(dtype=float, index=pd.DatetimeIndex([]))
    if frame is None or frame.empty or not isinstance(frame.index, pd.DatetimeIndex):
        return empty
    column = "Close" if "Close" in frame else "close"
    if column not in frame:
        return empty
    close = pd.to_numeric(frame[column], errors="coerce").copy()
    close.index = close.index.tz_localize(None).normalize()
    if not close.index.is_unique or not close.index.is_monotonic_increasing:
        return empty
    if as_of is not None:
        day = _session_day(as_of)
        close = close.loc[:day]
        if close.empty or close.index[-1] != day:
            return empty
    return close.where(np.isfinite(close) & close.gt(0))


def _fetch_close(symbol, as_of):
    try:
        frame = yf.Ticker(symbol).history(period=PERIOD, interval=INTERVAL)
    except Exception:
        frame = pd.DataFrame()
    return _close_series(frame, as_of)


def _change(close, sessions):
    window = close.tail(sessions + 1)
    if len(window) < sessions + 1 or window.isna().any():
        return None
    return (float(window.iloc[-1]) / float(window.iloc[0]) - 1) * 100


def _benchmarks(names, as_of):
    summaries, histories = {}, {}
    for symbol, name in names.items():
        close = _fetch_close(symbol, as_of)
        if close.empty or pd.isna(close.iloc[-1]):
            continue
        last = float(close.iloc[-1])
        ma50 = close.tail(50).mean(skipna=False) if len(close) >= 50 else None
        side = compare_indicator(last, ma50) if pd.notna(ma50) else None
        summaries[symbol] = {
            "name": name, "price": round(last, 2), "as_of": str(close.index[-1].date()),
            "above_ma50": side > 0 if side is not None else None, "ma50_position": side,
        }
        for days in (5, 20):
            change = _change(close, days)
            summaries[symbol][f"change_{days}d"] = round(change, 2) if change is not None else None
        histories[symbol] = close
    return summaries, histories


def get_market_context(symbol: str, *, as_of=None, stock_history=None) -> dict:
    """Compare the individual stock and US benchmarks over matching sessions."""
    stock = _fetch_close(symbol, as_of) if stock_history is None else _close_series(stock_history, as_of)
    if as_of is None and not stock.empty:
        as_of = stock.index[-1]
    sector_etf, sector_name = _get_sector_etf(symbol)
    names = dict(BASE_BENCHMARKS)
    if sector_etf:
        names[sector_etf] = sector_name
    benchmarks, histories = _benchmarks(names, as_of)
    relative = {}
    for ticker, days in (("SPY", 20), ("QQQ", 5)):
        reference = histories.get(ticker)
        stock_change = _change(stock, days)
        if reference is None or stock_change is None:
            continue
        benchmark_change = _change(reference, days)
        start = -(days + 1)
        if benchmark_change is None or not reference.index[start:].equals(stock.index[start:]):
            continue
        relative[f"vs_{ticker}_{days}d"] = {
            "stock_change": round(stock_change, 2),
            "benchmark_change": round(benchmark_change, 2),
            "excess_return": round(stock_change - benchmark_change, 2),
        }

    regime = _determine_market_regime(benchmarks)
    return {
        "benchmarks": benchmarks, "sector_etf": sector_etf, "sector_etf_name": sector_name,
        "relative_strength": relative, "market_regime": regime,
        "signals": _generate_context_signals(benchmarks, relative, regime),
    }


def _determine_market_regime(benchmark_data: dict, stock_df=None) -> dict:
    """The existing US rule needs both matching-date observations."""
    spy = benchmark_data.get("SPY", {})
    qqq = benchmark_data.get("QQQ", {})
    side = spy.get("ma50_position")
    change = qqq.get("change_20d")
    if side is None or change is None or not spy.get("as_of") or spy["as_of"] != qqq.get("as_of"):
        return {"label": "unknown", "description": "美股市场状态未评估，缺少同期 SPY 均线或 QQQ 20 日涨幅", "score": None}

    score = side
    if change > 3:
        score += 1
    elif change < -3:
        score -= 1
    if score >= 2:
        label = "risk_on"
        desc = "🟢 美股基准偏强"
    elif score <= -2:
        label = "risk_off"
        desc = "🔴 美股基准偏弱"
    else:
        label = "neutral"
        desc = "🟡 美股基准方向中性或有分歧"

    return {"label": label, "description": desc, "score": score}


def _generate_context_signals(benchmarks: dict, relative_strength: dict, regime: dict) -> list[dict]:
    """生成市场背景相关的信号"""
    signals = []

    # 大盘环境信号
    if regime["label"] == "risk_on":
        signals.append({"name": "大盘环境: 基准呈强势", "type": "bullish", "weight": 1})
    elif regime["label"] == "risk_off":
        signals.append({"name": "大盘环境: 基准呈弱势", "type": "bearish", "weight": 2})

    # 个股相对强弱
    if "vs_SPY_20d" in relative_strength:
        excess = relative_strength["vs_SPY_20d"]["excess_return"]
        if excess > 10:
            signals.append({"name": f"20日跑赢标普 {excess:g} 个百分点（显著强势）",
                            "source_group": STOCK_DAILY_BARS_SOURCE, "type": "bullish", "weight": 2})
        elif excess > 3:
            signals.append({"name": f"20日跑赢标普 {excess:g} 个百分点（相对强势）",
                            "source_group": STOCK_DAILY_BARS_SOURCE, "type": "bullish", "weight": 1})
        elif excess < -10:
            signals.append({"name": f"20日跑输标普 {-excess:g} 个百分点（显著弱势）",
                            "source_group": STOCK_DAILY_BARS_SOURCE, "type": "bearish", "weight": 2})
        elif excess < -3:
            signals.append({"name": f"20日跑输标普 {-excess:g} 个百分点（相对弱势）",
                            "source_group": STOCK_DAILY_BARS_SOURCE, "type": "bearish", "weight": 1})

    return signals


CN_BENCHMARKS = {"000001.SS": "上证综指", "399001.SZ": "深证成指", "399006.SZ": "创业板指"}
HK_BENCHMARKS = {"^HSI": "恒生指数", "^HSCE": "恒生国企指数"}


def get_market_context_cn_hk(symbol, market, *, as_of=None):
    names = {"cn": CN_BENCHMARKS, "hk": HK_BENCHMARKS}.get(market, {})
    benchmarks, _ = _benchmarks(names, as_of)
    regime = {"label": "unknown", "description": "本市场指数方向规则尚未验证，市场状态未评估", "score": None}
    return {
        "benchmarks": benchmarks, "sector_etf": "", "sector_etf_name": "",
        "relative_strength": {}, "market_regime": regime, "signals": [],
    }
