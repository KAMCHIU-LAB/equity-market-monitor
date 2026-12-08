"""沪深累计财报和港股最新财务指标，使用当前 Python 的隔离子进程访问 AKShare。"""

import json
import math
import os
import re
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from industry_benchmarks import compare_to_benchmark, get_sector_benchmark


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _rounded(value, places=1):
    value = _number(value)
    return round(value, places) if value is not None else None


def _empty(reason):
    return {
        "company_name": "", "sector": "N/A", "industry": "N/A", "market_cap": None,
        "valuation": dict.fromkeys(("PE", "ForwardPE", "PEG", "PS", "PB", "EV_EBITDA")),
        "growth": dict.fromkeys(("RevenueGrowth_YoY", "EarningsGrowth_YoY", "EarningsGrowth_QoQ")),
        "profitability": dict.fromkeys(("GrossMargin", "OperatingMargin", "NetMargin", "ROE", "FCF", "Revenue")),
        "analyst": dict.fromkeys(("Recommendation", "AnalystCount", "TargetMean", "Upside")),
        "signals": [{"name": f"🔧 基本面不可用: {reason}", "type": "neutral", "weight": 0}],
    }


def _period_date(label, today):
    text = str(label)
    if re.fullmatch(r"[0-9]{8}", text):
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        day = date.fromisoformat(text)
    except ValueError:
        return None
    if 1 < day.year and day <= today and (day.month, day.day) in ((3, 31), (6, 30), (9, 30), (12, 31)):
        return day
    return None


def _reported_periods(rows, today):
    """Keep exact calendar periods. A contradictory duplicate metric becomes unavailable."""
    periods = {}
    for row in rows:
        metric = row.get("指标")
        if not isinstance(metric, str):
            continue
        for label, value in row.items():
            day = _period_date(label, today)
            if day is None:
                continue
            fields = periods.setdefault(day, {})
            number = _number(value)
            if number is not None:
                fields.setdefault(metric, set()).add(number)
    return {day: {name: next(iter(values)) for name, values in fields.items() if len(values) == 1}
            for day, fields in periods.items()}


def _ttm(periods, end, metric):
    current = periods[end].get(metric)
    if current is None or end.month == 12:
        return current
    annual = periods.get(date(end.year - 1, 12, 31), {}).get(metric)
    prior = periods.get(end.replace(year=end.year - 1), {}).get(metric)
    if annual is not None and prior is not None:
        return _number(annual + current - prior)
    return None


def _growth(current, previous):
    if current is None or previous is None or previous <= 0:
        return None
    return _rounded((current - previous) / previous * 100)


def _cn_data(symbol, payload, today):
    info = payload.get("info", {})
    periods = _reported_periods(payload.get("rows", []), today)
    result = _empty("缺少可核实的季度财报")
    result.update(company_name=info.get("股票简称") or symbol, market_cap=_number(info.get("总市值")),
                  sector=info.get("行业") or "N/A", industry=info.get("行业") or "N/A",
                  report_notes=payload.get("notes", []))
    if not periods:
        return result
    end = max(periods)
    current = periods[end]
    previous = periods.get(end.replace(year=end.year - 1), {})
    revenue = _ttm(periods, end, "营业总收入")
    profit = _ttm(periods, end, "归母净利润")
    deducted = _ttm(periods, end, "扣非净利润")
    result.update(report_period=end.isoformat(), growth_basis="fiscal_ytd_vs_prior_year_ytd",
                  ttm={"revenue": revenue, "parent_net_profit": profit, "deducted_net_profit": deducted})
    cap, price, book = result["market_cap"], _number(info.get("最新")), current.get("每股净资产")
    if cap is not None and cap > 0:
        if profit is not None and profit != 0:
            result["valuation"]["PE"] = _rounded(cap / profit)
        if revenue is not None and revenue > 0:
            result["valuation"]["PS"] = _rounded(cap / revenue)
    if price is not None and price > 0 and book is not None and book != 0:
        result["valuation"]["PB"] = _rounded(price / book, 2)
    for metric, field in (("营业总收入", "RevenueGrowth_YoY"), ("归母净利润", "EarningsGrowth_YoY")):
        result["growth"][field] = _growth(current.get(metric), previous.get(metric))
    if revenue is not None:
        result["profitability"]["Revenue"] = f"¥{revenue:,.0f}"
    # Use average attributable equity for TTM ROE; consolidated equity includes non-controlling interests.
    equity_key = "归属于母公司股东权益合计"
    opening, closing = previous.get(equity_key), current.get(equity_key)
    annual_roe = current.get("净资产收益率(ROE)") if end.month == 12 else None
    if annual_roe is not None:
        result["profitability"]["ROE"] = _rounded(annual_roe)
        result["roe_basis"] = "reported_full_year_pct"
    elif profit is not None and all(v is not None and v > 0 for v in (opening, closing)):
        result["profitability"]["ROE"] = _rounded(profit / ((opening + closing) / 2) * 100)
        result["roe_basis"] = "ttm_profit_over_average_parent_equity"
    quality = deducted / profit if deducted is not None and profit is not None and profit > 0 else None
    if any(v is not None for group in ("valuation", "growth", "profitability") for v in result[group].values()):
        result["signals"] = _evaluate_cn(result, quality)
    return result


