import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import urlparse

from evaluation import watchlist_stress as stress
from index_market_sessions import session_hours


class WatchlistStressTests(unittest.TestCase):
    now = datetime(2026, 12, 7, 17, tzinfo=timezone.utc)

    def test_only_published_bars_and_adjacent_returns(self):
        days = stress.trailing_sessions(self.now)
        self.assertEqual((len(days), str(days[-1])), (121, "2026-12-04"))
        a, b, c = days[:3]
        self.assertEqual(stress.paired_returns({a: 2., c: 3.}, [a, b, c]), {})

    def test_adjusted_close_uses_confirmed_traded_prices(self):
        days = stress.trailing_sessions(self.now)[:3]
        meta = dict(symbol="AAPL", currency="USD", exchangeTimezoneName="America/New_York",
                    exchangeName="NMS", dataGranularity="1d", instrumentType="EQUITY")
        quotes = dict(open=[100]*3, close=[100]*3, low=[99]*3, high=[101]*3, volume=[10,10,0])
        record = dict(meta=meta, timestamp=[int(session_hours(d)[0].timestamp()) for d in days],
                      indicators={"quote": [quotes], "adjclose": [{"adjclose": [79,80,100]}]})
        raw = json.dumps({"chart": {"result": [record]}}).encode()
        self.assertEqual(stress.adjusted_closes(raw, "AAPL", days), {days[0]:79, days[1]:80})
        with self.assertRaises(ValueError):
            stress.adjusted_closes(raw, "SPY", days)

    def test_equal_dates_full_denominator_and_verified_symbol_change(self):
        days = stress.trailing_sessions(self.now)
        closes = {d: 500-i for i,d in enumerate(days)}
        partial = dict(closes)
        del partial[days[-3]]
        def series(raw, symbol, _):
            return partial if symbol == "NEW" else closes
        fetched = []
        def fetch(url):
            fetched.append(urlparse(url).path.split("/")[-1])
            return b"input"
        with patch.object(stress, "adjusted_closes", side_effect=series):
            r = stress.analyze(["SPY","NEW","0700.HK","PSTG"], self.now, fetch=fetch)
            self.assertEqual(fetched, ["SPY","NEW","P"])
            self.assertEqual([e["date"] for e in r["events"]], [d.isoformat() for d in days[-5:]])
            self.assertEqual(r["symbols"]["NEW"]["status"], "missing_prices")
            self.assertEqual(r["symbols"]["0700.HK"]["status"], "unsupported")
            self.assertEqual(r["symbols"]["SPY"]["worse_than_spy_days"], 0)
            self.assertAlmostEqual(r["symbols"]["SPY"]["beta_120"], 1.0)
            self.assertIn("PSTG → P", stress.markdown(r))
            self.assertIn("2/2", stress.markdown(r))
        with patch.object(stress, "adjusted_closes", return_value=partial):
            with self.assertRaisesRegex(ValueError, "SPY"):
                stress.analyze(["NEW"], self.now, fetch=fetch)

    def test_missing_non_event_day_preserves_events_but_withholds_beta(self):
        days = stress.trailing_sessions(self.now)
        prices = {d: 500-i for i, d in enumerate(days)}
        partial = prices.copy()
        del partial[days[9]]
        with patch.object(stress, "adjusted_closes", side_effect=[prices, partial]):
            result = stress.analyze(["AAPL"], self.now, fetch=lambda _: b"raw")
        row = result["symbols"]["AAPL"]
        self.assertEqual((row["status"], row["paired_return_count"], row["beta_120"]), ("ok", 118, None))
