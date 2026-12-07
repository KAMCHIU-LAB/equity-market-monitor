"""Scheduled equity sessions for daily volume checks in Shanghai, Shenzhen and Hong Kong."""

from datetime import date, datetime, time, timedelta, timezone


# Official 2026 closure circulars. Weekends are handled separately.
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
# https://investor.szse.cn/disclosure/notice/general/t20251222_618087.html
MAINLAND_HOLIDAYS = frozenset(map(date.fromisoformat, (
    "2026-01-01", "2026-01-02", "2026-02-16", "2026-02-17", "2026-02-18",
    "2026-02-19", "2026-02-20", "2026-02-23", "2026-04-06", "2026-05-01",
    "2026-05-04", "2026-05-05", "2026-06-19", "2026-09-25", "2026-10-01",
    "2026-10-02", "2026-10-05", "2026-10-06", "2026-10-07",
)))

# https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2025/ce_SEHK_CT_075_2025.pdf
HK_HOLIDAYS = frozenset(map(date.fromisoformat, (
    "2026-01-01", "2026-02-17", "2026-02-18", "2026-02-19", "2026-04-03",
    "2026-04-06", "2026-04-07", "2026-05-01", "2026-05-25", "2026-06-19",
    "2026-07-01", "2026-10-01", "2026-10-19", "2026-12-25",
)))
HK_HALF_DAYS = frozenset(map(date.fromisoformat, ("2026-02-16", "2026-12-24", "2026-12-31")))
LOCAL_ZONE = timezone(timedelta(hours=8))


def asian_session_status(symbol: str, day: date, now_utc: datetime) -> str | None:
    """Classify a session date. 'trading' means its scheduled close has passed."""
    suffix = symbol.upper().rpartition(".")[2]
    if "." not in symbol or suffix not in {"HK", "SS", "SZ"}:
        return None
    if day.weekday() >= 5:
        return "closed"
    if day.year != 2026:
        return None

    if suffix == "HK":
        if day in HK_HOLIDAYS:
            return "closed"
        # Include the entire closing auction for both full and half sessions.
        # https://www.hkex.com.hk/en/Services/Trading-hours-and-Severe-Weather-Arrangements/Trading-Hours/Securities-Market?sc_lang=en
        close = time(12, 10) if day in HK_HALF_DAYS else time(16, 10)
    else:
        if day in MAINLAND_HOLIDAYS:
            return "closed"
        # Conservatively allow for after-hours fixed-price equity trades.
        # https://investor.szse.cn/institute/rules/t20200827_581076.html
        close = time(15, 30)

    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    return "trading" if now_utc >= datetime.combine(day, close, LOCAL_ZONE) else "pending"