def _hk_data(symbol, rows):
    if len(rows) != 1:
        return _empty("港股最新指标未返回唯一记录")
    row = rows[0]
    result = _empty("港股缺少可核实字段")
    result.update(company_name=symbol, sector="港股", industry="港股", market_cap=_number(row.get("总市值(港元)")),
                  report_notes=["最新指标接口未提供报告日和收入币种；滚动环比与同比口径不同。"])
    result["valuation"].update(PE=_rounded(row.get("市盈率")), PB=_rounded(row.get("市净率"), 2))
    result["profitability"].update(ROE=_rounded(row.get("股东权益回报率(%)")),
                                   NetMargin=_rounded(row.get("销售净利率(%)")))
    if any(v is not None for group in ("valuation", "profitability") for v in result[group].values()):
        result["signals"] = _evaluate_cn(result, market="hk")
    return result


def _records(frame):
    # pandas serializes missing and non-finite values as JSON null.
    return json.loads(frame.to_json(orient="records", force_ascii=False, double_precision=15))


def _provider_payload(ak, market, code):
    if market == "hk":
        return {"rows": _records(ak.stock_hk_financial_indicator_em(symbol=code))}
    payload = {"info": {}, "rows": [], "notes": []}
    try:
        frame = ak.stock_individual_info_em(symbol=code, timeout=12)
        payload["info"] = {row["item"]: row["value"] for row in _records(frame)}
    except Exception as exc:
        payload["notes"].append(f"个股信息获取失败: {exc}")
    try:
        payload["rows"] = _records(ak.stock_financial_abstract(symbol=code))
    except Exception as exc:
        payload["notes"].append(f"季度财报获取失败: {exc}")
    return payload


def get_fundamental_data_cn(symbol: str, market: str) -> dict:
    pattern = {"cn": r"([0-9]{6})(?:[.](?:SS|SZ))?", "hk": r"([0-9]{1,5})(?:[.]HK)?"}.get(market)
    if not pattern:
        return _empty(f"不支持的市场: {market}")
    match = re.fullmatch(pattern, symbol.upper().strip())
    if not match:
        return _empty(f"无效股票代码: {symbol}")
    code = match[1].zfill(5) if market == "hk" else match[1]
    timeout = 30 if market == "hk" else 60
    env = {key: value for key, value in os.environ.items() if "proxy" not in key.lower()}
    env.update(NO_PROXY="*", no_proxy="*")
    try:
        child = subprocess.run([sys.executable, str(Path(__file__).resolve()), market, code],
                               capture_output=True, text=True, timeout=timeout, env=env)
        if child.returncode:
            return _empty(f"子进程失败: {child.stderr.strip()[-240:]}")
        payload = json.loads(child.stdout)
        if market == "hk":
            return _hk_data(symbol, payload["rows"])
        return _cn_data(symbol, payload, datetime.now(ZoneInfo("Asia/Shanghai")).date())
    except subprocess.TimeoutExpired:
        return _empty(f"基本面获取超时({timeout}s)")
    except (TypeError, ValueError, OSError, KeyError, AttributeError) as exc:
        return _empty(f"基本面获取失败: {exc}")


