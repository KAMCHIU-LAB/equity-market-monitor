"""
数据质量验证模块（加固版）
==========================
逐行核对日线价格、成交量，并汇总来源及时效检查。
"""

import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd

from equity_asia_sessions import LOCAL_ZONE, asian_session_status
from index_market_sessions import CALENDAR_START, CALENDAR_END, DAILY_BAR_DELAY, EASTERN, session_hours


class DataQualityReport:
    def __init__(self):
        self.can_analyze = False
        self.checks: list[dict] = []
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self.metrics: dict = {}
        self.cross_check_card: dict = {}  # 用于和富途交叉验证

    def add_check(self, name: str, passed: bool, detail: str = "", severity: str = "info"):
        self.checks.append({"name": name, "passed": passed, "detail": detail, "severity": severity})
        if not passed:
            if severity == "error":
                self.errors.append(f"[{name}] {detail}")
            elif severity == "warning":
                self.warnings.append(f"[{name}] {detail}")

    def is_healthy(self) -> bool:
        return len(self.errors) == 0

    def has_warnings(self) -> bool:
        return len(self.warnings) > 0

    def as_dict(self):
        status = "error" if self.errors else "warning" if self.warnings else "ok"
        return {"status": status, "errors": self.errors, "warnings": self.warnings,
                "checks": self.checks, "can_analyze": self.can_analyze,
                "latest_bar_date": self.metrics.get("last_data_date"),
                "expected_session": self.metrics.get("expected_session"),
                "as_of": self.metrics.get("as_of")}


def _add_bar_error(report, name, mask, columns):
    rows = columns.loc[mask]
    if rows.empty:
        report.add_check(name, True)
        return
    sample = rows.iloc[-1]
    values = ", ".join(f"{field}={value}" for field, value in sample.items())
    day = pd.Timestamp(rows.index[-1]).date()
    report.add_check(name, False, f"{len(rows)} 行异常，最近 {day}（{values}）", "error")


