import unittest
from datetime import date, datetime, timezone

from equity_asia_sessions import asian_session_status


class AsianSessionTests(unittest.TestCase):
    def test_exchange_specific_holidays_and_resumptions(self):
        as_of = datetime(2027, 1, 1, tzinfo=timezone.utc)
        for day, mainland, hong_kong in [
            ("2026-01-02", "closed", "trading"),
            ("2026-02-16", "closed", "trading"),
            ("2026-02-19", "closed", "closed"),
            ("2026-02-24", "trading", "trading"),
            ("2026-02-28", "closed", "closed"),
            ("2026-04-07", "trading", "closed"),
            ("2026-07-01", "trading", "closed"),
            ("2026-09-25", "closed", "trading"),
            ("2026-10-07", "closed", "trading"),
            ("2026-10-08", "trading", "trading"),
        ]:
            for symbol, expected in [("600000.SS", mainland), ("000001.SZ", mainland),
                                     ("0700.HK", hong_kong)]:
                with self.subTest(day=day, symbol=symbol):
                    self.assertEqual(asian_session_status(symbol, date.fromisoformat(day), as_of),
                                     expected)

    def test_hong_kong_half_days_wait_for_end_of_closing_auction(self):
        for day in ["2026-02-16", "2026-12-24", "2026-12-31"]:
            for time, status in [("04:09:59", "pending"), ("04:10:00", "trading")]:
                with self.subTest(day=day, time=time):
                    at = datetime.fromisoformat(f"{day}T{time}+00:00")
                    self.assertEqual(asian_session_status("0700.hk", at.date(), at), status)

    def test_full_day_end_uses_exchange_clock(self):
        day = date(2026, 12, 3)
        for symbol, time, expected in [
            ("000001.SZ", "07:29:59", "pending"),
            ("600000.SS", "07:30:00", "trading"),
            ("0700.HK", "08:09:59", "pending"),
            ("0700.HK", "08:10:00", "trading"),
        ]:
            with self.subTest(symbol=symbol, time=time):
                at = datetime.fromisoformat(f"{day}T{time}+00:00")
                self.assertEqual(asian_session_status(symbol, day, at), expected)

    def test_future_day_and_unknown_market_or_year(self):
        as_of = datetime(2026, 12, 2, 20, tzinfo=timezone.utc)
        self.assertEqual(asian_session_status("000001.SZ", date(2026, 12, 4), as_of), "pending")
        self.assertEqual(asian_session_status("0700.HK", date(2026, 12, 3), as_of), "pending")
        self.assertIsNone(asian_session_status("AAPL", date(2026, 12, 5), as_of))
        self.assertIsNone(asian_session_status("0700.HK", date(2027, 1, 1), as_of))
        self.assertEqual(asian_session_status("0700.HK", date(2027, 1, 2), as_of), "closed")