def _evaluate_cn(data: dict, quality_ratio: float = None, market: str = "cn") -> list[dict]:
    """从 CN/HK 数据生成信号（基于行业基准的相对比较）"""
    signals = []
    val = data["valuation"]
    growth = data["growth"]
    prof = data["profitability"]
    sector = data.get("sector", data.get("industry", ""))

    # 获取行业基准
    benchmark = get_sector_benchmark(sector, market=market)
    benchmark_desc = benchmark["description"] if benchmark else "无行业基准"

    # PE 相对行业基准
    pe = val.get("PE")
    if pe is not None and pe != 0:
        if pe < 0:
            signals.append({"name": "PE为负（亏损）", "type": "bearish", "weight": 2})
        elif benchmark and benchmark.get("PE"):
            pe_bench = benchmark["PE"]
            comp = compare_to_benchmark(pe, pe_bench, "PE")
            signals.append({
                "name": f"PE={pe:.0f} vs 行业均值{pe_bench}（{benchmark_desc}）: {comp['assessment']}",
                "type": comp["signal_type"],
                "weight": 2 if abs(comp["ratio"] - 1) > 0.3 else 1,
            })
        else:
            # 无行业基准时用绝对值
            if pe < 15: signals.append({"name": f"PE={pe:.0f}（低估）", "type": "bullish", "weight": 2})
            elif pe < 25: signals.append({"name": f"PE={pe:.0f}（合理）", "type": "bullish", "weight": 1})
            elif pe > 50: signals.append({"name": f"PE={pe:.0f}（高估）", "type": "bearish", "weight": 2})

    # PB 相对行业基准
    pb = val.get("PB")
    if pb is not None and pb > 0:
        if pb < 1:
            signals.append({"name": f"PB={pb:.2f}（破净）", "type": "bullish", "weight": 2})
        elif benchmark and benchmark.get("PB"):
            pb_bench = benchmark["PB"]
            comp = compare_to_benchmark(pb, pb_bench, "PB")
            signals.append({
                "name": f"PB={pb:.1f} vs 行业均值{pb_bench}: {comp['assessment']}",
                "type": comp["signal_type"],
                "weight": 1,
            })

    # 营收增速相对行业基准
    rg = growth.get("RevenueGrowth_YoY")
    if rg is not None:
        if benchmark and benchmark.get("revenue_growth"):
            rg_bench = benchmark["revenue_growth"]
            comp = compare_to_benchmark(rg, rg_bench, "revenue_growth")
            signals.append({
                "name": f"营收YoY {rg:+g}% vs 行业均值+{rg_bench}%: {comp['assessment']}",
                "type": comp["signal_type"],
                "weight": 2 if abs(comp["ratio"] - 1) > 0.3 else 1,
            })
        else:
            # 无行业基准时用绝对值
            if rg > 30: signals.append({"name": f"营收YoY {rg:+g}%（高增长）", "type": "bullish", "weight": 3})
            elif rg > 15: signals.append({"name": f"营收YoY {rg:+g}%（稳健）", "type": "bullish", "weight": 2})
            elif rg < 0: signals.append({"name": f"营收YoY {rg}%（萎缩）", "type": "bearish", "weight": 3})

    # 盈利增速
    eg = growth.get("EarningsGrowth_YoY")
    if eg is not None:
        if eg > 50: signals.append({"name": f"盈利YoY +{eg}%（爆发）", "type": "bullish", "weight": 3})
        elif eg > 20: signals.append({"name": f"盈利YoY +{eg}%（强劲）", "type": "bullish", "weight": 2})
        elif eg < 0: signals.append({"name": f"盈利YoY {eg}%（下滑）", "type": "bearish", "weight": 3})

    # ROE 相对行业基准
    roe = prof.get("ROE")
    if roe is not None:
        if benchmark and benchmark.get("ROE"):
            roe_bench = benchmark["ROE"]
            comp = compare_to_benchmark(roe, roe_bench, "ROE")
            signals.append({
                "name": f"ROE={roe:.1f}% vs 行业均值{roe_bench}%: {comp['assessment']}",
                "type": comp["signal_type"],
                "weight": 1,
            })
        else:
            # 无行业基准时用绝对值
            if roe > 20: signals.append({"name": f"ROE={roe:.1f}%（优秀）", "type": "bullish", "weight": 2})
            elif roe < 5: signals.append({"name": f"ROE={roe:.1f}%（偏低）", "type": "bearish", "weight": 1})

    # 利润质量（扣非/归母）
    if quality_ratio is not None:
        if quality_ratio > 0.9: signals.append({"name": "扣非/归母>90%（利润质量高）", "type": "bullish", "weight": 1})
        elif quality_ratio < 0.5: signals.append({"name": f"扣非/归母={quality_ratio:.0%}（⚠️大量非经常性损益）", "type": "bearish", "weight": 2})

    if not signals:
        signals.append({"name": "已取字段未形成方向信号", "type": "neutral", "weight": 0})
    return signals


if __name__ == "__main__":
    import akshare as ak

    print(json.dumps(_provider_payload(ak, sys.argv[1], sys.argv[2]), ensure_ascii=False, allow_nan=False))
