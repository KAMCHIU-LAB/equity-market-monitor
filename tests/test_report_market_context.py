import io
import unittest
from unittest.mock import patch

from rich.console import Console

import report


class MarketContextReportTests(unittest.TestCase):
    def test_flat_returns_missing_history_and_point_differences(self):
        output = io.StringIO()
        benchmarks = {
            "SPY": {"name": "S&P 500", "price": 600, "change_5d": 0.0, "change_20d": 0.0},
            "QQQ": {"name": "Nasdaq", "price": 500, "change_5d": None},
        }
        relative = {
            label: {"stock_change": change, "benchmark_change": 1.0, "excess_return": change - 1.0}
            for label, change in (("持平", 1.0), ("领先", 2.0), ("落后", 0.0))
        }
        with patch.object(report, "console", Console(file=output, width=120, color_system=None)):
            report._print_market_context({"benchmarks": benchmarks, "relative_strength": relative})
        rows = output.getvalue().splitlines()
        self.assertEqual(next(row for row in rows if "SPY" in row).count("+0.0%"), 2)
        self.assertEqual(next(row for row in rows if "QQQ" in row).count("—"), 2)
        for expected, difference in (("⚪ 持平", "+0.0"), ("🟢 领先", "+1.0"), ("🔴 落后", "-1.0")):
            self.assertIn(difference + " 个百分点", next(row for row in rows if expected in row))
