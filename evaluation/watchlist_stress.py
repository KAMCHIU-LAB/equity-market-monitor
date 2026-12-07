"""Review a watchlist on the same five historical SPY down days."""

import argparse
import csv
import io
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import covariance, variance

import requests

from evaluation.forward_observations import SYMBOL, latest_bar
from evaluation.refresh_forward import extract, fetch_chart, query_url
from index_market_sessions import EASTERN, session_hours
from watchlist_loader import load_watchlist


def trailing_sessions(now):
    day = latest_bar(now)
    days = []
    while len(days) < 121:
        if session_hours(day):
            days.append(day)
        day -= timedelta(days=1)
    return list(reversed(days))


def adjusted_closes(raw, symbol, days):
    # Reuse the forward collector's symbol, venue, currency, OHLCV and session checks.
    regular_csv, _ = extract(raw, symbol, days)
    traded = {row["date"] for row in csv.DictReader(io.StringIO(regular_csv.decode()))}
    series = json.loads(raw)["chart"]["result"][0]
    adjusted = series["indicators"]["adjclose"][0]["adjclose"]
    timestamps = series["timestamp"]
    if len(timestamps) != len(adjusted):
        raise ValueError("复权收盘价与交易日期数量不符")
    closes = {}
    for stamp, value in zip(timestamps, adjusted):
        day = datetime.fromtimestamp(stamp, timezone.utc).astimezone(EASTERN).date()
        if day.isoformat() in traded and type(value) in (float, int) and math.isfinite(value) and value > 0:
            closes[day] = value
    return closes


def paired_returns(closes, days):
    return {day: (closes[day] / closes[prev] - 1) * 100
            for prev, day in zip(days, days[1:]) if prev in closes and day in closes}