def _calendar_zone(symbol, info):
    if symbol.endswith((".SS", ".SZ", ".HK")):
        return LOCAL_ZONE
    exchange = info.get("exchange")
    if exchange in {"NYQ", "NMS", "NGM", "NCM", "ASE", "PCX", "BTS"}:
        return EASTERN
    if symbol in {"^GSPC", "^DJI", "^IXIC", "^NDX", "^RUT"}:
        return EASTERN
    if (exchange in {None, "", "LOCAL", "N/A", "us"}
            and info.get("quoteType") in (None, "EQUITY", "ETF")
            and re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", symbol)):
        return EASTERN
    return None


def _scheduled_session(symbol, info, day, now):
    zone = _calendar_zone(symbol, info)
    if zone == LOCAL_ZONE:
        return asian_session_status(symbol, day, now)
    if zone != EASTERN:
        return None
    if day.weekday() >= 5:
        return "closed"
    if CALENDAR_START <= day <= CALENDAR_END:
        hours = session_hours(day)
        if hours is None:
            return "closed"
        return "trading" if now >= hours[1] else "pending"
    return None


def latest_published_session(symbol, as_of=None, info=None):
    """Return the latest covered session past scheduled close and publication delay."""
    symbol = symbol.upper()
    info = info or {}
    zone = _calendar_zone(symbol, info)
    if zone is None:
        return None
    now = as_of if as_of is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("as_of must include its timezone")
    day = now.astimezone(zone).date()
    while True:
        status = _scheduled_session(symbol, info, day, now - DAILY_BAR_DELAY)
        if status is None:
            return None
        if status == "trading":
            return day
        day -= timedelta(days=1)


def _session_dates(index, zone):
    """Naive daily labels use venue dates. Convert aware timestamps to the venue first."""
    if not isinstance(index, pd.DatetimeIndex):
        if pd.api.types.infer_dtype(index, skipna=True) not in {"string", "date", "datetime", "datetime64"}:
            raise ValueError("日线索引需要日期")
        try:
            index = pd.DatetimeIndex(pd.to_datetime(index, format="mixed"))
        except ValueError:
            # CSV timestamp strings may carry different UTC offsets across DST.
            stamps = [pd.Timestamp(item) for item in index]
            if not all(stamp.tzinfo is not None for stamp in stamps):
                raise
            index = pd.DatetimeIndex(pd.to_datetime(stamps, utc=True))
    if index.hasnans:
        raise ValueError("存在空日期")
    if index.tz is not None:
        index = index.tz_convert(zone or index.tz).tz_localize(None)
    dates = index.normalize()
    if not dates.is_unique:
        raise ValueError("同一交易日包含重复记录")
    if not dates.is_monotonic_increasing:
        raise ValueError("日期未按交易顺序递增")
    return dates


def _check_freshness(report, symbol, info, df, now, zone):
    last = df.index[-1].date()
    today = now.astimezone(zone or timezone.utc).date()
    expected = latest_published_session(symbol, now, info)
    report.metrics.update(last_data_date=last.isoformat(),
                          expected_session=expected.isoformat() if expected else None)
    if last > today:
        report.add_check("数据时效性", False, f"最新日线 {last} 是未来日期，当地参考日期 {today}", "error")
    elif expected is None:
        age = (today - last).days
        # Time alone cannot resolve an exchange holiday. Do not accept arbitrarily old data.
        block = age > 14
        detail = f"交易日历未覆盖，最新日线 {last} 距参考日期 {age} 天，完整性待核实"
        report.add_check("数据时效性", False, detail, "error" if block else "warning")
    elif last > expected and _scheduled_session(symbol, info, last, now) != "closed":
        report.add_check("数据时效性", False, f"{last} 未到日线确认时间，最近应有完整日线 {expected}", "error")
    elif pd.Timestamp(expected) not in df.index:
        report.add_check("数据时效性", False, f"缺少最近应有完整交易日 {expected}，最新记录 {last}", "error")
    elif last > expected and df["volume"].iloc[-1] != 0:
        report.add_check("数据时效性", False, f"休市日 {last} 记录了非零成交量，最近交易日 {expected}", "error")
    else:
        report.add_check("数据时效性", True, f"已包含最近应有完整交易日 {expected}，最新记录 {last}")


def _zero_volume_reason(symbol, info, stamp, row, now):
    """Use instrument metadata and the session of this bar, even for historical data."""
    if symbol.startswith("^") or info.get("quoteType") == "INDEX":
        return "指数，成交量字段可为零", False

    day = pd.Timestamp(stamp).date()  # daily indices carry the exchange's session date
    status = str(row.get("session_status", "")).strip().lower()
    if status not in {"trading", "closed", "halted"}:
        status = _scheduled_session(symbol, info, day, now)
    if status == "pending":
        return "该交易时段尚未结束，成交量待确认", True
    if status in {"closed", "halted"}:
        label = "休市" if status == "closed" else "停牌"
        if row["high"] != row["low"]:
            return f"{label}记录有价格波动，请核对", True
        return f"{label}，平价零量", False
    if status == "trading":
        return "交易日零成交量，请核对停牌记录或行情源", True
    return "交易状态待核实，请核对交易日历或停牌记录", True


def _check_zero_volume(report, symbol, df, info, now):
    zeros = df.loc[df["volume"].eq(0)]
    report.metrics["zero_volume_rows"] = len(zeros)
    if zeros.empty:
        report.add_check("零成交量", True, "各行均有成交量")
        return
    groups = {}
    for stamp, row in zeros.iterrows():
        reason = _zero_volume_reason(symbol.upper(), info, stamp, row, now)
        groups.setdefault(reason, []).append(pd.Timestamp(stamp).date())
    for (reason, warn), dates in groups.items():
        detail = f"{reason}（{len(dates)} 行，最近 {max(dates)}）"
        report.add_check("零成交量", not warn, detail, "warning" if warn else "info")


def _positive_price(value):
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    return price if np.isfinite(price) and price > 0 else None


def validate_all(symbol: str, df: pd.DataFrame, info: dict, live_price: Optional[float] = None,
                 *, as_of: Optional[datetime] = None) -> DataQualityReport:
    """核对 OHLCV 原始数据后再执行时效与行情源检查。"""
    report = DataQualityReport()

    if df is None or df.empty:
        report.add_check("数据非空", False, "DataFrame 为空", "error")
        return report

    report.metrics["rows"] = len(df)

    # --- 1. 必要列 ---
    required = ["open", "high", "low", "close", "volume"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        report.add_check("必要列", False, f"缺少: {missing}", "error")
        return report

    symbol = symbol.upper()
    now_utc = as_of if as_of is not None else datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        raise ValueError("as_of must include its timezone")
    now_utc = now_utc.astimezone(timezone.utc)
    report.metrics["as_of"] = now_utc.isoformat()
    zone = _calendar_zone(symbol, info)
    if zone is None and info.get("exchangeTimezoneName"):
        try:
            zone = ZoneInfo(info["exchangeTimezoneName"])
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            pass
    try:
        dates = _session_dates(df.index, zone)
    except (TypeError, ValueError, OverflowError) as exc:
        report.add_check("日线日期", False, f"日期无效或顺序错误（{exc}）", "error")
        return report
    df = df.set_axis(dates)
    prices = ["open", "high", "low", "close"]
    numeric = df[required].apply(pd.to_numeric, errors="coerce")
    ohlc = numeric[prices]
    invalid_price = (ohlc.isna() | ~np.isfinite(ohlc) | ohlc.le(0)).any(axis=1)
    _add_bar_error(report, "价格有效性", invalid_price, df[prices])

    high, low = ohlc["high"], ohlc["low"]
    outside = (ohlc["open"].gt(high) | ohlc["close"].gt(high) |
               ohlc["open"].lt(low) | ohlc["close"].lt(low) | low.gt(high))
    _add_bar_error(report, "日内价格范围", outside & ~invalid_price, df[prices])
    volume = numeric["volume"]
    _add_bar_error(report, "成交量有效性", volume.isna() | ~np.isfinite(volume) | volume.lt(0), df[["volume"]])
    if report.errors:
        return report
    # Retain optional per-bar metadata from local CSVs.
    df = df.assign(**{field: numeric[field] for field in required})
    _check_zero_volume(report, symbol, df, info, now_utc)

    # 极端跳空 (>20% 单日)
    returns = df["close"].pct_change().dropna()
    extreme = returns[abs(returns) > 0.20]
    if len(extreme) > 0:
        report.add_check("价格连续性", False,
                        f"{len(extreme)} 天收盘变动 >20%，最近 {extreme.index[-1].date()}（需核对复权或原始行情）",
                        "error")
    else:
        report.add_check("价格连续性", True, "无异常跳空")

    _check_freshness(report, symbol, info, df, now_utc, zone)

    last_close = float(df["close"].iloc[-1])
    live_price = _positive_price(live_price)
    prev_close_info = _positive_price(info.get("previousClose"))
    report.metrics.update(last_close=round(last_close, 2), live_price=live_price, is_backfilled=None)
    if live_price is not None and abs(last_close - live_price) < 0.01:
        report.add_check("收盘价来源", True, "日线收盘与报价相近，回填来源未核实")
    if prev_close_info is not None:
        supplied_day = info.get("previousCloseDate")
        try:
            compare_date = _session_dates(pd.Index([supplied_day]), zone)[0]
        except (TypeError, ValueError, OverflowError):
            compare_date = None
        if compare_date is not None and compare_date in df.index:
            close = float(df.at[compare_date, "close"])
            diff = abs(close - prev_close_info) / prev_close_info
            report.add_check("同日收盘核对", diff <= 0.03,
                             f"{compare_date.date()} 日线 {close:.2f}，报价源昨收 {prev_close_info:.2f}，差异 {diff:.1%}",
                             "error" if diff > 0.03 else "info")
        else:
            report.add_check("同日收盘核对", True, "报价源昨收缺少可匹配的交易日期，未作同日比较")

    # --- 5. 货币单位 ---
    currency = info.get("currency", "USD")
    exchange = info.get("exchange", "N/A")
    report.metrics["currency"] = currency
    report.metrics["exchange"] = exchange

    if currency != "USD":
        report.add_check("货币单位", True,
                        f"非美元计价 ({currency})，分析数值为{currency}，请注意",
                        "warning")
    else:
        report.add_check("货币单位", True, "USD ✓")

    # --- 6. 市场状态 ---
    market_state = info.get("marketState", "UNKNOWN")
    report.metrics["market_state"] = market_state

    if market_state == "PRE":
        report.add_check("市场状态", True,
                        "盘前交易中 — 实时价可能变动，收盘价尚未确定",
                        "warning")
    elif market_state == "POST":
        report.add_check("市场状态", True,
                        "盘后交易中 — 实时价可能与明日开盘价有偏差",
                        "warning")
    elif market_state == "REGULAR":
        report.add_check("市场状态", True, "正常交易时段")
    else:
        report.add_check("市场状态", True, f"市场状态: {market_state}")

    # --- 7. 拆股/分红 ---
    # 这项在 data_fetcher 层面已处理，这里只做最终检查
    # 如果 5 年内有拆股，检查价格是否连续
    if len(df) > 100:
        recent_returns = returns.tail(100)
        max_move = recent_returns.abs().max()
        if max_move > 0.5:
            report.add_check("拆股复权", True,
                           f"近100天最大单日波动 {max_move:.1%}（可能未复权拆股）",
                           "warning")
        else:
            report.add_check("拆股复权", True, "无异常复权问题")

    report.can_analyze = not report.errors
    # Keep legacy keys for existing display clients.
    report.cross_check_card = {
        "股票代码": symbol,
        "数据日期": report.metrics.get("last_data_date", "?"),
        "数据时效": report.metrics.get("expected_session") or "日历待核实",
        "收盘价(yf)": f"{last_close:.2f}",
        "实时价(yf)": f"{live_price:.2f}" if live_price else "N/A",
        "昨收(info)": f"{prev_close_info:.2f}" if prev_close_info else "N/A",
        "货币": currency,
        "交易所": exchange,
        "市场状态": market_state,
    }

    return report


def generate_health_banner(report: DataQualityReport) -> str:
    if not report.is_healthy():
        return f"🔴 数据异常 ({len(report.errors)}个错误)"
    if report.has_warnings():
        return f"🟡 数据可用 ({len(report.warnings)}个告警)"
    if not report.checks:
        return "⚪ 未验证"
    return f"🟢 数据健康（{len(report.checks)}项检查通过）"


def print_validation_log(report: DataQualityReport):
    """打印验证日志"""
    from rich.console import Console
    console = Console()

    m = report.metrics
    console.print(f"  [dim]数据: {m.get('rows','?')}行 | "
                 f"{m.get('last_data_date','?')} | "
                 f"{m.get('last_close','?')} | "
                 f"{m.get('currency','?')} | "
                 f"{m.get('exchange','?')} | "
                 f"{generate_health_banner(report)}[/dim]")

    for w in report.warnings:
        console.print(f"  ⚠️  [yellow]{w}[/yellow]")
    for e in report.errors:
        console.print(f"  🚨 [red bold]{e}[/red bold]")


def print_cross_check_card(report: DataQualityReport):
    """打印交叉验证卡片 — 和富途对比用"""
    from rich.console import Console
    from rich.table import Table
    from rich import box
    console = Console()

    card = report.cross_check_card
    if not card:
        return

    table = Table(title="🔍 数据交叉验证卡（请与富途对比）", box=box.ROUNDED, border_style="yellow")
    table.add_column("字段", style="cyan", width=14)
    table.add_column("行情字段", style="white", width=20)
    table.add_column("富途值（手动填入）", style="yellow", width=20)
    table.add_column("一致?", width=8)

    key_fields = ["数据日期", "收盘价(yf)", "实时价(yf)", "货币", "市场状态"]
    for f in key_fields:
        if f in card:
            label = {"收盘价(yf)": "日线收盘", "实时价(yf)": "独立报价（如有）", "昨收(info)": "行情源昨收"}.get(f, f)
            table.add_row(label, str(card[f]), "________", "⬜")

    console.print(table)
    console.print("  [dim]核对时请对齐标的、日期、货币和复权口径。字段一致仅能说明本次对照相符。[/dim]")


# 兼容旧接口
validate_price_data = validate_all
validate_info_data = lambda info, symbol: DataQualityReport()
