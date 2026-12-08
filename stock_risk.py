"""Twenty-session adjusted-close realized volatility for validated US equity reports."""

from datetime import timedelta

import numpy as np
import pandas as pd

from data_validator import _session_dates
from index_market_sessions import CALENDAR_END, CALENDAR_START, EASTERN, session_hours


def annualized_rms(closes):
    """Return annualized percentage RMS of successive daily log returns."""
    prices = np.asarray(closes, dtype=float)
    if prices.ndim != 1 or len(prices) < 2 or not np.isfinite(prices).all() or (prices <= 0).any():
        return None
    returns = np.diff(np.log(prices))
    return float(100 * np.sqrt(252 * np.mean(returns ** 2)))


def volatility_snapshot(df, *, expected_sessions=None):
    """Use the last 21 consecutive completed US-session adjusted closes, ending at df's last row.

    Call after daily OHLCV validation. Historical replays supply their frozen, ordered
    US session index; the live path derives sessions from the checked exchange calendar.
    """
    if not isinstance(df, pd.DataFrame) or "close" not in df or len(df) < 21:
        return None
    try:
        actual = _session_dates(df.index, EASTERN)
    except (TypeError, ValueError, OverflowError):
        return None
    last = actual[-21:]
    if expected_sessions is None:
        first_day, last_day = last[0].date(), last[-1].date()
        if first_day < CALENDAR_START or last_day > CALENDAR_END:
            return None
        sessions = [day for i in range((last_day - first_day).days + 1)
                    if session_hours(day := first_day + timedelta(days=i))]
        expected = pd.DatetimeIndex(sessions)
    else:
        expected = expected_sessions[(expected_sessions >= last[0]) & (expected_sessions <= last[-1])]
    if not last.equals(expected):
        return None
    closes = pd.to_numeric(df["close"].iloc[-21:], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    return annualized_rms(closes)
