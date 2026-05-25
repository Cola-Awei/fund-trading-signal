#!/usr/bin/env python3
"""
回测框架 (Backtest Engine)

对归一化 JSON 序列逐日跑评分，统计信号命中率。

输入格式：
  目录结构：
    backtest-data/
      2026-05-01.json
      2026-05-02.json
      ...
  每个 JSON 是 normalize.py 输出的归一化格式。

输出：
  - 每日信号记录表
  - 信号命中率汇总
  - 混淆矩阵

用法：
  python backtest.py backtest-data/ --forward 5 --output report.md

参数：
  --forward N    前瞻天数（默认 5）
  --output PATH  输出 Markdown 报告路径
"""

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# 复用 build_report 的评分逻辑
try:
    from scripts.build_report import build_score, _normalize_payload
except ImportError:
    # 允许从同目录直接 import
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from build_report import build_score, _normalize_payload


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class Signal:
    date: str
    fund_code: str
    action: str           # 加仓 / 持仓 / 减仓 / 止损
    total_score: int
    valid_dims: int
    current_price: Optional[float] = None
    forward_price: Optional[float] = None
    forward_return_pct: Optional[float] = None
    classification: str = "unclassified"  # correct_buy / false_buy / correct_sell / false_sell / neutral


# ---------------------------------------------------------------------------
# 决策模拟（简化版，不含组合权重调整和止损）
# ---------------------------------------------------------------------------

def decide_simple(payload: dict, score) -> str:
    """简化版决策：不考虑组合权重和止损，纯评分映射。"""
    if score.valid_dimensions >= 2 and score.total >= 4 and score.events > -2:
        return "加仓"
    if score.valid_dimensions < 2:
        return "持仓"
    if score.total <= 0:
        return "减仓"
    return "持仓"


def get_current_price(payload: dict) -> Optional[float]:
    """提取最新价格/净值。"""
    # 场内：vwap_20d.last_close
    vwap = _normalize_payload(payload).get("vwap_20d", {})
    last_close = vwap.get("last_close")
    if last_close is not None:
        return float(last_close)

    # 场外：kline_5d.nav_series 末项净值
    kline = _normalize_payload(payload).get("kline_5d", {})
    nav_series = kline.get("nav_series") or []
    if nav_series:
        return nav_series[-1].get("nav")

    # 尝试 trend_30d.end_nav
    trend = _normalize_payload(payload).get("trend_30d", {})
    end_nav = trend.get("end_nav")
    if end_nav is not None:
        return float(end_nav)

    return None


# ---------------------------------------------------------------------------
# 回测核心
# ---------------------------------------------------------------------------

def run_backtest(data_dir: Path, forward_days: int = 5) -> list[Signal]:
    """
    遍历 data_dir 下的归一化 JSON 文件，逐日生成信号并评估。

    返回 Signal 列表。
    """
    # 收集并排序所有 JSON 文件
    json_files = sorted(data_dir.glob("*.json"))
    if not json_files:
        print("错误：目录中没有 JSON 文件", file=sys.stderr)
        return []

    # 加载所有数据
    records: list[dict] = []
    dates: list[str] = []
    for f in json_files:
        try:
            data = json.loads(f.read_text(encoding="utf-8-sig"))
            records.append(data)
            dates.append(f.stem)  # 文件名 = 日期
        except Exception as e:
            print(f"警告：跳过 {f.name}（{e}）", file=sys.stderr)

    signals: list[Signal] = []

    for i, (date, payload) in enumerate(zip(dates, records)):
        norm = _normalize_payload(payload)
        score = build_score(payload)
        action = decide_simple(payload, score)
        current_price = get_current_price(payload)

        signal = Signal(
            date=date,
            fund_code=norm["fund"]["code"],
            action=action,
            total_score=score.total,
            valid_dims=score.valid_dimensions,
            current_price=current_price,
        )

        # 前瞻：找 forward_days 后的价格
        target_idx = i + forward_days
        if target_idx < len(records):
            forward_price = get_current_price(records[target_idx])
            signal.forward_price = forward_price
            if current_price and forward_price and current_price != 0:
                signal.forward_return_pct = round(
                    (forward_price - current_price) / current_price * 100, 2
                )

        # 分类信号
        if signal.forward_return_pct is not None:
            if action == "加仓":
                signal.classification = (
                    "correct_buy" if signal.forward_return_pct > 0 else "false_buy"
                )
            elif action in ("减仓", "止损"):
                signal.classification = (
                    "correct_sell" if signal.forward_return_pct < 0 else "false_sell"
                )
            else:
                signal.classification = "neutral"

        signals.append(signal)

    return signals


