import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import data_validator
import local_data
import main


class DailyBarQualityTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(data_validator, "datetime", wraps=datetime)
        self.now = clock.start().now
        self.addCleanup(clock.stop)
        self.bars = self.history()

    def history(self, end="2026-12-03"):
        day = pd.Timestamp(end)
        self.now.return_value = datetime(day.year, day.month, day.day, 23, tzinfo=timezone.utc)
        dates = pd.bdate_range(end=day - pd.Timedelta(days=1), periods=123).append(pd.DatetimeIndex([day]))
        prices = pd.Series(range(len(dates)), index=dates) * 0.05 + 100
        return pd.DataFrame({"open": prices, "high": prices + 1, "low": prices - 1,
                             "close": prices, "volume": 10000}, index=dates)

    def check(self, bars, symbol="AAPL", **info):
        return data_validator.validate_all(symbol, bars, info)

    def test_normal_and_flat_traded_bars(self):
        self.bars.loc[self.bars.index[-1], ["open", "high", "low", "close"]] = 106
        report = self.check(self.bars)
        self.assertFalse(report.errors or report.warnings)
        self.assertIn(f"{len(report.checks)}项", data_validator.generate_health_banner(report))

    def test_invalid_ranges_including_older_rows(self):
        for field, value in [("open", 150), ("close", 101.5), ("open", 98), ("low", 102)]:
            with self.subTest(field=field, value=value):
                bars = self.bars.copy()
                bars.iloc[0, bars.columns.get_loc(field)] = value
                report = self.check(bars)
                self.assertIn(str(bars.index[0].date()), " ".join(report.errors))
                self.assertIn("日内价格", " ".join(report.errors))

    def test_invalid_numbers(self):
        for field, value in [("high", float("inf")), ("low", float("nan")),
                             ("open", 0), ("close", 0), ("volume", -1), ("volume", float("nan"))]:
            with self.subTest(field=field, value=value):
                bars = self.bars.astype(float)
                bars.loc[bars.index[-1], field] = value
                report = data_validator.validate_all("AAPL", bars, {}, live_price=100)
                self.assertIn("2026-12-03", " ".join(report.errors))

    def test_zero_volume_context(self):
        cases = [
            ("AAPL", "2026-12-03", None, {}, "交易日", True),
            ("AAPL", "2026-11-26", None, {}, "休市", False),
            ("0700.HK", "2026-12-05", None, {}, "休市", False),
            ("0700.HK", "2026-12-03", "halted", {}, "停牌", False),
            ("0700.HK", "2026-12-03", "trading", {}, "交易日", True),
            ("600519.SS", "2026-12-03", None, {"marketState": "CLOSED"}, "交易日", True),
            ("600519.SS", "2026-10-07", None, {}, "休市", False),
            ("0700.HK", "2026-10-07", None, {}, "交易日", True),
            ("0700.HK", "2026-07-01", None, {}, "休市", False),
            ("0700.HK", "2025-07-01", None, {}, "状态待核实", True),
            ("NEE", "2019-11-18", None, {}, "状态待核实", True),
            ("^GSPC", "2026-12-03", None, {}, "指数", False),
        ]
        for symbol, end, status, info, reason, warn in cases:
            with self.subTest(symbol=symbol, end=end, status=status):
                bars = self.history(end)
                bars.loc[bars.index[-1], ["open", "high", "low", "close"]] = 106
                bars.loc[bars.index[-1], "volume"] = 0
                if status:
                    bars.loc[bars.index[-1], "session_status"] = status
                report = self.check(bars, symbol, **info)
                self.assertFalse(report.errors)
                self.assertEqual(bool(report.warnings), warn)
                details = " ".join(item["detail"] for item in report.checks)
                self.assertIn(reason, details)
                self.assertIn(end, details)

    def test_closed_or_halted_with_price_movement(self):
        for status in ["closed", "halted"]:
            with self.subTest(status=status):
                bars = self.bars.copy()
                bars.loc[bars.index[-1], "volume"] = 0
                bars.loc[bars.index[-1], "session_status"] = status
                self.assertIn("价格波动", " ".join(self.check(bars).warnings))

    def test_mixed_history_and_current_market_state(self):
        bars = self.bars
        bars.loc[bars.index[-2:], "volume"] = 0
        bars.loc[bars.index[-1], ["open", "high", "low", "close"]] = 106
        bars.loc[bars.index[-1], "session_status"] = "halted"
        report = self.check(bars, marketState="CLOSED")
        self.assertIn("2026-12-02", " ".join(report.warnings))
        self.assertIn("停牌", " ".join(c["detail"] for c in report.checks))

    def test_malformed_local_csv_stays_intact(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(local_data, "FIXTURE_DIR", Path(tmp)):
            path = Path(tmp) / "AAPL.csv"
            invalid_close = self.bars.astype({"close": "str"})
            invalid_close.loc[invalid_close.index[-1], "close"] = "bad"
            for broken in [self.bars.drop(columns="volume"), self.bars.iloc[:0], invalid_close]:
                broken.to_csv(path)
                original = path.read_bytes()
                with patch.object(sys, "argv", ["main.py", "--local", "-s", "AAPL", "--json"]), redirect_stdout(io.StringIO()) as out:
                    main.main()
                self.assertEqual(path.read_bytes(), original)
                result = json.loads(out.getvalue())["AAPL"]
                self.assertEqual(result["data_quality"]["status"], "error")
                self.assertNotIn("score", result)

    def test_first_local_run_outputs_json(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(local_data, "FIXTURE_DIR", Path(tmp)):
            with patch.object(sys, "argv", ["main.py", "--local", "-s", "AAPL", "--json"]), redirect_stdout(io.StringIO()) as out:
                main.main()
            self.assertIn("data_quality", json.loads(out.getvalue())["AAPL"])
            self.assertTrue((Path(tmp) / "AAPL.csv").is_file())

    def test_terminal_and_json_cli(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(local_data, "FIXTURE_DIR", Path(tmp)):
            for case, status, expected in [("clean", "ok", "数据健康"), ("bad", "error", "数据异常"),
                                           ("zero", "warning", "交易日"), ("closed", "ok", "休市")]:
                with self.subTest(case=case):
                    bars = self.history("2026-11-26" if case == "closed" else "2026-12-03")
                    if case == "bad":
                        bars.iloc[4, bars.columns.get_loc("open")] = 150
                    if case in ("zero", "closed"):
                        bars.loc[bars.index[-1], ["open", "high", "low", "close", "volume"]] = [106]*4 + [0]
                    bars.to_csv(Path(tmp) / "AAPL.csv")
                    for machine in [False, True]:
                        args = ["main.py", "--local", "-s", "AAPL"] + (["--json"] if machine else [])
                        with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()) as output:
                            main.main()
                        if machine:
                            result = json.loads(output.getvalue())["AAPL"]
                            self.assertEqual(result["data_quality"]["status"], status)
                            self.assertEqual("score" in result, case != "bad")
                        else:
                            self.assertIn(expected, output.getvalue())
