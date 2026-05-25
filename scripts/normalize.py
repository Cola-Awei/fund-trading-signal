#!/usr/bin/env python3
"""
数据标准化管道 (Data Normalization Pipeline)

将 westock-data / neodata-financial-search 的原始数据
转换为 build_report.py 所需的归一化 JSON。

输入模式：
  1. JSON 配置文件模式（推荐）：
     python normalize.py --config input.json --output normalized.json

  2. 交互模式（逐步填入字段）：
     python normalize.py --code 025857 --name "华夏中证电网ETF联接C" \\
       --nav-json nav_data.json --events-json events.json \\
       --comparison-return 3.38 --comparison-name "中证电网指数" \\
       --output normalized.json

  3. 作为 Python 模块导入：
     from normalize import Normalizer
     n = Normalizer("025857", "华夏中证电网ETF联接C")
     n.feed_nav_series([...])
     n.feed_comparison(3.38, "中证电网指数")
     result = n.to_dict()

工作流：
  基金代码 → westock-data/neodata 查询 → normalize.py → 归一化 JSON → build_report.py
"""

import json
import sys
import argparse
from datetime import datetime, timedelta
from typing import Any, Optional

# ============================================================
# 基金代码分类
# ============================================================

def classify_fund(code: str) -> tuple[str, Optional[str]]:
    """按代码前缀分类，返回 (类型, 市场)"""
    import re
    if not re.fullmatch(r"\d{6}", code):
        return "unknown", None
    # 沪市 ETF
    if code.startswith(("51", "56", "58")):
        return "etf", "sh"
    # 深市 ETF
    if code.startswith("159"):
        return "etf", "sz"
    # 深市 LOF
    if code.startswith(tuple(f"16{d}" for d in "123456789")):
        return "lof", "sz"
    if code.startswith(tuple(f"15{d}" for d in "012345678")):
        return "lof", "sz"
    if code.startswith(("16", "18")):
        return "lof", "sz"
    # 沪市封闭式
    if code.startswith("50"):
        return "listed-fund", "sh"
    return "otc-fund", None


# ============================================================
# 归一化引擎
# ============================================================

