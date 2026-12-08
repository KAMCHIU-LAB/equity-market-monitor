"""Daily close-price percentiles and the latest provider-supplied PE snapshot."""

import numpy as np
import pandas as pd
import yfinance as yf
from fundamentals import TRAILING_PE_SOURCE, _safe_float


def _empty_result():
    return {
        "current_price": None, "current_pe": None, "forward_pe": None, "history_as_of": None,
        "price_percentile_1y": None, "price_percentile_3y": None, "price_percentile_5y": None,
        "price_vs_ma200": None, "pe_assessment": None, "signals": [],
    }


def _daily_closes(close):
    """Use one positive, finite weekday close per dated observation."""
    dates = pd.DatetimeIndex(pd.to_datetime(close.index, errors="coerce"))
    if dates.tz is not None:
        dates = dates.tz_localize(None)  # provider labels are exchange-local dates
    prices = pd.to_numeric(close, errors="coerce").set_axis(dates.normalize())
    valid = (prices.notna() & np.isfinite(prices) & prices.gt(0)
             & prices.index.notna() & (prices.index.weekday < 5)
             & ~prices.index.duplicated(keep=False))
    return prices.loc[valid].sort_index()


def _window_percentile(closes, years):
    """Allow a 14-day anniversary holiday, >=200 daily bars per year and no gap >21 days."""
    end = closes.index[-1]
    start = end - pd.DateOffset(years=years)
    window = closes.loc[start:]
    if window.index[0] > start + pd.Timedelta(days=14):
        return None
    if window.index.to_series().diff().max() > pd.Timedelta(days=21):
        return None
    for offset in range(years):
        upper = end - pd.DateOffset(years=offset)
        lower = end - pd.DateOffset(years=offset + 1)
        if ((window.index > lower) & (window.index <= upper)).sum() < 200:
            return None
    prior = window.iloc[:-1]
    current = window.iloc[-1]
    return round(float(100 * (prior.lt(current).sum() + 0.5 * prior.eq(current).sum()) / len(prior)), 1)


def _add_history(result, close, horizons, as_of=None):
    closes = _daily_closes(close)
    signals = result["signals"]
    if as_of is not None:
        # Caller supplies an exchange-local session label, not a wall-clock quote time.
        session = pd.Timestamp(as_of).tz_localize(None).normalize()
        closes = closes.loc[:session]
        if closes.empty or closes.index[-1] != session:
            last = str(closes.index[-1].date()) if not closes.empty else "无"
            signals.append({"name": f"缺少已确认交易日 {session.date()} 的估值收盘，最近记录 {last}",
                            "type": "neutral", "weight": 0})
            return 0
    if closes.empty:
        signals.append({"name": "无可用日期和收盘价", "type": "neutral", "weight": 0})
        return 0

    current = float(closes.iloc[-1])
    result["current_price"] = round(current, 2)
    result["history_as_of"] = closes.index[-1].date().isoformat()
    missing = []
    for years in horizons:
        pct = _window_percentile(closes, years)
        result[f"price_percentile_{years}y"] = pct
        if pct is None:
            missing.append(str(years))
    if missing:
        signals.append({"name": f"{'、'.join(missing)} 年价格分位覆盖不足",
                        "type": "neutral", "weight": 0})

    years = horizons[-1]
    pct = result[f"price_percentile_{years}y"]
    if pct is not None and pct > 90:
        signals.append({"name": f"{years}年价格分位 {pct}%（接近历史高位）", "type": "bearish", "weight": 1})
    elif pct is not None and pct < 20:
        signals.append({"name": f"{years}年价格分位 {pct}%（接近历史低位）", "type": "bullish", "weight": 2})

    last_200 = closes.tail(200)
    if len(last_200) == 200 and last_200.index.to_series().diff().max() <= pd.Timedelta(days=21):
        dev = round(100 * (current / float(last_200.mean()) - 1), 1)
        result["price_vs_ma200"] = dev
        if dev > 30:
            signals.append({"name": f"价格高于 MA200 {dev:.0f}%（大幅偏离均值）",
                            "type": "bearish", "weight": 2})
        elif dev < -20:
            signals.append({"name": f"价格低于 MA200 {abs(dev):.0f}%", "type": "bullish", "weight": 2})
    return len(closes)


def get_historical_valuation(symbol: str, *, as_of=None) -> dict:
    """Value closing history on the specified session; PE fields are current provider snapshots."""
    ticker = yf.Ticker(symbol)
    info = ticker.info or {}
    current_pe = _safe_float(info, "trailingPE")
    forward_pe = _safe_float(info, "forwardPE")
    quoted_price = _safe_float(info, "regularMarketPrice", "currentPrice")
    result = _empty_result()
    result["current_pe"] = round(current_pe, 1) if current_pe is not None else None
    result["forward_pe"] = round(forward_pe, 1) if forward_pe is not None else None
    result["current_price"] = round(quoted_price, 2) if quoted_price is not None and quoted_price > 0 else None

    try:
        history = ticker.history(period="5y")
        count = _add_history(result, history.get("Close", pd.Series(dtype=float)), (1, 3, 5), as_of)
        if count >= 200 and current_pe and current_pe > 0:
            if current_pe < 15:
                result["pe_assessment"] = "低估值区间（PE < 15）"
                result["signals"].append({"name": f"PE={current_pe:.0f} 处于绝对低估值区间", "type": "bullish", "weight": 2,
                                          "source_group": TRAILING_PE_SOURCE})
            elif current_pe < 20:
                result["pe_assessment"] = "合理偏低（PE 15-20）"
                result["signals"].append({"name": f"PE={current_pe:.0f} 估值合理偏低", "type": "bullish", "weight": 1,
                                          "source_group": TRAILING_PE_SOURCE})
            elif current_pe < 30:
                result["pe_assessment"] = "合理偏高（PE 20-30）"
            elif current_pe < 50:
                result["pe_assessment"] = "高估值区间（PE 30-50）"
                result["signals"].append({"name": f"PE={current_pe:.0f} 估值偏高", "type": "bearish", "weight": 1,
                                          "source_group": TRAILING_PE_SOURCE})
            else:
                result["pe_assessment"] = "极高估值（PE > 50）"
                result["signals"].append({"name": f"PE={current_pe:.0f} 估值极高", "type": "bearish", "weight": 2,
                                          "source_group": TRAILING_PE_SOURCE})
    except Exception as e:
        result["signals"].append({"name": f"历史估值计算异常: {e}", "type": "neutral", "weight": 0})

    if not result["signals"]:
        result["signals"].append({"name": "历史估值无方向信号", "type": "neutral", "weight": 0})
    return result


def get_historical_valuation_cn_hk(symbol, market, df):
    """Compute supported 1- and 3-year price windows from the supplied daily history."""
    result = _empty_result()
    close = df.get("close", pd.Series(dtype=float)) if df is not None else pd.Series(dtype=float)
    _add_history(result, close, (1, 3))
    if not result["signals"]:
        result["signals"].append({"name": "历史估值无方向信号", "type": "neutral", "weight": 0})
    return result