# ---------------------------------------------------------------------------
# 报告生成
# ---------------------------------------------------------------------------

def generate_report(signals: list[Signal], forward_days: int) -> str:
    """生成 Markdown 格式的回测报告。"""
    lines: list[str] = [
        "# 回测报告",
        "",
        f"- 前瞻天数: {forward_days} 天",
        f"- 总信号数: {len(signals)}",
        f"- 可评估信号数: {sum(1 for s in signals if s.classification != 'unclassified')}",
        "",
        "## 信号分布",
        "",
    ]

    # 信号分布
    dist = defaultdict(int)
    for s in signals:
        dist[s.action] += 1
    lines.append("| 操作 | 次数 | 占比 |")
    lines.append("|------|------|------|")
    total = len(signals) or 1
    for action in ("加仓", "持仓", "减仓", "止损"):
        count = dist[action]
        lines.append(f"| {action} | {count} | {count / total * 100:.1f}% |")
    lines.append("")

    # 命中率统计
    lines.append("## 命中率统计")
    lines.append("")
    lines.append(f"仅统计前瞻 {forward_days} 天内可验证的信号。")
    lines.append("")

    correct_buys = sum(1 for s in signals if s.classification == "correct_buy")
    false_buys = sum(1 for s in signals if s.classification == "false_buy")
    correct_sells = sum(1 for s in signals if s.classification == "correct_sell")
    false_sells = sum(1 for s in signals if s.classification == "false_sell")
    total_buy = correct_buys + false_buys
    total_sell = correct_sells + false_sells

    lines.append("| 指标 | 值 |")
    lines.append("|------|-----|")
    lines.append(f"| 买入命中率 | {correct_buys}/{total_buy} = {correct_buys / max(total_buy, 1) * 100:.1f}% |")
    lines.append(f"| 卖出命中率 | {correct_sells}/{total_sell} = {correct_sells / max(total_sell, 1) * 100:.1f}% |")
    actionable = total_buy + total_sell
    all_correct = correct_buys + correct_sells
    lines.append(f"| 综合命中率 | {all_correct}/{actionable} = {all_correct / max(actionable, 1) * 100:.1f}% |")
    lines.append("")

    # 混淆矩阵
    lines.append("## 混淆矩阵")
    lines.append("")
    lines.append("|  | 实际涨 (N天) | 实际跌 (N天) |")
    lines.append("|--|-------------|-------------|")
    lines.append(f"| 预测涨 (加仓) | {correct_buys} | {false_buys} |")
    lines.append(f"| 预测跌 (减仓/止损) | {false_sells} | {correct_sells} |")
    lines.append("")

    # 每日信号详情
    lines.append("## 每日信号详情")
    lines.append("")
    lines.append("| 日期 | 操作 | 评分 | 有效维度 | 当前价 | 前瞻价 | 前瞻收益 | 分类 |")
    lines.append("|------|------|------|----------|--------|--------|----------|------|")
    for s in signals:
        fwd_price = f"{s.forward_price:.4f}" if s.forward_price is not None else "—"
        fwd_ret = f"{s.forward_return_pct:+.2f}%" if s.forward_return_pct is not None else "—"
        cls_map = {
            "correct_buy": "✅正确买入",
            "false_buy": "❌错误买入",
            "correct_sell": "✅正确卖出",
            "false_sell": "❌错误卖出",
            "neutral": "➖中性",
            "unclassified": "—",
        }
        cls_label = cls_map.get(s.classification, s.classification)
        cur_price = f"{s.current_price:.4f}" if s.current_price is not None else "—"
        lines.append(
            f"| {s.date} | {s.action} | {s.total_score} | {s.valid_dims} "
            f"| {cur_price} | {fwd_price} | {fwd_ret} | {cls_label} |"
        )
    lines.append("")

    # 免责
    lines.append("---")
    lines.append("")
    lines.append("> ⚠️ **重要提示**：")
    lines.append("> 1. 本回测使用评分引擎自身的信号逻辑，不代表对未来收益的预测。")
    lines.append("> 2. 评分阈值（加仓≥4分、减仓≤0分）**未经大规模历史数据校准**，仅供参考。")
    lines.append("> 3. 回测样本量有限，结论不具有统计显著性，不构成投资建议。")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 示例数据生成器