class Normalizer:
    """将原始市场数据归一化为 build_report.py 所需的格式"""

    def __init__(self, fund_code: str, fund_name: str = ""):
        self.fund_code = fund_code
        self.fund_name = fund_name
        self.fund_type, self.market = classify_fund(fund_code)
        self.is_listed = self.fund_type in ("etf", "lof")
        self.warnings: list[str] = []

        # 归一化结果模板
        self.result: dict[str, Any] = {
            "fund_code": fund_code,
            "fund_name": fund_name,
            "fund_type": self.fund_type,
            "market": self.market,
            "manager": "",
            "benchmark": "",
            "report_date": datetime.now().strftime("%Y-%m-%d"),

            # 近30天趋势
            "trend_30d": {
                "start_nav": None,
                "end_nav": None,
                "return_pct": None,
                "source": "",
                "fetch_time": "",
            },

            # 最近5日结构
            "kline_5d": {
                "positive_days": None,
                "negative_days": None,
                "latest_signal": "",
                "nav_series": [],
                "kline_series": [],
            },

            # 20日VWAP（仅场内）
            "vwap_20d": {
                "vwap": None,
                "last_close": None,
                "deviation_pct": None,
                "source": "",
                "fetch_time": "",
            },

            # 资金流（仅场内）
            "money_flow": {
                "period": "5d",
                "cumulative_5d": None,
                "positive_days": None,
                "negative_days": None,
                "daily": [],
                "source": "",
                "fetch_time": "",
            },

            # 事件面
            "events": [],

            # 比较对象
            "comparison": {
                "name": "",
                "return_pct": None,
                "source": "",
                "fetch_time": "",
            },

            # 风险标记
            "risk_flags": [],

            # 持仓参数（可选）
            "cost_basis": None,
            "position_weight": None,
            "portfolio_total": None,
            "stop_loss_pct": 0.05,
        }

    # ---------- 数据填入方法 ----------

    def feed_profile(self, manager: str = "", benchmark: str = ""):
        """填入基金基本信息"""
        if manager:
            self.result["manager"] = manager
        if benchmark:
            self.result["benchmark"] = benchmark

    def feed_nav_series(self, nav_series: list[dict]):
        """
        填入净值序列（场外基金主要数据源）

        nav_series 每项格式：
          {"date": "2026-05-19", "nav": 1.4036}
          或 {"date": "2026-05-19", "nav": 1.4036, "change_pct": 0.12}

        自动计算：涨跌天数、趋势涨跌幅
        """
        if not nav_series:
            self.warnings.append("净值序列为空")
            return

        # 排序确保日期顺序
        nav_series.sort(key=lambda x: x.get("date", ""))

        # 计算涨跌方向（优先用 change_pct，否则用相邻净值差）
        positive_days = 0
        negative_days = 0
        enriched_series: list[dict] = []

        for i, entry in enumerate(nav_series):
            enriched = dict(entry)
            if "change_pct" not in enriched or enriched["change_pct"] is None:
                if i > 0:
                    prev_nav = nav_series[i - 1].get("nav")
                    curr_nav = entry.get("nav")
                    if prev_nav and curr_nav and prev_nav != 0:
                        enriched["change_pct"] = round(
                            (curr_nav - prev_nav) / prev_nav * 100, 4
                        )
                    else:
                        enriched["change_pct"] = 0.0
                else:
                    enriched["change_pct"] = 0.0

            if enriched["change_pct"] > 0:
                positive_days += 1
            elif enriched["change_pct"] < 0:
                negative_days += 1

            enriched_series.append(enriched)

        # 只保留最近5日给 kline_5d
        recent_5 = enriched_series[-5:]
        recent_pos = sum(1 for e in recent_5 if e["change_pct"] > 0)
        recent_neg = sum(1 for e in recent_5 if e["change_pct"] < 0)

        self.result["kline_5d"]["nav_series"] = recent_5
        self.result["kline_5d"]["positive_days"] = recent_pos
        self.result["kline_5d"]["negative_days"] = recent_neg

        # 趋势：用全部序列的首尾计算
        if len(enriched_series) >= 2:
            start_nav = enriched_series[0]["nav"]
            end_nav = enriched_series[-1]["nav"]
            if start_nav and end_nav and start_nav != 0:
                return_pct = round((end_nav - start_nav) / start_nav * 100, 2)
                self.result["trend_30d"]["start_nav"] = start_nav
                self.result["trend_30d"]["end_nav"] = end_nav
                self.result["trend_30d"]["return_pct"] = return_pct

    def feed_kline_series(self, kline_series: list[dict], period_days: int = 30):
        """
        填入 K 线序列（场内基金数据源）

        kline_series 每项格式（来自 westock-data kline 输出）：
          {"date": "2026-05-19", "open": 4.12, "close": 4.18,
           "high": 4.20, "low": 4.10, "volume": 123456789}

        自动计算：阳/阴线天数、VWAP、趋势涨跌幅
        """
        if not kline_series:
            self.warnings.append("K线序列为空")
            return

        kline_series.sort(key=lambda x: x.get("date", ""))

        # 5日结构
        recent_5 = kline_series[-5:]
        positive = sum(1 for k in recent_5 if k.get("close", 0) >= k.get("open", 0))
        negative = len(recent_5) - positive

        self.result["kline_5d"]["kline_series"] = recent_5
        self.result["kline_5d"]["positive_days"] = positive
        self.result["kline_5d"]["negative_days"] = negative

        # 最新结构信号
        if recent_5:
            last = recent_5[-1]
            is_up = last.get("close", 0) >= last.get("open", 0)
            near_high = last.get("close", 0) >= last.get("high", 0) * 0.97
            near_low = last.get("close", 0) <= last.get("low", 0) * 1.03

            if is_up and near_high:
                self.result["kline_5d"]["latest_signal"] = "强势收阳"
            elif is_up:
                self.result["kline_5d"]["latest_signal"] = "温和收阳"
            elif near_low:
                self.result["kline_5d"]["latest_signal"] = "弱势收阴"
            else:
                self.result["kline_5d"]["latest_signal"] = "收阴"

        # 20日VWAP（仅场内，需要成交量）
        if self.is_listed:
            self._compute_vwap(kline_series[-20:])

        # 趋势涨跌幅
        if len(kline_series) >= 2:
            start_close = kline_series[0].get("close")
            end_close = kline_series[-1].get("close")
            if start_close and end_close and start_close != 0:
                return_pct = round((end_close - start_close) / start_close * 100, 2)
                self.result["trend_30d"]["return_pct"] = return_pct

    def _compute_vwap(self, kline_20: list[dict]):
        """从 K 线计算 20 日 VWAP 及偏离"""
        total_value = 0.0
        total_volume = 0.0
        has_volume = False

        for k in kline_20:
            close = k.get("close", 0)
            volume = k.get("volume", 0)
            if close and volume:
                total_value += close * volume
                total_volume += volume
                has_volume = True

        if has_volume and total_volume > 0:
            vwap = round(total_value / total_volume, 4)
            last_close = kline_20[-1].get("close", 0) if kline_20 else 0
            deviation = (
                round((last_close - vwap) / vwap * 100, 2)
                if vwap and last_close
                else None
            )
            self.result["vwap_20d"]["vwap"] = vwap
            self.result["vwap_20d"]["last_close"] = last_close
            self.result["vwap_20d"]["deviation_pct"] = deviation
        else:
            self.warnings.append("K线数据缺少成交量，无法计算VWAP")

    def feed_money_flow(self, daily_flow: list[dict]):
        """
        填入资金流数据（仅场内基金）

        daily_flow 每项格式：
          {"date": "2026-05-19", "net_flow": 0.52}
          单位：亿元
        """
        if not daily_flow:
            self.warnings.append("资金流数据为空")
            return

        recent = daily_flow[-5:] if len(daily_flow) >= 5 else daily_flow
        pos_days = sum(1 for d in recent if d.get("net_flow", 0) > 0)
        neg_days = sum(1 for d in recent if d.get("net_flow", 0) < 0)
        cumulative = round(sum(d.get("net_flow", 0) for d in recent), 4)

        self.result["money_flow"]["daily"] = recent
        self.result["money_flow"]["positive_days"] = pos_days
        self.result["money_flow"]["negative_days"] = neg_days
        self.result["money_flow"]["cumulative_5d"] = cumulative

    def feed_events(self, events: list[dict]):
        """
        填入事件数据

        每项格式：
          {"time": "2026-05-24 20:30", "title": "...", "source": "...",
           "direction": "positive|negative|neutral|unclear"}
        """
        self.result["events"] = events

    def feed_comparison(self, return_pct: float, name: str = "", source: str = ""):
        """填入比较对象涨跌幅"""
        self.result["comparison"]["return_pct"] = return_pct
        if name:
            self.result["comparison"]["name"] = name
        if source:
            self.result["comparison"]["source"] = source

    def set_position(
        self,
        cost_basis: Optional[float] = None,
        weight: Optional[float] = None,
        portfolio_total: Optional[float] = None,
        stop_loss_pct: Optional[float] = None,
    ):
        """设置持仓参数"""
        if cost_basis is not None:
            self.result["cost_basis"] = cost_basis
        if weight is not None:
            self.result["position_weight"] = weight
        if portfolio_total is not None:
            self.result["portfolio_total"] = portfolio_total
        if stop_loss_pct is not None:
            self.result["stop_loss_pct"] = stop_loss_pct

    # ---------- 验证 ----------

    def validate(self) -> list[str]:
        """验证归一化结果的完整性，返回问题列表"""
        issues = self.warnings.copy()

        # 趋势数据
        if self.result["trend_30d"]["return_pct"] is None:
            issues.append("缺少近30天涨跌幅数据")

        # 结构数据
        pd_5 = self.result["kline_5d"]["positive_days"]
        nd_5 = self.result["kline_5d"]["negative_days"]
        if pd_5 is None and nd_5 is None:
            issues.append("缺少近5日结构数据")

        # 事件面
        if not self.result["events"] and "事件" not in str(issues):
            issues.append("缺少事件面数据（未执行事件检索）")

        # 比较对象（建议有，非强制）
        if self.result["comparison"]["return_pct"] is None:
            issues.append("缺少比较对象涨跌幅（趋势维度将不计入有效维度）")

        # 场内特有
        if self.is_listed:
            if self.result["vwap_20d"]["vwap"] is None:
                issues.append("缺少20日VWAP（场内基金建议补充）")
            if self.result["money_flow"]["cumulative_5d"] is None:
                issues.append("缺少资金流数据（场内基金建议补充）")

        return issues

    # ---------- 输出 ----------

    def to_dict(self) -> dict:
        """返回归一化 dict"""
        return self.result

    def to_json(self, indent: int = 2) -> str:
        """输出归一化 JSON 字符串"""
        return json.dumps(self.result, ensure_ascii=False, indent=indent)

    # ---------- 批量导入 ----------

    @classmethod
    def from_config(cls, config: dict) -> "Normalizer":
        """
        从配置 dict 批量导入所有数据

        配置格式：
        {
          "fund_code": "025857",
          "fund_name": "华夏中证电网ETF联接C",
          "manager": "华夏基金",
          "benchmark": "中证电网指数",
          "nav_series": [...],        // 场外基金净值序列
          "kline_series": [...],       // 场内基金K线序列
          "money_flow_daily": [...],   // 资金流
          "events": [...],            // 事件列表
          "comparison_return": 3.38,
          "comparison_name": "中证电网指数",
          "cost_basis": 1.35,
          "position_weight": 0.15,
          "portfolio_total": 100000,
          "stop_loss_pct": 0.05,
          "report_date": "2026-05-25"
        }
        """
        n = cls(config["fund_code"], config.get("fund_name", ""))

        # 基本信息
        n.feed_profile(
            manager=config.get("manager", ""),
            benchmark=config.get("benchmark", ""),
        )

        # 报告日期覆写
        if "report_date" in config:
            n.result["report_date"] = config["report_date"]

        # K 线或净值序列（互斥：场内用 kline，场外用 nav）
        if config.get("kline_series"):
            n.feed_kline_series(config["kline_series"])
        elif config.get("nav_series"):
            n.feed_nav_series(config["nav_series"])

        # 资金流
        if config.get("money_flow_daily"):
            n.feed_money_flow(config["money_flow_daily"])

        # 事件
        if config.get("events"):
            n.feed_events(config["events"])

        # 比较对象
        if config.get("comparison_return") is not None:
            n.feed_comparison(
                return_pct=config["comparison_return"],
                name=config.get("comparison_name", ""),
                source=config.get("comparison_source", ""),
            )

        # 持仓参数
        pos_args = {}
        for key in ("cost_basis", "position_weight", "portfolio_total", "stop_loss_pct"):
            if key in config:
                pos_args[key] = config[key]
        if pos_args:
            n.set_position(**pos_args)

        return n


