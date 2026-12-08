import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from evaluation.portfolio_scenarios import evaluate


def portfolio():
    return {
        "snapshot_date": "2025-01-09",
        "broker_securities_total": 100,
        "cash_complete": True,
        "net_asset_value": 125,
        "lots": [
            {"lot_id": "one", "symbol": "X", "market_value": 40},
            {"lot_id": "two", "symbol": "X", "market_value": 20},
            {"lot_id": "three", "symbol": "Y", "market_value": 40},
        ],
        "events": [
            {"date": "2025-01-07", "returns": {"X": -0.25, "Y": 0, "OTHER": 1}},
            {"date": "2025-01-09", "returns": {"X": 0.5}},
        ],
    }


class PortfolioScenariosTests(unittest.TestCase):
    def test_independent_events_and_repeated_symbol_lots(self):
        output = evaluate(portfolio())
        full, partial = output["events"]
        self.assertEqual(output["reconciliation_discrepancy"], 0)
        self.assertEqual((output["fx_shock"], output["cash_shock"]), (0, 0))
        rows = full["contributions"]
        self.assertEqual([row["lot_id"] for row in rows], ["one", "two", "three"])
        self.assertEqual([row["contribution_rmb"] for row in rows], [-10, -5, 0])
        self.assertEqual([row["mark_status"] for row in rows], ["good"] * 3)
        self.assertEqual(full["covered_market_value"], 100)
        self.assertEqual(full["covered_pnl_rmb"], -15)
        self.assertEqual(full["covered_pnl_pct_of_securities"], -15)
        self.assertEqual(full["securities_coverage_pct"], 100)
        self.assertEqual(full["whole_portfolio_return"], -0.12)
        self.assertEqual(partial["covered_market_value"], 60)
        self.assertEqual(partial["uncovered_market_value"], 40)
        self.assertEqual(partial["securities_coverage_pct"], 60)
        self.assertEqual(partial["covered_pnl_rmb"], 30)
        self.assertIsNone(partial["whole_portfolio_return"])
        self.assertEqual(partial["contributions"][-1]["mark_status"], "absent")
        self.assertIsNone(partial["contributions"][-1]["contribution_rmb"])
        self.assertNotIn("OTHER", json.dumps(output))

    def test_unidentified_lot_null_mark_and_control_gap(self):
        data = portfolio()
        data["lots"][-1]["symbol"] = None
        data["broker_securities_total"] = 120
        data["events"][0]["returns"]["X"] = None
        result = evaluate(data)
        self.assertEqual(result["reconciliation_discrepancy"], 20)
        missing, partial = result["events"]
        self.assertEqual(missing["uncovered_market_value"], 120)
        self.assertEqual(missing["securities_coverage_pct"], 0)
        self.assertIsNone(missing["whole_portfolio_return"])
        self.assertEqual(partial["uncovered_market_value"], 60)
        self.assertEqual(partial["securities_coverage_pct"], 50)
        self.assertEqual(partial["covered_pnl_pct_of_securities"], 25)
        self.assertIsNone(partial["whole_portfolio_return"])
        self.assertEqual(partial["contributions"][-1]["mark_status"], "absent")

    def test_control_gap_alone_withholds_whole_return(self):
        data = portfolio()
        data["broker_securities_total"] = 110
        event = evaluate(data)["events"][0]
        self.assertEqual(event["uncovered_market_value"], 10)
        self.assertIsNone(event["whole_portfolio_return"])

        data["broker_securities_total"] = 99.99
        result = evaluate(data)
        self.assertEqual(result["reconciliation_discrepancy"], -0.01)
        self.assertEqual(result["events"][0]["uncovered_market_value"], 0)
        self.assertIsNone(result["events"][0]["whole_portfolio_return"])

    def test_nav_gates_and_zero_control(self):
        for cash_complete in (True, False):
            with self.subTest(cash_complete=cash_complete):
                data = portfolio()
                data.update(cash_complete=cash_complete, net_asset_value=None)
                event = evaluate(data)["events"][0]
                self.assertEqual(event["securities_coverage_pct"], 100)
                self.assertIsNone(event["whole_portfolio_return"])
        data = portfolio()
        data.update(lots=[], broker_securities_total=0)
        event = evaluate(data)["events"][0]
        self.assertIsNone(event["securities_coverage_pct"])
        self.assertIsNone(event["covered_pnl_pct_of_securities"])
        self.assertEqual(event["whole_portfolio_return"], 0)
        data["net_asset_value"] = 0
        self.assertIsNone(evaluate(data)["events"][0]["whole_portfolio_return"])

    def test_invalid_input(self):
        cases = [
            (("snapshot_date",), "2025-02-30", "YYYY-MM-DD"),
            (("snapshot_date",), "2025-01-08", "precede"),
            (("events", 0, "date"), "20250107", "YYYY-MM-DD"),
            (("events", 1, "date"), "2025-01-07", "duplicate event date"),
            (("lots", 1, "lot_id"), "one", "duplicate lot_id"),
            (("lots", 0, "market_value"), -1, "market_value"),
            (("lots", 0, "market_value"), True, "market_value"),
            (("lots", 0, "kind"), "future", "spot securities"),
            (("lots", 0, "symbol"), "", "lot symbol"),
            (("broker_securities_total",), 95, "exceed"),
            (("broker_securities_total",), float("inf"), "broker_securities_total"),
            (("cash_complete",), "true", "boolean"),
            (("cash_complete",), False, "must be null"),
            (("net_asset_value",), 99, "cannot be below"),
            (("events", 0, "returns", "X"), -1.01, "return for X"),
            (("events", 0, "returns", "OTHER"), float("nan"), "return for OTHER"),
        ]
        for path, value, message in cases:
            with self.subTest(path=path, value=value):
                data = portfolio()
                field = data
                for part in path[:-1]:
                    field = field[part]
                field[path[-1]] = value
                with self.assertRaisesRegex(ValueError, message):
                    evaluate(data)

    def test_cli_uses_decimal_input_and_rejects_invalid_json(self):
        data = portfolio()
        data.update(broker_securities_total=0.3, net_asset_value=0.3, lots=[
            {"lot_id": "one", "symbol": "X", "market_value": 0.1},
            {"lot_id": "two", "symbol": "X", "market_value": 0.2},
        ])
        data["events"][0]["returns"]["X"] = -1
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            command = [sys.executable, "-m", "evaluation.portfolio_scenarios", str(path)]
            path.write_text(json.dumps(data), encoding="utf-8")
            valid = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(valid.returncode, 0, valid.stderr)
            self.assertEqual(json.loads(valid.stdout)["events"][0]["whole_portfolio_return"], -1)

            for raw, diagnostic in [
                ('{"lots":[],"lots":[]}', "duplicate JSON key"),
                (json.dumps(data).replace('"X": -1', '"X": NaN'), "return for X"),
            ]:
                with self.subTest(diagnostic=diagnostic):
                    path.write_text(raw, encoding="utf-8")
                    invalid = subprocess.run(command, capture_output=True, text=True)
                    self.assertEqual(invalid.returncode, 2)
                    self.assertEqual(invalid.stdout, "")
                    self.assertIn(diagnostic, invalid.stderr)


if __name__ == "__main__":
    unittest.main()