# ---------------------------------------------------------------------------

def generate_sample_data(out_dir: Path, fund_code: str = "025857", fund_name: str = "测试基金", days: int = 30):
    """生成模拟回测数据（用于演示）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    import random
    from datetime import datetime, timedelta

    random.seed(42)
    base_nav = 1.40

    for day_offset in range(days):
        date = (datetime(2026, 5, 1) + timedelta(days=day_offset)).strftime("%Y-%m-%d")
        nav = round(base_nav + random.uniform(-0.05, 0.08), 4)
        base_nav = nav  # 随机游走

        # 生成近5日净值序列（随机波动）
        nav_series = []
        base = nearest_past_nav = nav
        for i in range(5):
            past_date = (datetime(2026, 5, 1) + timedelta(days=day_offset - 4 + i)).strftime("%Y-%m-%d")
            past_nav = round(base + random.uniform(-0.02, 0.02), 4)
            nav_series.append({"date": past_date, "nav": past_nav})
            if i == 4:
                nearest_past_nav = past_nav

        pos_days = sum(1 for i in range(1, len(nav_series)) if nav_series[i]["nav"] > nav_series[i-1]["nav"])
        neg_days = 4 - pos_days

        # 30天趋势
        trend_return = round((nav - 1.38) / 1.38 * 100, 2)

        # 比较对象
        bench_return = round(trend_return + random.uniform(-2, 2), 2)

        record = {
            "fund_type": "otc-fund",
            "fund_code": fund_code,
            "fund_name": fund_name,
            "manager": "测试基金公司",
            "benchmark": "跟踪指数",
            "report_date": date,
            "trend_30d": {
                "return_pct": trend_return,
                "start_nav": 1.38,
                "end_nav": nav,
            },
            "comparison": {
                "name": "跟踪指数",
                "return_pct": bench_return,
            },
            "kline_5d": {
                "positive_days": pos_days,
                "negative_days": neg_days,
                "nav_series": nav_series,
            },
            "events": [],
        }

        out_path = out_dir / f"{date}.json"
        out_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="基金交易信号回测引擎")
    parser.add_argument("data_dir", type=Path, help="归一化 JSON 数据目录")
    parser.add_argument("--forward", type=int, default=5, help="前瞻天数 (默认 5)")
    parser.add_argument("--output", "-o", type=Path, help="输出 Markdown 报告路径")
    parser.add_argument("--generate-sample", action="store_true", help="生成模拟回测数据")
    args = parser.parse_args()

    if args.generate_sample:
        generate_sample_data(args.data_dir)
        print(f"✅ 已生成模拟数据到 {args.data_dir}")
        return 0

    if not args.data_dir.exists():
        print(f"错误：目录 {args.data_dir} 不存在", file=sys.stderr)
        return 1

    signals = run_backtest(args.data_dir, args.forward)
    if not signals:
        print("无有效信号", file=sys.stderr)
        return 1

    report = generate_report(signals, args.forward)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding="utf-8-sig")
        print(f"✅ 回测报告已输出到 {args.output}")
    else:
        print(report)

    return 0


if __name__ == "__main__":
    sys.exit(main())
