import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from evaluation.volatility_check import annualized_rms
from index_market_sessions import session_hours
from stock_risk import volatility_snapshot


class VolatilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        first = date(2026, 10, 1)
        days = [first + timedelta(days=i) for i in range(65)]
        cls.sessions = pd.DatetimeIndex([day for day in days if session_hours(day)])
        cls.bars = pd.DataFrame({"close": np.exp(np.arange(len(cls.sessions)) * .01) * 100}, index=cls.sessions)

    def test_exact_horizon_units_split_invariance_and_zero(self):
        value = 100 * .01 * np.sqrt(252)
        self.assertAlmostEqual(volatility_snapshot(self.bars), value)
        half_size = self.bars.copy()
        half_size["close"] *= .5
        self.assertAlmostEqual(volatility_snapshot(half_size), value)
        self.assertEqual(volatility_snapshot(self.bars.assign(close=17.0)), 0)
        self.assertIsNone(volatility_snapshot(self.bars.iloc[-20:]))

    def test_missing_session_and_bad_closes_are_unavailable(self):
        self.assertIsNone(volatility_snapshot(self.bars.drop(self.sessions[-4])))
        self.assertIsNone(volatility_snapshot(self.bars.iloc[::-1]))
        self.assertIsNone(volatility_snapshot(pd.concat([self.bars, self.bars.tail(1)])))
        for wrong in [float("nan"), float("inf"), 0, -1]:
            with self.subTest(close=wrong):
                bars = self.bars.copy()
                bars.loc[self.sessions[-6], "close"] = wrong
                self.assertIsNone(volatility_snapshot(bars))

    def test_frozen_calendar_and_known_venue_sessions_agree(self):
        self.assertEqual(volatility_snapshot(self.bars), volatility_snapshot(self.bars, expected_sessions=self.sessions))
        older = self.bars.copy()
        older.index = pd.bdate_range("2015-02-02", periods=len(older))
        self.assertIsNone(volatility_snapshot(older))
        self.assertAlmostEqual(volatility_snapshot(older, expected_sessions=older.index), 100 * .01 * np.sqrt(252))

    def test_strictly_future_target_keeps_first_return_and_twentieth_endpoint(self):
        prices = np.full(41, 100.)
        prices[21:] *= 1.1
        prices[40] *= .9
        live = self.bars.iloc[:21].copy()
        live["close"] = prices[:21]
        self.assertEqual(volatility_snapshot(live), 0)
        self.assertAlmostEqual(annualized_rms(prices[20:41]),
                               100 * np.sqrt(252 / 20 * (np.log(1.1) ** 2 + np.log(.9) ** 2)))
