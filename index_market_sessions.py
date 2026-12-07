"""Regular US market sessions for the index signal monitor."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


EASTERN = ZoneInfo("America/New_York")
# Official NYSE calendar (Arca) for 2026–2028, checked against Nasdaq for 2026.
# https://www.nyse.com/trade/hours-calendars
# https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
CALENDAR_START = date(2026, 1, 1)
CALENDAR_END = date(2028, 12, 31)
HOLIDAYS = frozenset(map(date.fromisoformat, (
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    "2028-01-17", "2028-02-21", "2028-04-14", "2028-05-29", "2028-06-19",
    "2028-07-04", "2028-09-04", "2028-11-23", "2028-12-25",
)))
EARLY_CLOSES = frozenset(map(date.fromisoformat, (
    "2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24",
)))
DAILY_BAR_DELAY = timedelta(minutes=30)


def session_hours(day):
    if not CALENDAR_START <= day <= CALENDAR_END:
        raise ValueError("该日期超出已核对的美股交易日历范围")
    if day.weekday() >= 5 or day in HOLIDAYS:
        return None
    closing_hour = 13 if day in EARLY_CLOSES else 16
    return (
        datetime.combine(day, time(9, 30), EASTERN),
        datetime.combine(day, time(closing_hour), EASTERN),
    )


def week_final_session(today):
    """Return the nominal Friday and its scheduled last session."""
    friday = today + timedelta(days=4 - today.weekday())
    for days_before in range(5):
        day = friday - timedelta(days=days_before)
        if session_hours(day):
            return friday, day
    raise ValueError("当周没有正常交易日")


def next_market_open(day):
    while True:
        day += timedelta(days=1)
        hours = session_hours(day)
        if hours:
            return hours[0]


def published_sessions(start, now):
    day = start
    while day <= now.date():
        hours = session_hours(day)
        if hours and hours[1] + DAILY_BAR_DELAY <= now:
            yield day
        day += timedelta(days=1)
