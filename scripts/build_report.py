#!/usr/bin/env python3
"""
Build a Markdown fund signal report from normalized JSON input.

If --output is omitted, the report is written to:
<skill-dir>/reports/<report-date>/<fund-code>-<report-date>.md

支持两种 JSON 格式：
  1. normalize.py 输出（扁平结构）：fund_type / fund_code / fund_name / ...
  2. 旧格式（嵌套结构）：fund.type / fund.code / fund.name / ...

输入 JSON 可选字段：
  cost_basis        float  用户持仓成本（净值或价格）
  position_weight   float  此基金在组合中的权重，范围 0~1
  portfolio_total   float  组合总资产（元）
  stop_loss_pct     float  亏损触发止损的比例，默认 0.05（即5%）
  take_profit_pct   float  盈利触发止盈的比例，默认 0.20（即20%）

组合仓位规则：
  - position_weight <= 0.2：正常操作，无约束
  - 0.2 < position_weight <= 0.4：加仓建议自动降级为持仓（防止集中度风险）
  - position_weight > 0.4：触发高集中度警告，仅允许减仓/止损

示例：
  { "cost_basis": 1.45, "position_weight": 0.35, "stop_loss_pct": 0.08, ... }
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path


# ---------------------------------------------------------------------------
# 格式化工具
# ---------------------------------------------------------------------------

def pct(value: float | int | None) -> str:
    if value is None:
        return "无"
    return f"{value:.2f}%"


def number_text(value: float | int | None) -> str:
    if value is None:
        return "无"
    if isinstance(value, int):
        return str(value)
    return f"{value:.4f}".rstrip("0").rstrip(".")


def money(value: float | int | None) -> str:
    if value is None:
        return "无"
    abs_value = abs(value)
    sign = "-" if value < 0 else ""
    if abs_value >= 100_000_000:
        return f"{sign}{abs_value / 100_000_000:.2f}亿元"
    if abs_value >= 10_000:
        return f"{sign}{abs_value / 10_000:.2f}万元"
    return f"{value:.2f}元"


def looks_garbled(value: str | None) -> bool:
    if not value:
        return True
    text = value.strip()
    if not text:
        return True
    question_count = text.count("?")
    return question_count >= max(3, len(text) // 3)


def safe_text(value: str | None, fallback: str = "待补充") -> str:
    if value is None:
        return fallback
    text = str(value).strip()
    if not text:
        return fallback
    if looks_garbled(text):
        return fallback
    return text


# ---------------------------------------------------------------------------
# 载荷兼容层（兼容 normalize.py 扁平格式和旧版嵌套格式）
# ---------------------------------------------------------------------------

def _get(path: str, payload: dict, default=None):
    """从 payload 中取嵌套或扁平字段。

    先尝试扁平路径（如 'fund_type'），再尝试嵌套路径（如 'fund.type'）。
    """
    # 扁平路径
    flat_key = path.replace(".", "_")
    if flat_key in payload:
        return payload[flat_key]
    # 嵌套路径
    parts = path.split(".")
    node = payload
    for p in parts:
        if isinstance(node, dict) and p in node:
            node = node[p]
        else:
            return default
    return node


def _normalize_payload(payload: dict) -> dict:
    """将各种输入格式统一为内部分析用的扁平结构。"""
    # 基本标识
    fund_type = _get("fund_type", payload) or _get("fund.type", payload, "unknown")
    fund_code = _get("fund_code", payload) or _get("fund.code", payload, "unknown")
    fund_name = _get("fund_name", payload) or _get("fund.name", payload, "基金名称待补充")
    manager = _get("manager", payload) or _get("fund.manager", payload, "待补充")
    benchmark = _get("benchmark", payload, "")
    report_date = _get("report_date", payload, "待补充")

    # 数据段
    trend = _get("trend_30d", payload, {})
    comparison = _get("comparison", payload, {})
    kline = _get("kline_5d", payload, {})
    vwap = _get("vwap_20d", payload, {})
    flow = _get("money_flow", payload, {})
    events = _get("events", payload) or []


    # 比较对象字段名（label → label / name）
    if comparison and "name" in comparison and "label" not in comparison:
        comparison["label"] = comparison["name"]

    # 持仓参数
    cost_basis = _get("cost_basis", payload)
    position_weight = _get("position_weight", payload)
    portfolio_total = _get("portfolio_total", payload)
    stop_loss_pct = _get("stop_loss_pct", payload, 0.05)

    # risk 兼容
    risk = _get("risk", payload, {})
    risk_flags = _get("risk_flags", payload) or []

    return {
        "fund": {"type": fund_type, "code": fund_code, "name": fund_name, "manager": manager},
        "benchmark": benchmark,
        "report_date": report_date,
        "trend_30d": trend,
        "comparison": comparison,
        "kline_5d": kline,
        "vwap_20d": vwap,
        "money_flow": flow,
        "events": events,
        "cost_basis": cost_basis,
        "position_weight": position_weight,
        "portfolio_total": portfolio_total,
        "stop_loss_pct": stop_loss_pct,
        "risk": risk,
        "risk_flags": risk_flags,
    }


# ---------------------------------------------------------------------------
# 组合仓位评估
# ---------------------------------------------------------------------------

@dataclass
class PortfolioAssessment:
    weight: float | None = None
    concentration_level: str = "normal"  # normal / elevated / high
    note: str = ""


def assess_portfolio(payload: dict) -> PortfolioAssessment:
    """根据持仓权重评估组合集中度风险。"""
    weight = _get("position_weight", payload)
    if weight is None:
        return PortfolioAssessment(weight=None, concentration_level="unknown",
                                   note="未提供持仓权重，无法评估组合集中度。")
    if weight <= 0.2:
        return PortfolioAssessment(weight=weight, concentration_level="normal",
                                   note="仓位占比合理，无集中度风险约束。")
    if weight <= 0.4:
        return PortfolioAssessment(weight=weight, concentration_level="elevated",
                                   note=f"仓位占比 {weight*100:.0f}%，偏高，加仓建议将自动降级为持仓。")
    return PortfolioAssessment(weight=weight, concentration_level="high",
                               note=f"仓位占比 {weight*100:.0f}%，触发高集中度警告，仅允许减仓/止损操作。")


def adjust_action_for_portfolio(action: str, assessment: PortfolioAssessment) -> tuple[str, str]:
    """根据组合评估调整操作建议。"""
    if assessment.concentration_level == "high":
        if action == "加仓":
            return "持仓", f"仓位占比 {assessment.weight*100:.0f}%，触发高集中度限制，加仓降级为持仓。"
        if action == "持仓":
            return "减仓", f"仓位占比 {assessment.weight*100:.0f}%，建议适度减仓以降低集中度风险。"
    if assessment.concentration_level == "elevated":
        if action == "加仓":
            return "持仓", f"仓位占比 {assessment.weight*100:.0f}%，偏高，加仓降级为持仓以防止过度集中。"
    return action, ""


# ---------------------------------------------------------------------------
# 事件工具
# ---------------------------------------------------------------------------

def neutral_no_news_event(event: dict) -> bool:
    title = str(event.get("title", "")).lower()
    source = str(event.get("source", "")).lower()
    return "no material" in title or "public web search" in source


def event_score(events: list[dict]) -> int:
    """
    汇总所有事件方向，映射为 -2 / -1 / 0 / +1。
    多个正面事件叠加最高 +1；多个负面事件叠加最低 -2。
    """
    score = 0
    for event in events:
        if neutral_no_news_event(event):
            continue
        bias = event.get("bias")
        if bias == "positive":
            score += 1
        elif bias == "negative":
            score -= 1
    if score >= 2:
        return 1
    if score <= -2:
        return -2
    if score < 0:
        return -1
    return 0


# ---------------------------------------------------------------------------
# 止损检查
# ---------------------------------------------------------------------------

def check_stop_loss(payload: dict) -> tuple[bool, str]:
    """
    返回 (triggered: bool, reason: str)。

    优先级：
    1. 输入 JSON 显式设置 risk.stop_loss_triggered = true
    2. 用户提供持仓成本（cost_basis），按 stop_loss_pct 判断
    3. 系统默认止损条件（无成本基础时）：
       - 近30天跑输比较对象 ≥ 3pct
       - 场内：收盘价低于VWAP ≥ 2%；场外：近5日净值连续下跌 ≥ 4天
       - 事件面得分为负
    附加负面确认（至少一项）：VWAP偏离<0 / 资金流累计<0 / 事件面<0
    """
    risk = payload.get("risk", {})
    # 显式止损标记
    if risk.get("stop_loss_triggered"):
        return True, safe_text(risk.get("reason"), "已触发预设止损标记")

    fund_type = payload.get("fund", {}).get("type", "unknown")
    trend = payload.get("trend_30d", {})
    comparison = payload.get("comparison", {})
    vwap = payload.get("vwap_20d", {})
    flow = payload.get("money_flow", {})
    kline = payload.get("kline_5d", {})
    events = payload.get("events", [])

    # 用户持仓成本止损
    cost_basis = payload.get("cost_basis")
    if cost_basis is not None:
        stop_loss_pct = payload.get("stop_loss_pct", 0.05)
        stop_line = cost_basis * (1 - stop_loss_pct)
        # 取最新价格：场内用 vwap.last_close，场外用 kline 末尾净值
        last_price = vwap.get("last_close")
        if last_price is None:
            nav_series = kline.get("nav_series") or []
            if nav_series:
                last_price = nav_series[-1].get("nav")
        if last_price is not None and last_price < stop_line:
            loss_pct = (last_price - cost_basis) / cost_basis * 100
            # 附加负面确认
            has_negative = (
                (vwap.get("deviation_pct") or 0) < 0
                or (flow.get("cumulative_5d") or 0) < 0
                or event_score(events) < 0
            )
            if has_negative:
                return True, (
                    f"当前价格/净值 {number_text(last_price)} 低于持仓成本止损线 "
                    f"{number_text(stop_line)}（成本 {number_text(cost_basis)}，"
                    f"止损比例 {stop_loss_pct*100:.1f}%，当前亏损 {loss_pct:.2f}%），"
                    f"且有附加负面确认。"
                )

    # ---- 系统默认止损：三条件中至少满足两项（三选二 OR，避免 AND 过于保守）
    trend_return = trend.get("return_pct")
    comparison_return = comparison.get("return_pct")
    if None in (trend_return, comparison_return):
        return False, ""

    relative = trend_return - comparison_return
    trend_bad = relative <= -3
    ev_score = event_score(events)

    if fund_type == "otc-fund":
        nav_series = kline.get("nav_series") or []
        consecutive_down = 0
        for i in range(len(nav_series) - 1, -1, -1):
            entry = nav_series[i]
            change_pct_val = entry.get("change_pct")
            if change_pct_val is not None:
                is_down = change_pct_val < 0
            elif i > 0:
                prev = nav_series[i - 1].get("nav")
                curr = entry.get("nav")
                is_down = (prev is not None and curr is not None and prev != 0 and curr < prev)
            else:
                break
            if is_down:
                consecutive_down += 1
            else:
                break
        price_bad = consecutive_down >= 4
    else:
        price_bad = (vwap.get("deviation_pct") or 0) <= -2

    bad_count = sum([trend_bad, price_bad, ev_score < 0])
    if bad_count >= 2:
        return True, (
            f"系统默认止损条件触发（{bad_count}/3 项满足）："
            f"近30天跑输基准 {pct(relative)}，"
            f"价格/净值结构持续偏弱，且事件面偏负。"
        )

    return False, ""


# ---------------------------------------------------------------------------
# 止盈检查
# ---------------------------------------------------------------------------

def check_take_profit(payload: dict) -> tuple[bool, str]:
    """
    返回 (triggered: bool, reason: str)。

    优先级：
    1. 用户提供持仓成本（cost_basis），按 take_profit_pct 判断
    2. 系统默认止盈条件（无成本基础时）：
       - 近30天跑赢比较对象 ≥ 5pct（显著领先）
       - 近5日结构开始转弱（场内：至少2阴；场外：连续2日净值下跌）
       - 触发"分批止盈"而非"全部清仓"
    3. 仅当盈利幅度 ≥ 阈值且技术面初显疲态时才触发
    """
    fund_type = payload.get("fund", {}).get("type", "unknown")
    trend = payload.get("trend_30d", {})
    comparison = payload.get("comparison", {})
    kline = payload.get("kline_5d", {})
    vwap = payload.get("vwap_20d", {})

    cost_basis = payload.get("cost_basis")
    take_profit_pct = payload.get("take_profit_pct", 0.20)

    # 取最新价格
    last_price = vwap.get("last_close")
    if last_price is None:
        nav_series = kline.get("nav_series") or []
        if nav_series:
            last_price = nav_series[-1].get("nav")

    # ---- 用户持仓成本止盈 ----
    if cost_basis is not None and last_price is not None:
        profit_pct = (last_price - cost_basis) / cost_basis if cost_basis != 0 else 0

        if profit_pct >= take_profit_pct:
            # 检查技术面是否初显疲态
            tech_weakening = False

            if fund_type == "otc-fund":
                # 场外：末尾至少连续 2 日净值下跌
                nav_series = kline.get("nav_series") or []
                consecutive_down = 0
                for i in range(len(nav_series) - 1, 0, -1):
                    curr = nav_series[i].get("nav")
                    prev = nav_series[i - 1].get("nav")
                    if curr is not None and prev is not None and prev != 0 and curr < prev:
                        consecutive_down += 1
                    else:
                        break
                tech_weakening = consecutive_down >= 2
            else:
                # 场内：末尾至少 2 阴
                kline_series = kline.get("kline_series") or []
                yin_count = 0
                for k in reversed(kline_series):
                    if k.get("close", 0) < k.get("open", 0):
                        yin_count += 1
                    else:
                        break
                tech_weakening = yin_count >= 2

            if tech_weakening:
                return True, (
                    f"持仓盈利 {profit_pct*100:.1f}%，已超过止盈阈值 {take_profit_pct*100:.1f}%，"
                    f"且技术面初显疲态（{'末尾连续下跌' if fund_type == 'otc-fund' else '末尾连续收阴'}），"
                    f"建议分批止盈落袋。"
                )

    # ---- 系统默认止盈（无成本基础时） ----
    trend_return = trend.get("return_pct")
    comparison_return = comparison.get("return_pct")
    relative = None
    if trend_return is not None and comparison_return is not None:
        relative = trend_return - comparison_return

    if relative is not None and relative >= 5:
        # 技术面疲态检查
        tech_weakening = False

        if fund_type == "otc-fund":
            nav_series = kline.get("nav_series") or []
            consecutive_down = 0
            for i in range(len(nav_series) - 1, 0, -1):
                curr = nav_series[i].get("nav")
                prev = nav_series[i - 1].get("nav")
                if curr is not None and prev is not None and prev != 0 and curr < prev:
                    consecutive_down += 1
                else:
                    break
            tech_weakening = consecutive_down >= 2
        else:
            kline_series = kline.get("kline_series") or []
            yin_count = 0
            for k in reversed(kline_series):
                if k.get("close", 0) < k.get("open", 0):
                    yin_count += 1
                else:
                    break
            tech_weakening = yin_count >= 2

        if tech_weakening:
            return True, (
                f"近30天跑赢比较对象 {pct(relative)}，显著领先，"
                f"但技术面初显疲态，建议考虑分批止盈。"
            )

    return False, ""


# ---------------------------------------------------------------------------
# 评分模型
# ---------------------------------------------------------------------------

@dataclass
class ScoreBreakdown:
    trend: int = 0
    structure: int = 0
    vwap: int = 0
    flow: int = 0
    events: int = 0
    valid_dimensions: int = field(default=0, repr=False)

    @property
    def total(self) -> int:
        return self.trend + self.structure + self.vwap + self.flow + self.events


def build_score(payload: dict) -> ScoreBreakdown:
    """
    按 decision-rules.md 的评分模型打分，同时统计有效维度数。

    有效维度规则：
    - 趋势：基金涨跌幅 AND 比较对象涨跌幅均可获取
    - 结构：阳线/阴线天数（场内）或净值正负天数（场外）可确认
    - VWAP：仅场内，且 deviation_pct 可获取
    - 资金流：仅场内，且 positive_days 或 cumulative_5d 可获取
    - 事件面：已完成检索（events 列表非 None，即使为空也算有效）
    """
    trend_data = payload.get("trend_30d", {})
    comparison = payload.get("comparison", {})
    kline = payload.get("kline_5d", {})
    vwap = payload.get("vwap_20d", {})
    flow = payload.get("money_flow", {})
    fund_type = payload.get("fund", {}).get("type", "unknown")

    trend_return = trend_data.get("return_pct")
    comparison_return = comparison.get("return_pct")
    relative = None
    if trend_return is not None and comparison_return is not None:
        relative = trend_return - comparison_return

    score = ScoreBreakdown()
    valid_dims = 0

    # ---- 趋势 ----
    if relative is not None:
        valid_dims += 1
        if relative >= 1:
            score.trend = 2
        elif relative > 0:
            score.trend = 1
        elif relative <= -1:
            score.trend = -2
        else:
            score.trend = -1 if (trend_return is not None and trend_return < 0) else 0
    elif trend_return is not None:
        # 有基金涨跌幅但无比较对象，降级处理，不计入有效维度
        score.trend = 1 if trend_return > 0 else -1

    # ---- 结构（5日） ----
    positive_days = kline.get("positive_days")
    negative_days = kline.get("negative_days")

    if fund_type == "otc-fund":
        # 场外基金：用净值正负天数判断，不依赖 latest_signal
        if positive_days is not None and negative_days is not None:
            valid_dims += 1
            nav_series = kline.get("nav_series") or []
            # 取最新一日方向：优先用 change_pct，若缺失则用末两日净值计算
            latest_up: bool | None = None
            if nav_series:
                last = nav_series[-1]
                change_pct_val = last.get("change_pct")
                if change_pct_val is not None:
                    latest_up = change_pct_val > 0
                elif len(nav_series) >= 2:
                    prev_nav = nav_series[-2].get("nav")
                    curr_nav = last.get("nav")
                    if prev_nav is not None and curr_nav is not None and prev_nav != 0:
                        latest_up = curr_nav > prev_nav
            # 只有方向可以确认时才给结构分
            if latest_up is not None:
                if positive_days >= 3 and latest_up:
                    score.structure = 1
                elif negative_days >= 3 and not latest_up:
                    score.structure = -1
    else:
        # 场内基金：用 K 线阳/阴天数 + latest_signal 确认
        latest_signal = (kline.get("latest_signal") or "").strip()
        if positive_days is not None and negative_days is not None:
            valid_dims += 1
            if positive_days >= 3 and latest_signal:
                score.structure = 1
            elif negative_days >= 3 and latest_signal:
                score.structure = -1

    # ---- VWAP（仅场内）----
    if fund_type != "otc-fund":
        deviation = vwap.get("deviation_pct")
        if deviation is not None:
            valid_dims += 1
            if deviation >= 1:
                score.vwap = 2
            elif deviation > 0:
                score.vwap = 1
            elif deviation <= -1:
                score.vwap = -2
            elif deviation < 0:
                score.vwap = -1
            else:
                score.vwap = 0   # deviation == 0：持平 = 中性，不惩罚

        # ---- 资金流（仅场内）----
        positive_flow_days = flow.get("positive_days")
        negative_flow_days = flow.get("negative_days")
        cumulative_flow = flow.get("cumulative_5d")
        has_flow_data = positive_flow_days is not None or cumulative_flow is not None
        if has_flow_data:
            valid_dims += 1
            if positive_flow_days is not None and positive_flow_days >= 3:
                score.flow += 1
            if negative_flow_days is not None and negative_flow_days >= 3:
                score.flow -= 1
            # 额外 ±1：累计净流入方向需与 VWAP 偏离方向一致（价格同向对齐）
            vwap_deviation = vwap.get("deviation_pct")
            if cumulative_flow is not None and vwap_deviation is not None:
                if cumulative_flow > 0 and vwap_deviation > 0:
                    score.flow += 1
                elif cumulative_flow < 0 and vwap_deviation < 0:
                    score.flow -= 1

    # ---- 事件面（始终计入有效维度，即使结果为空）----
    if payload.get("events") is not None:
        valid_dims += 1
    score.events = event_score(payload.get("events") or [])

    score.valid_dimensions = valid_dims
    return score


# ---------------------------------------------------------------------------
# 决策映射
# ---------------------------------------------------------------------------

def decide(payload: dict, score: ScoreBreakdown) -> tuple[str, str]:
    """
    按 decision-rules.md 映射结论。

    止盈 > 止损 > 加仓 > 持仓/减仓（有效维度不足时降级为持仓）。
    """
    # 止盈优先检查
    tp_triggered, tp_reason = check_take_profit(payload)
    if tp_triggered:
        return "止盈", tp_reason

    stop_triggered, stop_reason = check_stop_loss(payload)
    if stop_triggered:
        return "止损", stop_reason

    # 场外基金最多 3 个有效维度 / 总分上限 4，单独降低阈值
    fund_type = payload.get("fund", {}).get("type", "unknown")
    is_otc = fund_type == "otc-fund"
    add_threshold = 3 if is_otc else 4

    if score.valid_dimensions >= 2 and score.total >= add_threshold and score.events > -2:
        return "加仓", "有效评分维度充足，趋势和结构共同偏强，且未见重大利空事件。"

    if score.valid_dimensions < 2:
        return "持仓", f"有效证据维度仅 {score.valid_dimensions} 项，数据不足以支撑更强操作，保守持仓。"

    if score.total <= 0:
        return "减仓", "有效维度充足，综合评分偏弱，趋势确认不足或风险信号偏空。"

    return "持仓", "趋势尚未破坏，但加仓信号不够集中。"


# ---------------------------------------------------------------------------
# 净值节奏摘要
# ---------------------------------------------------------------------------

def nav_rhythm_summary(nav_series: list[dict]) -> tuple[str, str]:
    if not nav_series or len(nav_series) < 2:
        return "近5个交易日净值节奏数据不足。", "无"
    first = nav_series[0]
    last = nav_series[-1]
    start_nav = first.get("nav")
    end_nav = last.get("nav")
    change_pct = None
    if start_nav not in (None, 0) and end_nav is not None:
        change_pct = (end_nav - start_nav) / start_nav * 100
    summary = (
        f"近5个交易日净值从 {number_text(start_nav)} 变动到 {number_text(end_nav)}，"
        f"区间变化 {pct(change_pct)}。"
    )
    return summary, pct(change_pct)


# ---------------------------------------------------------------------------
# 今日动作指引
# ---------------------------------------------------------------------------

def same_day_guidance(payload: dict, action: str, score: ScoreBreakdown) -> dict[str, str]:
    fund_type = payload.get("fund", {}).get("type", "unknown")
    trend = payload.get("trend_30d", {})
    comparison = payload.get("comparison", {})
    events = payload.get("events") or []
    relative = None
    if trend.get("return_pct") is not None and comparison.get("return_pct") is not None:
        relative = trend.get("return_pct") - comparison.get("return_pct")

    has_real_event = any(not neutral_no_news_event(e) for e in events)
    latest_event_text = (
        "未见新的重大事件"
        if not has_real_event
        else safe_text(events[0].get("title"), "待补充")
    )

    if fund_type == "otc-fund":
        if action == "止盈":
            return {
                "today_action": "今日可按批次赎回止盈，优先锁定主要盈利部分。",
                "today_reason": "止盈条件已触发，场外基金按赎回节奏分批执行，不建议一次全部赎回。",
                "invalidation": "若净值重新走强且无新的负面信号，可暂停后续批次止盈。",
                "execution_basis": "场外基金，仅适用于日终净值节奏；注意赎回费和到账时间。",
            }
        if action == "加仓":
            return {
                "today_action": "今日可以考虑小幅申购加仓，但不建议追高重仓。",
                "today_reason": "这是场外基金，执行依赖日终净值而不是盘中价格；趋势偏强，适合分批处理。",
                "invalidation": "若下一交易日净值继续回落且相对可比标的优势收窄，取消加仓计划。",
                "execution_basis": "场外基金，仅适用于日终净值节奏。",
            }
        if action == "减仓":
            return {
                "today_action": "今日不新增申购，可考虑分批赎回减仓。",
                "today_reason": "这是场外基金，应按申购赎回节奏处理，不等待盘中技术反转。",
                "invalidation": "若下一交易日净值重新转强并伴随新的正面事件，可暂停减仓。",
                "execution_basis": "场外基金，仅适用于日终净值节奏。",
            }
        if action == "止损":
            return {
                "today_action": "今日优先提交赎回，尽快进入可执行窗口。",
                "today_reason": "止损条件已触发，对场外基金而言赎回是唯一可执行操作。",
                "invalidation": "仅当止损判定本身被证明失效时才取消。",
                "execution_basis": "场外基金，仅适用于日终净值节奏。",
            }
        return {
            "today_action": "今日维持持仓，不主动申购加仓。",
            "today_reason": f"中期趋势未破坏，且{latest_event_text}；但确认度不足以支持今日继续加仓。",
            "invalidation": "若下一交易日净值明显转弱或出现新的负面公告，则转为减仓评估。",
            "execution_basis": "场外基金，仅适用于日终净值节奏。",
        }

    # 场内基金
    if action == "止盈":
        return {
            "today_action": "今日可分批止盈，优先在反弹时减仓，不追涨卖出。",
            "today_reason": f"止盈条件已触发；综合评分 {score.total}，建议逐步锁定利润。",
            "invalidation": "若价格重新走强且无疲态信号，可暂停止盈。",
            "execution_basis": "场内基金，可结合盘中与收盘信号执行。",
        }
    if action == "加仓":
        return {
            "today_action": "今日可考虑加仓，优先分批执行，不追涨。",
            "today_reason": f"综合评分 {score.total}，有效维度 {score.valid_dimensions} 项；{latest_event_text}，未形成明显利空。",
            "invalidation": "若收盘重新跌回20日VWAP下方或资金流转负，则取消加仓。",
            "execution_basis": "场内基金，可结合盘中与收盘信号执行。",
        }
    if action == "减仓":
        return {
            "today_action": "今日以减仓为主，优先逢反弹降低仓位。",
            "today_reason": f"综合评分 {score.total}，有效维度 {score.valid_dimensions} 项；相对基准强弱 {pct(relative)}。",
            "invalidation": "若价格重新站回20日VWAP上方且资金流转正，可暂停减仓。",
            "execution_basis": "场内基金，可结合盘中与收盘信号执行。",
        }
    if action == "止损":
        return {
            "today_action": "今日应执行止损退出，不再等待额外确认。",
            "today_reason": "止损条件已触发，继续持有的赔率不再占优。",
            "invalidation": "仅当止损判定本身被证明失效时才取消。",
            "execution_basis": "场内基金，可结合盘中与收盘信号执行。",
        }
    return {
        "today_action": "今日维持持仓，不追涨加仓。",
        "today_reason": f"综合评分 {score.total}，有效维度 {score.valid_dimensions} 项；趋势未破坏但确认信号不够集中。",
        "invalidation": "若后续收盘跌回关键均衡位下方或出现新的负面事件，则转为减仓评估。",
        "execution_basis": "场内基金，可结合盘中与收盘信号执行。",
    }


# ---------------------------------------------------------------------------
# 报告各节构建
# ---------------------------------------------------------------------------

def mermaid(payload: dict, action: str) -> str:
    fund = payload.get("fund", {})
    fund_name = safe_text(fund.get("name"))
    fund_code = safe_text(fund.get("code"), "未知代码")
    return "\n".join(
        [
            "```mermaid",
            "flowchart LR",
            f'  A["输入: {fund_code} {fund_name}"] --> B["识别标的类型"]',
            '  B --> C["抓取30天走势 / 5日节奏 / VWAP / 资金流"]',
            '  C --> D["抓取昨晚至今日公告与新闻"]',
            '  D --> E["归一化证据对象"]',
            '  E --> F["规则引擎评分 + 止损检查"]',
            f'  F --> G["输出建议: {action}"]',
            "```",
        ]
    )


def build_cost_basis_lines(payload: dict) -> list[str]:
    """若用户提供了持仓成本，展示止损参数。"""
    cost_basis = payload.get("cost_basis")
    if cost_basis is None:
        return []
    stop_loss_pct = payload.get("stop_loss_pct", 0.05)
    stop_line = cost_basis * (1 - stop_loss_pct)
    lines = [
        "## 持仓成本与止损参数",
        f"- 持仓成本: {number_text(cost_basis)}",
        f"- 止损比例: {stop_loss_pct * 100:.1f}%",
        f"- 止损线: {number_text(stop_line)}",
        "",
    ]
    return lines


def build_trend_lines(trend: dict, comparison: dict) -> list[str]:
    lines = ["## 近30天走势"]
    start_date = safe_text(trend.get("window_start_date"), "待补充")
    end_date = safe_text(trend.get("window_end_date"), "待补充")
    start_nav = number_text(trend.get("window_start_nav"))
    end_nav = number_text(trend.get("window_end_nav"))
    lines.append(f"- 观察区间: {start_date} 至 {end_date}")
    lines.append(f"- 区间起点净值/价格: {start_nav}")
    lines.append(f"- 区间终点净值/价格: {end_nav}")
    lines.append(f"- 基金区间涨跌幅: {pct(trend.get('return_pct'))}")
    comparison_label = safe_text(comparison.get("label"), "比较对象")
    lines.append(f"- {comparison_label}区间涨跌幅: {pct(comparison.get('return_pct'))}")

    relative = None
    if trend.get("return_pct") is not None and comparison.get("return_pct") is not None:
        relative = trend["return_pct"] - comparison["return_pct"]
    lines.append(f"- 相对强弱: {pct(relative)}")

    if relative is None:
        interpretation = "相对比较结果待补充。"
    elif relative > 0:
        interpretation = "近30天走势强于比较对象，趋势占优。"
    elif relative < 0:
        interpretation = "近30天走势略弱于比较对象，强度一般。"
    else:
        interpretation = "近30天走势与比较对象大致持平。"
    lines.append(f"- 趋势解读: {interpretation}")
    lines.append("")
    return lines


def build_otc_rhythm_lines(kline: dict) -> list[str]:
    lines = ["## 近5个交易日净值节奏"]
    nav_series = kline.get("nav_series") or []
    summary, change_pct = nav_rhythm_summary(nav_series)
    lines.append(f"- 节奏概览: {summary}")
    lines.append(f"- 净值上涨日数量: {number_text(kline.get('positive_days'))}")
    lines.append(f"- 净值下跌日数量: {number_text(kline.get('negative_days'))}")

    # 判断最新一日方向（优先用 change_pct，无则用末两日净值差）
    latest_dir = "待补充"
    if nav_series:
        last = nav_series[-1]
        last_change = last.get("change_pct")
        if last_change is not None:
            latest_dir = "上涨" if last_change > 0 else ("下跌" if last_change < 0 else "持平")
        elif len(nav_series) >= 2:
            prev_nav = nav_series[-2].get("nav")
            curr_nav = last.get("nav")
            if prev_nav is not None and curr_nav is not None and prev_nav != 0:
                latest_dir = "上涨" if curr_nav > prev_nav else ("下跌" if curr_nav < prev_nav else "持平")
    lines.append(f"- 最新一日方向: {latest_dir}")
    lines.append(f"- 近5个交易日区间变化: {change_pct}")
    lines.append("")
    return lines


def build_exchange_lines(kline: dict, vwap: dict, flow: dict) -> list[str]:
    return [
        "## 最近5个交易日K线与20日VWAP",
        f"- 近5日阳线天数: {number_text(kline.get('positive_days'))}",
        f"- 近5日阴线天数: {number_text(kline.get('negative_days'))}",
        f"- 最新结构信号: {safe_text(kline.get('latest_signal'), '待补充')}",
        f"- 20日VWAP: {number_text(vwap.get('value'))}",
        f"- 最新收盘价: {number_text(vwap.get('last_close'))}",
        f"- 收盘价相对20日VWAP偏离: {pct(vwap.get('deviation_pct'))}",
        "",
        "## 主力净流入或替代指标",
        f"- 指标名称: {safe_text(flow.get('label'), '待补充')}",
        f"- 近5日累计: {money(flow.get('cumulative_5d'))}",
        f"- 近5日正流入天数: {number_text(flow.get('positive_days'))}",
        f"- 近5日负流入天数: {number_text(flow.get('negative_days'))}",
        f"- 数据来源: {safe_text(flow.get('source'), '待补充')}",
        "",
    ]


def build_events_lines(events: list[dict]) -> list[str]:
    lines = ["## 昨晚至今日公告与重大新闻"]
    material_events = [e for e in events if not neutral_no_news_event(e)]
    if not material_events:
        lines.append("- 无")
        lines.append("")
        return lines

    for event in material_events:
        bias_label = safe_text(event.get("bias"), "待补充")
        lines.append(
            "- "
            + safe_text(event.get("published_at"), "待补充")
            + " | "
            + bias_label
            + " | "
            + safe_text(event.get("source"), "待补充")
            + " | "
            + safe_text(event.get("title"), "待补充")
        )
    lines.append("")
    return lines


def build_evidence_summary(
    fund_type: str,
    trend: dict,
    comparison: dict,
    kline: dict,
    vwap: dict,
    flow: dict,
) -> str:
    relative = None
    if trend.get("return_pct") is not None and comparison.get("return_pct") is not None:
        relative = trend["return_pct"] - comparison["return_pct"]

    comparison_label = safe_text(comparison.get("label"), "比较对象")
    if fund_type == "otc-fund":
        nav_summary, _ = nav_rhythm_summary(kline.get("nav_series") or [])
        return (
            f"近30天涨跌幅 {pct(trend.get('return_pct'))}，"
            f"相对{comparison_label}为 {pct(relative)}；"
            f"{nav_summary}"
        )

    return (
        f"近30天涨跌幅 {pct(trend.get('return_pct'))}，"
        f"相对{comparison_label}为 {pct(relative)}；"
        f"近5日结构 {number_text(kline.get('positive_days'))}阳{number_text(kline.get('negative_days'))}阴；"
        f"收盘价相对20日VWAP偏离 {pct(vwap.get('deviation_pct'))}；"
        f"近5日资金流累计 {money(flow.get('cumulative_5d'))}。"
    )


# ---------------------------------------------------------------------------
# 主渲染函数
# ---------------------------------------------------------------------------

def render_report(raw_payload: dict) -> str:
    # 归一化输入格式
    payload = _normalize_payload(raw_payload)
    fund = payload.get("fund", {})
    report_date = safe_text(payload.get("report_date"), "待补充")
    trend = payload.get("trend_30d", {})
    comparison = payload.get("comparison", {})
    kline = payload.get("kline_5d", {})
    vwap = payload.get("vwap_20d", {})
    flow = payload.get("money_flow", {})
    events = payload.get("events") or []

    # 组合仓位评估
    portfolio = assess_portfolio(payload)

    score = build_score(payload)
    action, action_reason = decide(payload, score)

    # 根据组合仓位调整操作建议
    adjusted_action, portfolio_override_reason = adjust_action_for_portfolio(action, portfolio)
    if portfolio_override_reason:
        action = adjusted_action
        action_reason = portfolio_override_reason + "（原评分建议：" + action + "）"

    today = same_day_guidance(payload, action, score)

    fund_code = safe_text(fund.get("code"), "未知代码")
    fund_name = safe_text(fund.get("name"), "基金名称待补充")
    fund_type = safe_text(fund.get("type"), "unknown")
    manager = safe_text(fund.get("manager"), "待补充")
    comparison_label = safe_text(comparison.get("label"), "比较对象")

    lines: list[str] = [
        f"# {fund_code} {fund_name} {report_date}",
        "",
        "## 标的概览",
        f"- 标的类型: {fund_type}",
        f"- 管理人: {manager}",
        f"- 比较基准: {comparison_label}",
        f"- 报告日期: {report_date}",
        "",
        "## 流程视图",
        mermaid(payload, action),
        "",
    ]

    # 持仓成本段（可选）
    lines.extend(build_cost_basis_lines(payload))

    # 组合仓位评估段（可选）
    if portfolio.weight is not None:
        lines.extend([
            "## 组合仓位评估",
            f"- 持仓权重: {portfolio.weight * 100:.1f}%",
            f"- 集中度等级: {portfolio.concentration_level}",
            f"- 评估说明: {portfolio.note}",
            "",
        ])

    lines.extend(build_trend_lines(trend, comparison))

    if fund_type == "otc-fund":
        lines.extend(build_otc_rhythm_lines(kline))
    else:
        lines.extend(build_exchange_lines(kline, vwap, flow))

    lines.extend(build_events_lines(events))

    # 评分明细
    score_detail = (
        f"trend={score.trend}, structure={score.structure}, "
        f"vwap={score.vwap}, flow={score.flow}, events={score.events}, "
        f"total={score.total}, valid_dims={score.valid_dimensions}"
    )
    lines.extend(
        [
            "## 操作建议与理由",
            f"- 建议: **{action}**",
            f"- 规则判断: {action_reason}",
            f"- 证据摘要: {build_evidence_summary(fund_type, trend, comparison, kline, vwap, flow)}",
            f"- 评分明细: {score_detail}",
            "",
            "## 今日动作",
            f"- 今日动作: {today['today_action']}",
            f"- 执行理由: {today['today_reason']}",
            f"- 动作失效条件: {today['invalidation']}",
            f"- 适用口径: {today['execution_basis']}",
            "",
            "> 本报告仅供研究参考，不构成个人投资建议。",
        ]
    )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 路径与入口
# ---------------------------------------------------------------------------

def default_output_path(payload: dict) -> Path:
    script_dir = Path(__file__).resolve().parent
    skill_dir = script_dir.parent
    report_date = safe_text(payload.get("report_date"), "unknown-date")
    fund_code = safe_text(payload.get("fund", {}).get("code"), "unknown-code")
    filename = f"{fund_code}-{report_date}.md"
    out_dir = skill_dir / "reports" / str(report_date)
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir / filename


def load_json(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8-sig")
    return json.loads(raw)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a fund trading signal report.")
    parser.add_argument("input", type=Path, help="Normalized JSON input")
    parser.add_argument("--output", type=Path, help="Markdown output path")
    args = parser.parse_args()

    payload = load_json(args.input)
    report = render_report(payload)
    output_path = args.output or default_output_path(payload)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding="utf-8-sig")
    sys.stdout.write(str(output_path) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