# ============================================================
# CLI 入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="基金数据标准化管道 - 将原始数据转换为归一化 JSON"
    )
    parser.add_argument(
        "--config", "-c",
        help="JSON 配置文件路径（推荐模式，包含所有字段）",
    )
    parser.add_argument(
        "--code",
        help="基金代码",
    )
    parser.add_argument(
        "--name", default="",
        help="基金名称",
    )
    parser.add_argument(
        "--nav-json",
        help="净值序列 JSON 文件路径",
    )
    parser.add_argument(
        "--kline-json",
        help="K线序列 JSON 文件路径",
    )
    parser.add_argument(
        "--flow-json",
        help="资金流 JSON 文件路径",
    )
    parser.add_argument(
        "--events-json",
        help="事件 JSON 文件路径",
    )
    parser.add_argument(
        "--comparison-return", type=float,
        help="比较对象近30天涨跌幅 (%)",
    )
    parser.add_argument(
        "--comparison-name", default="",
        help="比较对象名称",
    )
    parser.add_argument(
        "--cost-basis", type=float,
        help="持仓成本",
    )
    parser.add_argument(
        "--position-weight", type=float,
        help="持仓权重 (0-1)",
    )
    parser.add_argument(
        "--stop-loss-pct", type=float, default=0.05,
        help="止损比例 (默认 0.05 = 5%%)",
    )
    parser.add_argument(
        "--output", "-o", default="-",
        help="输出文件路径 (默认 stdout)",
    )
    parser.add_argument(
        "--validate", action="store_true",
        help="仅验证输入，不输出归一化 JSON",
    )

    args = parser.parse_args()

    # 模式 1：JSON 配置文件
    if args.config:
        with open(args.config, "r", encoding="utf-8") as f:
            config = json.load(f)
        normalizer = Normalizer.from_config(config)

    # 模式 2：命令行逐字段
    elif args.code:
        normalizer = Normalizer(args.code, args.name)

        if args.nav_json:
            with open(args.nav_json, "r", encoding="utf-8") as f:
                normalizer.feed_nav_series(json.load(f))
        if args.kline_json:
            with open(args.kline_json, "r", encoding="utf-8") as f:
                normalizer.feed_kline_series(json.load(f))
        if args.flow_json:
            with open(args.flow_json, "r", encoding="utf-8") as f:
                normalizer.feed_money_flow(json.load(f))
        if args.events_json:
            with open(args.events_json, "r", encoding="utf-8") as f:
                normalizer.feed_events(json.load(f))
        if args.comparison_return is not None:
            normalizer.feed_comparison(args.comparison_return, args.comparison_name)

        pos_kwargs = {}
        if args.cost_basis is not None:
            pos_kwargs["cost_basis"] = args.cost_basis
        if args.position_weight is not None:
            pos_kwargs["weight"] = args.position_weight
        if args.stop_loss_pct != 0.05:
            pos_kwargs["stop_loss_pct"] = args.stop_loss_pct
        if pos_kwargs:
            normalizer.set_position(**pos_kwargs)

    else:
        parser.print_help()
        sys.exit(1)

    # 验证
    issues = normalizer.validate()
    if args.validate:
        if issues:
            print("⚠️ 数据完整性问题：")
            for i in issues:
                print(f"  - {i}")
        else:
            print("✅ 数据完整性检查通过")
        sys.exit(0 if not issues else 1)

    # 输出
    if issues:
        normalizer.result["_warnings"] = issues

    output = normalizer.to_json()
    if args.output == "-":
        print(output)
    else:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output)
        print(f"✅ 已输出到 {args.output}")


if __name__ == "__main__":
    main()
