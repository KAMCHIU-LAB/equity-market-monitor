"""
多维综合分析模块
=================
汇总各维度的规则方向、冲突及指标快照。
"""

import pandas as pd
from config import THRESHOLDS
from indicators import compare_indicator

_TREND_CAP_DIRECTION = "强势下跌"
_TREND_CAP_SCORE = 45


def calculate_composite_score(all_signals: list[dict]) -> dict:
    """
    根据所有信号计算综合评分（0-100）。

    评分逻辑：
    - 基础分 50
    - 看涨信号加分，看跌信号减分
    - weight 0-4，每点 weight 贡献 3 分
    """
    bullish = [s for s in all_signals if s["type"] == "bullish"]
    bearish = [s for s in all_signals if s["type"] == "bearish"]
    neutral = [s for s in all_signals if s["type"] == "neutral"]

    total_bull = sum(s["weight"] for s in bullish)
    total_bear = sum(s["weight"] for s in bearish)

    return {
        "score": _raw_direction_score(total_bull - total_bear),
        "bullish_signals": bullish,
        "bearish_signals": bearish,
        "neutral_signals": neutral,
        "total_bullish_weight": total_bull,
        "total_bearish_weight": total_bear,
    }


def _raw_direction_score(net_weight):
    return max(0, min(100, int(50 + net_weight * 3)))


def _apply_trend_cap(raw_score, direction):
    return min(raw_score, _TREND_CAP_SCORE) if direction == _TREND_CAP_DIRECTION else raw_score


def directional_votes(all_signals):
    """Return actual votes in the order referenced by the 1-based sensitivity indices."""
    fields = ("dimension", "name", "type", "weight", "source_group")
    return [{key: signal[key] for key in fields if key in signal}
            for signal in all_signals if signal["type"] in ("bullish", "bearish") and signal["weight"] > 0]


def _protocol_20d_band(score):
    # Frozen thresholds in evaluation/forward_review_protocol.md.
    return "up" if score >= 60 else "down" if score < 40 else "neutral"


def _score_sensitivity(all_signals, net_weight, score, direction, display_band):
    votes = directional_votes(all_signals)
    protocol_band = _protocol_20d_band(score)
    changes = []
    scores = [score]
    for vote_index, vote in enumerate(votes, start=1):
        signed_weight = vote["weight"] if vote["type"] == "bullish" else -vote["weight"]
        raw_without_vote = _raw_direction_score(net_weight - signed_weight)
        score_without_vote = _apply_trend_cap(raw_without_vote, direction)
        scores.append(score_without_vote)
        new_display_band = get_recommendation(score_without_vote)[0]
        new_protocol_band = _protocol_20d_band(score_without_vote)
        if (new_display_band, new_protocol_band) == (display_band, protocol_band):
            continue
        changes.append({
            **vote,
            "vote_index": vote_index,
            "raw_score": raw_without_vote,
            "score": score_without_vote,
            "trend_capped": score_without_vote < raw_without_vote,
            "display_band": new_display_band,
            "protocol_20d_band": new_protocol_band,
        })
    return {
        "method": "leave_one_vote_out",
        "interpretation": "sensitivity_not_win_probability",
        "votes_tested": len(votes),
        "fixed_cap_score_range": [min(scores), max(scores)],
        "display_band": display_band,
        "protocol_20d_band": protocol_band,
        "changes": changes,
    }


