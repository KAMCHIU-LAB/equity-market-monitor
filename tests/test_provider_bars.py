import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

import data_validator
import main
import multi_fetcher


class ProviderBarTests(unittest.TestCase):
    def us_history(self):
        # The UTC label falls on the next date after an evening New York timestamp.
        local = pd.bdate_range(end="2026-12-07", periods=64, tz="America/New_York")
        return pd.DataFrame({"Open": 100., "High": 102., "Low": 99., "Close": 101.,
                             "Volume": 200, "Adj Close": 78., "Dividends": 0.},
                            index=(local + pd.Timedelta(hours=20)).tz_convert("UTC"))

    def test_yahoo_preserves_missing_ohlcv_and_timezones(self):
        bars = self.us_history()
        bars.loc[bars.index[1], "Close"] = float("nan")
        bars.loc[bars.index[-1], ["Open", "High", "Low", "Close"]] = float("nan")
        ticker = Mock()
        ticker.history.return_value = bars.copy()
        ticker.info = {"regularMarketPrice": 123., "regularMarketOpen": 121.,
                       "regularMarketDayHigh": 124., "regularMarketDayLow": 120.}
        with patch.object(main.yf, "Ticker", return_value=ticker), redirect_stdout(io.StringIO()) as out:
            result = multi_fetcher.fetch_stock_data_multi("AAPL")
        self.assertTrue(result.index.equals(bars.index))
        self.assertEqual(result.columns.tolist(), ["open", "high", "low", "close", "volume"])
        self.assertEqual(result["close"].iloc[0], 101.)
        self.assertTrue(pd.isna(result["close"].iloc[1]))
        self.assertTrue(result.iloc[-1][["open", "high", "low", "close"]].isna().all())
        self.assertNotRegex(out.getvalue().lower(), r"\bnan\b")
        ticker.history.assert_called_once_with(period="6mo", interval="1d", keepna=True, auto_adjust=True)

    def test_normal_us_provider_entry_quarantines_a_missing_completed_close(self):
        for position in (5, -1):
            bars = self.us_history().tz_convert("America/New_York")
            bars.loc[bars.index[position], "Close"] = float("nan")
            ticker = Mock()
            ticker.history.return_value = bars
            ticker.info = {"exchange": "NMS", "currency": "USD", "regularMarketPrice": 101.}
            with self.subTest(position=position), patch.object(main.yf, "Ticker", return_value=ticker), \
                    patch.object(data_validator, "datetime", wraps=datetime) as clock, \
                    patch.object(main, "calc_all_indicators", side_effect=AssertionError("invalid bar scored")), \
                    redirect_stdout(io.StringIO()):
                clock.now.return_value = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
                result = main.analyze_symbol("AAPL", verbose=False)
                self.assertEqual(result["score_status"], "invalid_data")
                self.assertNotIn("score", result)
                self.assertTrue(any("close" in error for error in result["quality_report"].errors))

    def test_akshare_preserves_rows_and_uses_running_interpreter(self):
        records = [
            {"date": "2026-12-03", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 15},
            {"date": "2026-12-04", "open": 10, "high": 11, "low": 9, "close": None, "volume": 20},
            {"date": "2026-12-07", "open": 10, "high": 11, "low": 9, "close": None, "volume": 20},
        ]
        for symbol in ("600000.SS", "0700.HK"):
            response = subprocess.CompletedProcess([], 0, stdout=json.dumps(records), stderr="")
            with self.subTest(symbol=symbol), patch.object(sys, "executable", "/fixture/venv/bin/python"), \
                    patch("subprocess.run", return_value=response) as runner, redirect_stdout(io.StringIO()):
                result = multi_fetcher.fetch_stock_data_multi(symbol)
                self.assertEqual(runner.call_args.args[0][0], sys.executable)
                self.assertEqual(result.index.tolist(), [pd.Timestamp(r["date"]) for r in records])
                self.assertEqual(result["close"].isna().tolist(), [False, True, True])
                self.assertEqual(result["volume"].tolist(), [15, 20, 20])

    def test_child_serialization_exposes_missing_fields_to_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder, "akshare.py")
            fake.write_text("import pandas as pd\n"
                            "def stock_zh_a_hist(**kwargs):\n"
                            "    return pd.DataFrame([{'日期': '2026-12-07', '开盘': 10,"
                            "'最高': 11, '最低': 9, '成交量': 20}])\n", encoding="utf-8")
            with patch.dict(os.environ, {"PYTHONPATH": folder}), redirect_stdout(io.StringIO()):
                df = multi_fetcher.fetch_stock_data_multi("600000.SS")
            self.assertEqual(df.index[0], pd.Timestamp("2026-12-07"))
            self.assertEqual(df["open"].iloc[0], 10)
            report = data_validator.validate_all("600000.SS", df, {}, as_of=datetime(
                2026, 12, 8, 2, tzinfo=timezone.utc))
            self.assertFalse(report.can_analyze)
            self.assertTrue(any("close" in error for error in report.errors))

    def test_primary_retry_keeps_requested_dates_and_hk_symbol(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder, "calls.jsonl")
            Path(folder, "akshare.py").write_text(
                "import os, json, pandas as pd\n"
                "def stock_hk_hist(**kwargs):\n"
                "    log = os.environ['FIXTURE_CALLS']\n"
                "    retry = os.path.isfile(log)\n"
                "    with open(log, 'a') as f: print(json.dumps(kwargs), file=f)\n"
                "    if not retry: return pd.DataFrame()\n"
                "    return pd.DataFrame([{'日期': '2026-12-07', '开盘': 10, '最高': 11,"
                "'最低': 9, '收盘': 10, '成交量': 20}])\n", encoding="utf-8")
            with patch.dict(os.environ, {"PYTHONPATH": folder, "FIXTURE_CALLS": str(log)}), \
                    redirect_stdout(io.StringIO()):
                result = multi_fetcher.fetch_stock_data_multi("0700.HK")
            self.assertEqual(result["close"].iloc[0], 10)
            first, retry = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(first["start_date"], retry["start_date"])
            self.assertEqual(first["end_date"], retry["end_date"])
            self.assertEqual(first["symbol"], "00700")
