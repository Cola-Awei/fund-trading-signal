#!/usr/bin/env python3
"""
端到端基金分析编排脚本 (End-to-End Pipeline Orchestrator)

输入基金代码和用户参数，自动完成：
  1. 交易日检测 → 确定有效报告日期
  2. 数据归一化（内置 normalize.py）
  3. 报告生成（内置 build_report.py）
  4. 输出最终 Markdown 报告

使用模式：
  模式1 — 完整 JSON 配置文件（有数据时）：
    python run_pipeline.py --config input.json --output reports/

  模式2 — 生成数据采集指令（无数据时）：
    python run_pipeline.py --code 025857 --name "华夏中证电网ETF联接C" --instruct

  模式3 — 交互式参考（仅做交易日检测 + 指令）：
    python run_pipeline.py --code 025857 --check-date

配置文件格式（与 normalize.py from_config 兼容）：
  {
    "fund_code": "025857",
    "fund_name": "华夏中证电网ETF联接C",
    "manager": "华夏基金",
    "benchmark": "中证电网指数",
    "nav_series": [...],
    "kline_series": [...],
    "money_flow_daily": [...],
    "events": [...],
    "comparison_return": 3.38,
    "comparison_name": "中证电网指数",
    "cost_basis": 1.35,
    "position_weight": 0.15,
    "portfolio_total": 100000,
    "stop_loss_pct": 0.05,
    "take_profit_pct": 0.20,
    "report_date": "2026-05-25"
  }
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

# 确保脚本目录在 path 中
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# ============================================================
# 交易日检测
# ============================================================

# 中国 A 股 2026 年节假日（非交易日）
# 基于国务院放假安排预估，以实际公告为准
CHINA_HOLIDAYS_2026: set[str] = set()

# 2026 年春节：预计 2月15日-2月21日（除夕 2月16日）
_spring_festival = [date(2026, 2, d) for d in range(13, 22)]
# 清明节：4月4日-4月6日
_qingming = [date(2026, 4, d) for d in range(4, 7)]
# 劳动节：5月1日-5月5日
_labor_day = [date(2026, 5, d) for d in range(1, 6)]
# 端午节：5月31日-6月2日（端午 6月1日）
_dragon_boat = [date(2026, 5, 31), date(2026, 6, 1), date(2026, 6, 2)]
# 中秋节+国庆节：9月25日-10月8日
_mid_autumn_national = [date(2026, 9, d) for d in range(25, 31)] + [date(2026, 10, d) for d in range(1, 9)]
# 元旦：2027年1月1日-1月3日
_new_year_2027 = [date(2027, 1, d) for d in range(1, 4)]

for _holidays in [_spring_festival, _qingming, _labor_day, _dragon_boat,
                  _mid_autumn_national, _new_year_2027]:
    for _d in _holidays:
        CHINA_HOLIDAYS_2026.add(_d.isoformat())


def is_weekend(d: date) -> bool:
    """周六或周日"""
    return d.weekday() >= 5  # Monday=0, Sunday=6


def is_trading_day(d: date) -> bool:
    """判断是否为 A 股交易日（考虑周末和节假日）"""
    if is_weekend(d):
        return False
    if d.isoformat() in CHINA_HOLIDAYS_2026:
        return False
    return True


def get_effective_report_date(target_date: Optional[date] = None) -> tuple[date, str]:
    """
    获取有效报告日期。

    如果 target_date 是交易日则直接使用；
    如果是非交易日，回退到最近的上一个交易日。

    返回 (有效日期, 说明文字)
    """
    d = target_date or date.today()
    original = d

    if is_trading_day(d):
        return d, f"{d.isoformat()} 为交易日，正常分析。"

    # 回退到上一个交易日，最多回退 10 天
    note_parts = []
    if is_weekend(d):
        note_parts.append(f"{d.isoformat()} 为{'周六' if d.weekday() == 5 else '周日'}（非交易日）")
    else:
        note_parts.append(f"{d.isoformat()} 为节假日（非交易日）")

    for _ in range(10):
        d = d - timedelta(days=1)
        if is_trading_day(d):
            note_parts.append(f"回退至最近交易日 {d.isoformat()}。")
            return d, "".join(note_parts)

    # 极端情况：回退超过 10 天仍未找到交易日，使用上一个周五
    while d.weekday() != 4:  # Friday
        d = d - timedelta(days=1)
    note_parts.append(f"回退超过10天未找到交易日，使用 {d.isoformat()}。")
    return d, "".join(note_parts)


def weekend_adjust_date(d: date) -> date:
    """仅处理周末回退，不动节假日"""
    while is_weekend(d):
        d = d - timedelta(days=1)
    return d


# ============================================================
# 数据采集指令生成
# ============================================================

def generate_data_instructions(
    fund_code: str,
    fund_name: str,
    effective_date: date,
    cost_basis: Optional[float] = None,
    position_weight: Optional[float] = None,
) -> str:
    """
    根据基金代码和分析日期，生成 AI 应执行的数据采集指令。

    输出可直接作为 AI 的 prompt 使用。
    """
    from normalize import classify_fund

    fund_type, market = classify_fund(fund_code)
    is_listed = fund_type in ("etf", "lof")

    end_date_str = effective_date.isoformat()
    start_date_30 = (effective_date - timedelta(days=45)).isoformat()  # 多取几天防止停牌空缺
    start_date_5 = (effective_date - timedelta(days=10)).isoformat()

    lines = [
        f"# 数据采集指令：{fund_code} {fund_name}",
        f"分析日期：{end_date_str}（{'交易日' if is_trading_day(effective_date) else '非交易日，已回退'}）",
        f"基金类型：{fund_type}（{'场内' if is_listed else '场外'}）",
        "",
    ]

    if is_listed:
        sh_code = f"sh{fund_code}" if market == "sh" else f"sz{fund_code}"
        lines.extend([
            "## 场内基金数据采集（使用 westock-data）",
            "",
            "### 1. K 线数据",
            f"```bash",
            f"westock-data kline {sh_code} --period day --limit 30",
            f"```",
            f"提取：最近 30 个交易日的 open/close/high/low/volume",
            "",
            "### 2. 资金流向",
            f"```bash",
            f"westock-data asfund {sh_code}",
            f"```",
            f"提取：近 5 个交易日的 net_flow（主力净流入，单位亿元）",
            "",
            "### 3. 实时行情 + 跟踪指数",
            f"```bash",
            f"westock-data quote {sh_code}",
            f"```",
            f"提取：最新价、涨跌幅、跟踪指数代码及涨跌幅",
            "",
            "### 4. 事件面（公告 + 新闻）",
            f"```bash",
            f"neodata-financial-search \"{fund_name} 近一周公告新闻\" --data-type doc",
            f"```",
            f"提取：标题、时间、方向（positive/negative/neutral）",
            "",
        ])
    else:
        lines.extend([
            "## 场外基金数据采集（使用 neodata-financial-search）",
            "",
            "### 1. 净值历史",
            f"```bash",
            f"neodata-financial-search \"{fund_code} {fund_name} 近30天净值\" --data-type api",
            f"```",
            f"提取：最近 30 个交易日的净值 (nav) 和日涨跌幅 (change_pct)",
            "",
            "### 2. 跟踪指数行情",
            f"优先查找基金跟踪指数（如中证电网指数），然后：",
            f"```bash",
            f"westock-data quote <指数代码>",
            f"```",
            f"或",
            f"```bash",
            f"neodata-financial-search \"<跟踪指数名称> 近30天涨跌幅\" --data-type api",
            f"```",
            f"提取：指数近 30 天涨跌幅作为比较对象",
            "",
            "### 3. 事件面（公告 + 新闻）",
            f"```bash",
            f"neodata-financial-search \"{fund_name} 近一周公告新闻\" --data-type doc",
            f"```",
            f"提取：标题、时间、方向（positive/negative/neutral）",
            "",
        ])

    lines.extend([
        "## 通用数据采集",
        "",
        "### 4. 基金基本信息",
        f"```bash",
        f"neodata-financial-search \"{fund_code} {fund_name} 基金经理 跟踪指数 管理规模\" --data-type api",
        f"```",
        f"提取：管理人名称、跟踪指数全称、基金经理",
        "",
    ])

    if cost_basis is not None or position_weight is not None:
        lines.extend([
            "## 用户持仓参数",
            "",
        ])
        if cost_basis is not None:
            lines.append(f"- 持仓成本: {cost_basis}")
        if position_weight is not None:
            lines.append(f"- 持仓权重: {position_weight * 100:.0f}%")

    lines.extend([
        "",
        "## 数据填入方式（选其一）",
        "",
        "### 方式1：生成 JSON 配置文件（推荐）",
        "将上述数据整理为以下格式，保存为 input.json：",
        "```json",
        json.dumps({
            "fund_code": fund_code,
            "fund_name": fund_name,
            "manager": "待补充",
            "benchmark": "待补充",
            "report_date": end_date_str,
            "nav_series": [
                {"date": "2026-05-19", "nav": 1.4036},
                {"date": "2026-05-20", "nav": 1.4120},
            ],
            "events": [],
            "comparison_return": 0.0,
            "comparison_name": "待补充",
            "cost_basis": cost_basis,
            "position_weight": position_weight,
        }, ensure_ascii=False, indent=2),
        "```",
        "",
        "### 方式2：编程模式",
        "```python",
        "from scripts.normalize import Normalizer",
        f"n = Normalizer('{fund_code}', '{fund_name}')",
        "n.feed_nav_series([...])",
        "n.feed_comparison(3.38, '中证电网指数')",
        f"n.set_position(cost_basis={cost_basis}, weight={position_weight})",
        "n.to_json()",
        "```",
        "",
        "### 然后运行端到端管道",
        "```bash",
        f"python scripts/run_pipeline.py --config input.json --output reports/",
        "```",
    ])

    return "\n".join(lines)


# ============================================================
# 端到端管道
# ============================================================

def _get_config_key(config: dict, flat_key: str, nested_path: str, default=None):
    """兼容扁平格式和嵌套格式的配置读取"""
    if flat_key in config:
        return config[flat_key]
    parts = nested_path.split(".")
    node = config
    for p in parts:
        if isinstance(node, dict) and p in node:
            node = node[p]
        else:
            return default
    return node


def _flatten_config(config: dict) -> dict:
    """将嵌套格式（fund.code / fund.name）转为扁平格式（fund_code / fund_name）"""
    flat = dict(config)
    # 展平 fund 对象
    if "fund" in config and isinstance(config["fund"], dict):
        fund = config["fund"]
        if "code" in fund:
            flat.setdefault("fund_code", fund["code"])
        if "name" in fund:
            flat.setdefault("fund_name", fund["name"])
        if "type" in fund:
            flat.setdefault("fund_type", fund["type"])
        if "manager" in fund:
            flat.setdefault("manager", fund["manager"])
    # 展平 comparison（label → name）
    if "comparison" in config and isinstance(config["comparison"], dict):
        comp = config["comparison"]
        if "return_pct" in comp and "comparison_return" not in flat:
            flat.setdefault("comparison_return", comp["return_pct"])
        if "label" in comp and "comparison_name" not in flat:
            flat.setdefault("comparison_name", comp["label"])
        if "name" in comp and "comparison_name" not in flat:
            flat.setdefault("comparison_name", comp["name"])
    return flat


def run_full_pipeline(
    config: dict,
    output_dir: Optional[Path] = None,
) -> tuple[str, Path]:
    """
    执行完整管道：交易日检测 → 归一化 → 报告生成。

    返回 (报告内容, 输出文件路径)
    """
    from normalize import Normalizer
    from build_report import render_report

    # 1. 交易日检测
    report_date_str = config.get("report_date", "")
    if report_date_str:
        try:
            target_date = datetime.strptime(report_date_str, "%Y-%m-%d").date()
        except ValueError:
            target_date = date.today()
    else:
        target_date = date.today()

    effective_date, date_note = get_effective_report_date(target_date)
    config["report_date"] = effective_date.isoformat()

    # 2. 归一化
    # 将嵌套格式转为扁平格式（兼容旧版 sample-clean.json 等）
    flat_config = _flatten_config(config)
    normalizer = Normalizer.from_config(flat_config)

    # 注入用户持仓参数（止盈/止损）
    if "take_profit_pct" in config:
        normalizer.result["take_profit_pct"] = config["take_profit_pct"]
    if "stop_loss_pct" in config and config["stop_loss_pct"] != 0.05:
        normalizer.result["stop_loss_pct"] = config["stop_loss_pct"]

    issues = normalizer.validate()
    if issues:
        normalizer.result["_warnings"] = issues

    payload = normalizer.to_dict()

    # 注入交易日备注
    payload["_trading_day_note"] = date_note

    # 3. 报告生成
    report = render_report(payload)

    # 4. 输出路径
    fund_code = _get_config_key(config, "fund_code", "fund.code", "unknown")
    if output_dir is None:
        skill_dir = SCRIPT_DIR.parent
        output_dir = skill_dir / "reports" / effective_date.isoformat()

    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{fund_code}-{effective_date.isoformat()}.md"
    output_path.write_text(report, encoding="utf-8-sig")

    return report, output_path


# ============================================================
# 命令行入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="基金交易信号端到端编排脚本",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  # 完整管道（有数据配置文件）
  python run_pipeline.py --config input.json --output reports/

  # 生成数据采集指令
  python run_pipeline.py --code 025857 --name "华夏中证电网ETF联接C" --instruct

  # 仅检查交易日
  python run_pipeline.py --code 025857 --check-date

  # 带持仓参数的管道
  python run_pipeline.py --config input.json --cost-basis 1.35 --position-weight 0.15 --output reports/
        """,
    )

    # 基金标识
    parser.add_argument("--config", "-c", help="JSON 配置文件路径（含完整原始数据）")
    parser.add_argument("--code", help="基金代码")
    parser.add_argument("--name", default="", help="基金名称")

    # 模式选择
    parser.add_argument("--instruct", action="store_true",
                        help="生成数据采集指令（告诉 AI 该查什么数据）")
    parser.add_argument("--check-date", action="store_true",
                        help="仅检查目标日期是否为交易日")

    # 持仓参数
    parser.add_argument("--cost-basis", type=float, help="持仓成本")
    parser.add_argument("--position-weight", type=float, help="持仓权重 (0~1)")
    parser.add_argument("--portfolio-total", type=float, help="组合总资产（元）")
    parser.add_argument("--stop-loss-pct", type=float, default=0.05,
                        help="止损比例 (默认 0.05 = 5%%)")
    parser.add_argument("--take-profit-pct", type=float, default=0.20,
                        help="止盈比例 (默认 0.20 = 20%%)")

    # 日期
    parser.add_argument("--date", help="目标分析日期 (YYYY-MM-DD)，默认今天")

    # 输出
    parser.add_argument("--output", "-o", default="reports/",
                        help="报告输出目录 (默认 reports/)")
    parser.add_argument("--quiet", "-q", action="store_true",
                        help="静默模式，仅输出报告路径")

    args = parser.parse_args()

    # ---- 模式：仅检查交易日 ----
    if args.check_date:
        if not args.code:
            print("错误：--check-date 需要 --code")
            sys.exit(1)
        target = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else date.today()
        effective, note = get_effective_report_date(target)
        print(f"目标日期: {target.isoformat()}")
        print(f"有效日期: {effective.isoformat()}")
        print(f"说明: {note}")
        print(f"交易日: {'是' if is_trading_day(effective) else '否（已回退）'}")
        sys.exit(0)

    # ---- 模式：生成数据采集指令 ----
    if args.instruct:
        if not args.code:
            print("错误：--instruct 需要 --code 和 --name")
            sys.exit(1)
        target = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else date.today()
        effective, _ = get_effective_report_date(target)
        instructions = generate_data_instructions(
            fund_code=args.code,
            fund_name=args.name,
            effective_date=effective,
            cost_basis=args.cost_basis,
            position_weight=args.position_weight,
        )
        print(instructions)
        sys.exit(0)

    # ---- 模式：完整管道 ----
    if not args.config:
        parser.print_help()
        print("\n错误：需要 --config 配置文件，或使用 --instruct 生成数据采集指令。")
        sys.exit(1)

    # 加载配置
    config_path = Path(args.config)
    if not config_path.exists():
        print(f"错误：配置文件不存在: {config_path}")
        sys.exit(1)

    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)

    # 补充命令行参数到配置
    if args.code:
        config.setdefault("fund_code", args.code)
    if args.name:
        config.setdefault("fund_name", args.name)
    if args.date:
        target = datetime.strptime(args.date, "%Y-%m-%d").date()
        config["report_date"] = target.isoformat()

    # 持仓参数
    pos_updates = {}
    for key, val in [
        ("cost_basis", args.cost_basis),
        ("position_weight", args.position_weight),
        ("portfolio_total", args.portfolio_total),
    ]:
        if val is not None:
            pos_updates[key] = val
    if pos_updates:
        config.update(pos_updates)

    # 止盈止损参数
    if args.stop_loss_pct != 0.05:
        config["stop_loss_pct"] = args.stop_loss_pct
    if args.take_profit_pct != 0.20:
        config["take_profit_pct"] = args.take_profit_pct

    # 执行管道
    output_dir = Path(args.output)
    try:
        report, output_path = run_full_pipeline(config, output_dir)
        if not args.quiet:
            print(f"✅ 交易日检测: {config.get('report_date', 'N/A')}")
            # 交易日备注
            date_note = config.get("_warnings", "")
            if any("交易日" in w for w in (config.get("_warnings") or [])):
                pass  # handled in report
            print(f"✅ 报告已生成: {output_path}")
            print(f"   文件大小: {output_path.stat().st_size} bytes")
            # 输出操作建议摘要
            for line in report.split("\n"):
                if line.startswith("- 建议: **"):
                    print(f"   {line.strip()}")
                    break
        else:
            print(str(output_path))
    except Exception as e:
        print(f"❌ 管道执行失败: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