def _evidence_robustness(all_signals, net_weight, raw_score, score, direction, strong_conflict, sensitivity):
    """Remove one group at a time and keep the original trend rule for every case."""
    votes = directional_votes(all_signals)
    by_dimension = {}
    by_source = {}
    unannotated = 0
    for index, vote in enumerate(votes, start=1):
        signed_weight = vote["weight"] if vote["type"] == "bullish" else -vote["weight"]
        by_dimension.setdefault(vote["dimension"], []).append((index, signed_weight))
        if vote.get("source_group"):
            by_source.setdefault(vote["source_group"], []).append((index, signed_weight))
        else:
            unannotated += 1

    band = _protocol_20d_band(score)
    scores = list(sensitivity["fixed_cap_score_range"])
    single_flips = [case["vote_index"] for case in sensitivity["changes"] if case["protocol_20d_band"] != band]
    tests = {}
    for axis, groups in (("source_groups", by_source), ("dimensions", by_dimension)):
        cases = []
        for name, members in groups.items():
            if axis == "source_groups" and len(members) < 2:
                continue
            remaining_weight = net_weight - sum(weight for _, weight in members)
            recomputed_raw = _raw_direction_score(remaining_weight)
            recomputed = _apply_trend_cap(recomputed_raw, direction)
            scores.append(recomputed)
            cases.append({
                "name": name,
                "vote_indices": [index for index, _ in members],
                "raw_score": recomputed_raw,
                "score": recomputed,
                "trend_capped": recomputed < recomputed_raw,
                "protocol_20d_band": _protocol_20d_band(recomputed),
            })
        max_shift = max((abs(case["score"] - score) for case in cases), default=0)
        tests[axis] = {
            "cases": cases,
            "dominant": [case["name"] for case in cases if max_shift and abs(case["score"] - score) == max_shift],
        }

    uncapped_band = _protocol_20d_band(raw_score)
    cap_changes_band = uncapped_band != band
    groups_change_band = any(case["protocol_20d_band"] != band
                             for axis in tests.values() for case in axis["cases"])
    if not votes:
        status = "no_votes"
    elif single_flips or groups_change_band or cap_changes_band:
        status = "band_sensitive"
    else:
        status = "unchanged_in_tested_cases"
    return {
        "status": status,
        "forecast_probability": None,
        "forecast_status": "unvalidated",
        "protocol_20d_band": band,
        "directional_votes": len(votes),
        "unannotated_votes": unannotated,
        "single_vote_band_changes": single_flips,
        "opposing_votes": len({vote["type"] for vote in votes}) > 1,
        "strong_conflict": strong_conflict,
        "fixed_cap_score_range": [min(scores), max(scores)],
        "trend_cap": {
            "condition": _TREND_CAP_DIRECTION,
            "limit": _TREND_CAP_SCORE,
            "applies": direction == _TREND_CAP_DIRECTION,
            "binding": score < raw_score,
            "uncapped_score": raw_score,
            "uncapped_protocol_20d_band": uncapped_band,
            "removal_changes_band": cap_changes_band,
        },
        **tests,
    }


def get_recommendation(score: int) -> tuple[str, str, str]:
    """描述性多空区间"""
    if score >= THRESHOLDS["strong_buy"]:
        return "STRONG_BULLISH", "🟢 强偏多", "green"
    elif score >= THRESHOLDS["buy"]:
        return "BULLISH", "🟢 偏多", "green"
    elif score >= THRESHOLDS["hold"]:
        return "NEUTRAL", "🟡 中性", "yellow"
    elif score >= THRESHOLDS["sell"]:
        return "BEARISH", "🔴 偏空", "red"
    else:
        return "STRONG_BEARISH", "🔴 强偏空", "red"


def detect_signal_conflicts(all_signals: list[dict]) -> list[dict]:
    """
    列出当前规则中同时出现的高权重看多与看空信号。
    """
    conflicts = []
    high_bull = [s for s in all_signals if s["type"] == "bullish" and s["weight"] >= 3]
    high_bear = [s for s in all_signals if s["type"] == "bearish" and s["weight"] >= 3]

    if high_bull and high_bear:
        conflicts.append({
            "severity": "high",
            "message": "⚠️ 多空信号严重冲突，多个高权重信号指向相反方向",
            "bull_signals": [s["name"] for s in high_bull],
            "bear_signals": [s["name"] for s in high_bear],
            "advice": "请核对相反信号的来源和时间。",
        })

    return conflicts


