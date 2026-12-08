"""Apply dated returns to a current portfolio: python -m evaluation.portfolio_scenarios input.json.

The JSON object has six required fields:
- snapshot_date: YYYY-MM-DD, on or after every event date.
- broker_securities_total: independent, nonnegative broker securities market
  value in RMB, including unlisted or unidentified lots.
- cash_complete: boolean. net_asset_value must be null if false.
- net_asset_value: trusted RMB NAV or null if unconfirmed. A supplied NAV
  must cover broker securities because the model supports only nonnegative
  cash and long-only spot securities, without debt or other assets.
- lots: array of objects with unique nonblank lot_id, symbol (a nonblank
  listing identifier or null), and nonnegative market_value in RMB. An
  optional kind must be "spot". Several lots can share a symbol.
- events: array of objects with unique date (YYYY-MM-DD) and returns, an
  object mapping exact listing identifiers to fractional JSON numbers
  (e.g. -0.12 for a 12% loss, minimum -1) or null. Missing keys and null
  marks are absent; zero is a good mark. Marks outside current known
  listings do not appear in the output.

Each event is independent and uses snapshot exposures with zero FX and cash
shock. Covered P&L is the sum of marked lot contributions. Coverage and
covered P&L percentages use the independent broker securities total, with
null percentages for a zero denominator. Reconciliation discrepancy is
broker total minus the sum of listed lots (including unidentified lots).
A lot subtotal above the control by more than one RMB cent is rejected;
a smaller overage is reported as a signed discrepancy, so reported coverage
can exceed 100% by that amount. Uncovered exposure is unmarked lot value
plus any positive reconciliation gap. Whole-portfolio return is fractional
and requires exact reconciliation, zero uncovered exposure, complete cash,
and a positive confirmed NAV. RMB amounts and ratios are emitted as JSON
numbers.
"""

import argparse
import json
import math
from datetime import date
from decimal import Decimal, DecimalException
from fractions import Fraction


def _record(value, fields, label, optional=()):
    if not isinstance(value, dict) or not set(fields) <= value.keys():
        raise ValueError(f"{label} requires fields: {', '.join(fields)}")
    if value.keys() - set(fields) - set(optional):
        raise ValueError(f"{label} has unsupported fields")
    return value


def _array(value, label):
    if not isinstance(value, list):
        raise ValueError(f"{label} must be an array")
    return value


def _identifier(value, label):
    if not isinstance(value, str) or not value or value.strip() != value:
        raise ValueError(f"{label} must be a nonblank string without surrounding whitespace")
    return value


def _date(value, label):
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        except ValueError:
            pass
    raise ValueError(f"{label} must be a valid YYYY-MM-DD date")


def _number(value, label, minimum=0):
    if type(value) in (int, float, Decimal):
        decimal = Decimal(str(value))
        if decimal.is_finite() and decimal >= minimum:
            approximate = float(decimal)
            if math.isfinite(approximate) and (approximate or not decimal):
                return Fraction(decimal)
    raise ValueError(f"{label} must be a finite JSON number >= {minimum} within output range")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def evaluate(data):
    """Validate a decoded input object and return JSON-ready scenario results."""
    _record(data, ("snapshot_date", "broker_securities_total", "cash_complete",
                   "net_asset_value", "lots", "events"), "input")
    snapshot = _date(data["snapshot_date"], "snapshot_date")
    securities = _number(data["broker_securities_total"], "broker_securities_total")
    cash_complete = data["cash_complete"]
    if type(cash_complete) is not bool:
        raise ValueError("cash_complete must be a boolean")
    nav = data["net_asset_value"]
    if nav is not None:
        if not cash_complete:
            raise ValueError("net_asset_value must be null when cash coverage is incomplete")
        nav = _number(nav, "net_asset_value")
        if nav < securities:
            raise ValueError("net_asset_value cannot be below broker_securities_total")

    lots = {}
    for raw_lot in _array(data["lots"], "lots"):
        lot = _record(raw_lot, ("lot_id", "symbol", "market_value"), "lot", ("kind",))
        lot_id = _identifier(lot["lot_id"], "lot_id")
        if lot_id in lots:
            raise ValueError(f"duplicate lot_id: {lot_id}")
        if lot.get("kind", "spot") != "spot":
            raise ValueError("lots must be long-only spot securities")
        symbol = lot["symbol"]
        if symbol is not None:
            _identifier(symbol, "lot symbol")
        lots[lot_id] = (symbol, _number(lot["market_value"], "market_value"))

    lot_total = sum(value for _, value in lots.values())
    discrepancy = securities - lot_total
    if discrepancy < -Fraction(1, 100):
        raise ValueError("lot market values exceed broker_securities_total by more than RMB 0.01")
    if not securities and lot_total:
        raise ValueError("positive lot values require a positive broker_securities_total")

    results = []
    dates = set()
    for raw_event in _array(data["events"], "events"):
        event = _record(raw_event, ("date", "returns"), "event")
        day = _date(event["date"], "event date")
        if day > snapshot:
            raise ValueError("snapshot_date cannot precede an event date")
        if day in dates:
            raise ValueError(f"duplicate event date: {day}")
        dates.add(day)
        if not isinstance(event["returns"], dict):
            raise ValueError("event returns must be an object")
        returns = {}
        for symbol, mark in event["returns"].items():
            _identifier(symbol, "return symbol")
            if mark is not None:
                returns[symbol] = _number(mark, f"return for {symbol}", minimum=-1)
        results.append(_evaluate_event(day, lots, returns, securities, discrepancy,
                                       nav if cash_complete else None))

    return {
        "snapshot_date": snapshot.isoformat(),
        "broker_securities_total": float(securities),
        "lot_securities_total": float(lot_total),
        "reconciliation_discrepancy": float(discrepancy),
        "cash_complete": cash_complete,
        "net_asset_value": None if nav is None else float(nav),
        "fx_shock": 0,
        "cash_shock": 0,
        "events": results,
    }


def _evaluate_event(day, lots, returns, securities, discrepancy, nav):
    covered = 0
    uncovered = max(discrepancy, 0)
    pnl = 0
    contributions = []
    for lot_id, (symbol, value) in lots.items():
        mark = returns.get(symbol)
        contribution = None
        if mark is None:
            uncovered += value
        else:
            covered += value
            contribution = value * mark
            pnl += contribution
        contributions.append({
            "lot_id": lot_id,
            "symbol": symbol,
            "market_value": float(value),
            "mark_status": "absent" if mark is None else "good",
            "scenario_return": None if mark is None else float(mark),
            "contribution_rmb": None if contribution is None else float(contribution),
        })

    return {
        "date": day.isoformat(),
        "contributions": contributions,
        "covered_market_value": float(covered),
        "uncovered_market_value": float(uncovered),
        "securities_coverage_pct": float(100 * covered / securities) if securities else None,
        "covered_pnl_rmb": float(pnl),
        "covered_pnl_pct_of_securities": float(100 * pnl / securities) if securities else None,
        "whole_portfolio_return": float(pnl / nav) if nav and not discrepancy and not uncovered else None,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input", help="JSON file containing current lots and dated scenarios")
    args = parser.parse_args(argv)
    try:
        with open(args.input, encoding="utf-8") as source:
            data = json.load(source, parse_float=Decimal, parse_constant=Decimal,
                             object_pairs_hook=_unique_object)
        output = json.dumps(evaluate(data), indent=2, allow_nan=False)
    except (OSError, ValueError, OverflowError, DecimalException) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(output)


if __name__ == "__main__":
    main()