def analyze(symbols, now, *, fetch=fetch_chart, archive=None):
    days = trailing_sessions(now)

    def read(symbol):
        raw = fetch(query_url(symbol, days))
        if archive is not None:
            (archive / f"{symbol}.json").write_bytes(raw)
        return paired_returns(adjusted_closes(raw, symbol, days), days)

    benchmark = read("SPY")
    if len(benchmark) != len(days) - 1:
        raise ValueError(f"SPY 只有 {len(benchmark)}/120 个完整单日收益")
    events = sorted((day for day in benchmark if benchmark[day] < 0),
                    key=lambda day: (benchmark[day], day))[:5]
    if not events:
        raise ValueError("SPY 在所选窗口没有下跌交易日")
    events.sort()
    spy_window = [benchmark[day] for day in days[1:]]
    spy_variance = variance(spy_window)
    rows = {}
    for symbol in dict.fromkeys(symbols):
        if not SYMBOL.fullmatch(symbol):
            rows[symbol] = {"status": "unsupported", "reason": "当前比较仅覆盖可核验的美国上市美元证券"}
            continue
        # Everpure kept its NYSE listing and CUSIP when its ticker changed on 2026-04-17.
        # Apply this only to windows entirely after the effective date; never splice two series.
        quoted = "P" if symbol == "PSTG" and days[0] >= date(2026, 4, 17) else symbol
        try:
            returns = benchmark if quoted == "SPY" else read(quoted)
        except (requests.RequestException, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
            rows[symbol] = {"status": "unavailable", "price_symbol": quoted, "reason": str(exc)}
            continue
        moves = [returns.get(day) for day in events]
        if None in moves:
            rows[symbol] = {"status": "missing_prices", "price_symbol": quoted, "daily_pct": moves,
                            "reason": "复盘日或前一交易日缺少有效行情"}
            continue
        beta = None
        if len(returns) == len(benchmark) and spy_variance > 0:
            beta = covariance([returns[day] for day in days[1:]], spy_window) / spy_variance
        rows[symbol] = {"status": "ok", "price_symbol": quoted, "daily_pct": moves, "beta_120": beta,
                        "paired_return_count": len(returns), "down_days": sum(r < 0 for r in moves),
                        "worse_than_spy_days": sum(r < benchmark[d] for d, r in zip(events, moves)),
                        "mean_pct": sum(moves) / len(moves)}

    return {"retrieved_at": now.isoformat(), "start_session": days[1].isoformat(),
            "end_session": days[-1].isoformat(), "benchmark": "SPY", "benchmark_sessions": len(benchmark),
            "price_basis": "Yahoo Finance adjusted close, consecutive completed regular USD sessions",
            "events": [{"date": d.isoformat(), "spy_pct": benchmark[d]} for d in events], "symbols": rows}


def markdown(result):
    events, rows = result["events"], result["symbols"]
    valid = [r for r in rows.values() if r["status"] == "ok"]
    lines = ["# 自选股在美股大盘下跌日的表现", "",
             f"{result['start_session']} 至 {result['end_session']}，共 {result['benchmark_sessions']} 个完整交易日。"
             f"取 SPY 跌幅最大的 {len(events)} 个下跌日，按交易日排序。自选共 {len(rows)} 只，"
             f"其中 {len(valid)} 只有全部对照价格。", "",
             "| 交易日 | SPY 单日收益 | 自选中同跌 |", "| --- | ---: | ---: |"]
    for idx, event in enumerate(events):
        down = sum(r["daily_pct"][idx] < 0 for r in valid)
        breadth = f"{down}/{len(valid)}" if valid else "无可比标的"
        lines.append(f"| {event['date']} | {event['spy_pct']:+.2f}% | {breadth} |")
    lines.extend(["", "| 股票 | " + " | ".join(e["date"][5:] for e in events)
                  + " | 同跌天数 | 跌幅大于 SPY 的天数 | 120 日 β |", "| --- |" + " ---: |" * (len(events) + 3)])
    for symbol, row in rows.items():
        if row["status"] != "ok":
            continue
        values = " | ".join(f"{v:+.2f}%" for v in row["daily_pct"])
        label = symbol if row["price_symbol"] == symbol else f"{symbol} → {row['price_symbol']}"
        beta = "—" if row["beta_120"] is None else f"{row['beta_120']:.2f}"
        lines.append(f"| {label} | {values} | {row['down_days']}/{len(events)} | {row['worse_than_spy_days']}/{len(events)} | {beta} |")
    excluded = [(s, r["reason"]) for s, r in rows.items() if r["status"] != "ok"]
    if excluded:
        lines.extend(["", "未纳入同跌统计的标的", ""])
        lines.extend(f"- {s}　{reason}" for s, reason in excluded)
    if any(s != r.get("price_symbol", s) for s, r in rows.items()):
        lines.extend(["", "PSTG 已更名为 P，本次窗口完全位于换码之后。"
                      "[发行人换码公告](https://www.everpuredata.com/company/newsroom/press-releases/everpure-to-change-ticker-symbol.html)"])
    lines.extend(["", "股票和 SPY 均使用相邻交易日的复权收盘价。统计仅覆盖按 SPY 表现选出的历史日期。"
                  "同跌数量按标的计数，实际组合损益取决于各自的持仓权重。",
                  "", "β 使用全部 120 个交易日的股票与 SPY 同日收益计算，等于两者协方差除以 SPY 方差。"
                  "例如 β 为 1.5 代表这段历史中股票对大盘日涨跌的线性敏感度为 1.5。资料不齐时留空。"])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watchlist", help="已有自选股 JSON 或 TXT 文件")
    parser.add_argument("--archive", type=Path, help="在一个新目录中保留原始行情、结果和中文报告")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        symbols = load_watchlist(args.watchlist, verbose=False)
        if not symbols:
            raise ValueError("自选股列表为空")
        if args.archive is not None:
            args.archive.mkdir(parents=True, exist_ok=False)
        result = analyze(symbols, datetime.now(timezone.utc), archive=args.archive)
        payload = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        report = markdown(result)
        if args.archive is not None:
            (args.archive / "result.json").write_text(payload, encoding="utf-8")
            (args.archive / "自选股共同下跌复盘.md").write_text(report, encoding="utf-8")
        sys.stdout.write(payload if args.json else report)
    except (OSError, requests.RequestException, ValueError, KeyError, IndexError, TypeError, OverflowError) as exc:
        parser.exit(1, f"无法完成自选股复盘：{exc}\n")


if __name__ == "__main__":
    main()