def analyze_trend(df: pd.DataFrame) -> dict:
    """
    技术面趋势判断（修复版）

    三重确认（不依赖短期均线排列，避免急涨急跌时失真）：
    1. 价格 vs MA50 — 中期多空分界
    2. MA50 斜率方向 — 中期趋势是否在朝正确方向移动
    3. MACD 零轴 — 动能方向
    辅助: BOLL 中轨位置
    """
    row = df.iloc[-1]
    ups = 0
    downs = 0
    details = []

    # 1. 价格 vs MA50（最重要）
    if pd.notna(row.get("MA50")):
        side = compare_indicator(row["close"], row["MA50"])
        if side > 0:
            ups += 2  # 权重加倍
            details.append("价格 > MA50 ✅")
        elif side < 0:
            downs += 2
            details.append("价格 < MA50 ⚠️")
        else:
            details.append("价格与 MA50 持平")

    # 2. MA50 斜率（MA50 近 10 天变化方向）
    if len(df) >= 30 and pd.notna(row.get("MA50")):
        ma50_now = row["MA50"]
        ma50_10d_ago = df["MA50"].iloc[-11] if len(df) > 11 and pd.notna(df["MA50"].iloc[-11]) else ma50_now
        ma50_slope = (ma50_now - float(ma50_10d_ago)) / float(ma50_10d_ago) * 100

        if ma50_slope > 0.5:
            ups += 1
            details.append(f"MA50 向上倾斜 +{ma50_slope:.1f}% ✅")
        elif ma50_slope < -0.5:
            downs += 1
            details.append(f"MA50 向下倾斜 {ma50_slope:.1f}% ⚠️")
        else:
            details.append(f"MA50 走平 {ma50_slope:+.1f}%")

    # 3. MACD 零轴位置
    if pd.notna(row.get("DIF")):
        side = compare_indicator(row["DIF"], 0.0)
        if side > 0:
            ups += 1
            details.append("MACD > 0（多头）✅")
        elif side < 0:
            downs += 1
            details.append("MACD < 0（空头）⚠️")
        else:
            details.append("MACD 位于零轴")

    # 辅助: BOLL 中轨
    if pd.notna(row.get("BOLL_MID")):
        side = compare_indicator(row["close"], row["BOLL_MID"])
        if side > 0:
            details.append("BOLL 中轨上方")
        elif side < 0:
            details.append("BOLL 中轨下方")
        else:
            details.append("价格与 BOLL 中轨持平")

    # 综合判断
    if ups >= 3:
        direction = "强势上涨"
        strength = "强"
    elif ups >= 2:
        direction = "震荡偏多"
        strength = "中"
    elif downs >= 3:
        direction = _TREND_CAP_DIRECTION
        strength = "强"
    elif downs >= 2:
        direction = "震荡偏空"
        strength = "中"
    else:
        direction = "横盘震荡"
        strength = "弱"

    return {
        "direction": direction,
        "strength": strength,
        "details": details,
    }


def full_analysis(
    symbol: str,
    df: pd.DataFrame,
    fundamental_data: dict = None,
    sentiment_data: dict = None,
    options_data: dict = None,
    context_data: dict = None,
    levels_data: dict = None,
    valuation_data: dict = None,
    technical_signals: list[dict] = None,
) -> dict:
    """汇总当次实际触发的信号，并记录规则分的组成。"""
    sources = [
        ("技术面", technical_signals or []),
        ("基本面", (fundamental_data or {}).get("signals") or []),
        ("新闻情绪", (sentiment_data or {}).get("signals") or []),
        ("期权资金", (options_data or {}).get("signals") or []),
        ("市场背景", (context_data or {}).get("signals") or []),
        ("关键价位", (levels_data or {}).get("signals") or []),
        ("历史估值", (valuation_data or {}).get("signals") or []),
    ]
    all_signals = [dict(item, dimension=dimension) for dimension, items in sources for item in items]
    conflicts = detect_signal_conflicts(all_signals)
    score_result = calculate_composite_score(all_signals)
    raw_score = score_result["score"]
    trend = analyze_trend(df)
    score = _apply_trend_cap(raw_score, trend["direction"])
    trend_capped = score < raw_score
    recommendation = get_recommendation(score)

    directional_dimensions = [
        dimension for dimension, items in sources
        if any(item["type"] in ("bullish", "bearish") and item["weight"] > 0 for item in items)
    ]
    evidence = {
        "version": "direction-v2",
        "interpretation": "descriptive",
        "forecast_status": "unvalidated",
        "strong_conflict": bool(conflicts),
        "directional_dimensions": directional_dimensions,
        "bullish_weight": score_result["total_bullish_weight"],
        "bearish_weight": score_result["total_bearish_weight"],
        "raw_score": raw_score,
        "trend_capped": trend_capped,
    }
    net_weight = evidence["bullish_weight"] - evidence["bearish_weight"]
    sensitivity = _score_sensitivity(all_signals, net_weight, score, trend["direction"], recommendation[0])
    robustness = _evidence_robustness(all_signals, net_weight, raw_score, score,
                                      trend["direction"], evidence["strong_conflict"], sensitivity)

    # === 关键指标快照 ===
    row = df.iloc[-1]
    snapshot = {
        "price": round(float(row["close"]), 2),
        "change_5d": _calc_change(df, 5),
        "change_20d": _calc_change(df, 20),
        "MA20": _safe(row, "MA20"),
        "MA50": _safe(row, "MA50"),
        "MA200": _safe(row, "MA200"),
        "RSI": _safe(row, "RSI", 1),
        "MACD_DIF": _safe(row, "DIF", 4),
        "MACD_DEA": _safe(row, "DEA", 4),
        "MACD_HIST": _safe(row, "MACD_HIST", 4),
        "KDJ_K": _safe(row, "K", 1),
        "KDJ_D": _safe(row, "D", 1),
        "KDJ_J": _safe(row, "J", 1),
        "BOLL_PCTB": _safe(row, "BOLL_PCTB", 2),
        "VOL_RATIO": _safe(row, "VOL_RATIO", 2),
        "pattern": row.get("pattern_name"),
    }

    # === 按维度分组 ===
    signals_by_dimension = {}
    for s in all_signals:
        dim = s.get("dimension", "其他")
        if dim not in signals_by_dimension:
            signals_by_dimension[dim] = {"bullish": [], "bearish": [], "neutral": []}
        signals_by_dimension[dim][s["type"]].append(s)

    return {
        "symbol": symbol,
        "score": score,
        "score_evidence": evidence,
        "score_sensitivity": sensitivity,
        "evidence_robustness": robustness,
        "raw_score": raw_score,
        "conflict_adjusted": False,
        "trend_capped": trend_capped,
        "trend_cap_reason": "强势下跌触发规则分上限 45" if trend_capped else "",
        "recommendation": recommendation,
        "trend": trend,
        "snapshot": snapshot,
        "conflicts": conflicts,
        "signals_by_dimension": signals_by_dimension,
        "all_signals": all_signals,
        "bullish_signals": score_result["bullish_signals"],
        "bearish_signals": score_result["bearish_signals"],
        "neutral_signals": score_result["neutral_signals"],
        # 附加数据（传给 report 展示）
        "fundamental_data": fundamental_data,
        "sentiment_data": sentiment_data,
        "options_data": options_data,
        "context_data": context_data,
        "levels_data": levels_data,
    }


def _safe(row, col: str, precision: int = 2):
    """安全取整数值"""
    val = row.get(col)
    if pd.notna(val):
        return round(float(val), precision)
    return None


def _calc_change(df, days: int) -> float | None:
    """计算 N 日涨跌幅"""
    if len(df) >= days + 1:
        return round(float((df["close"].iloc[-1] - df["close"].iloc[-(days+1)]) / df["close"].iloc[-(days+1)] * 100), 2)
    return None
