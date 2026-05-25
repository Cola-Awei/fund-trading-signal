# fund-trading-signal

> 通用基金交易信号分析SKILL — 输入任意基金代码，输出五维评分 + 可执行操作建议

[![Python](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**输入一个基金代码，自动识别场外/场内类型，完成技术面 + 事件面量化分析，输出 `加仓 / 持仓 / 减仓 / 止损 / 止盈` 五种操作信号。**

---

## 快速开始

```bash
# 第 1 步：准备你的基金数据（净值、公告、基准指数），填入 input.json
# 第 2 步：一键运行
python scripts/run_pipeline.py --config input.json --output reports/

# 第 3 步：查看结果
cat reports/<基金代码>-<日期>.md
```

**3 秒看懂输出**（任意基金通用格式）：

```
# <基金代码> <基金名称> <日期>

## 近30天走势
- 基金涨跌幅: 3.20%    基准涨跌幅: 4.08%    相对: -0.88%

## 近5个交易日净值节奏
- 节奏: 4涨1跌，最新日上涨

## 操作建议: **持仓**
- 今日维持不动。若下一交易日净值明显转弱，转为减仓评估。
```

---

## 支持哪些基金

| 类型 | 示例代码 | 分析维度 | 数据需求 |
|------|---------|---------|---------|
| 场外基金（联接/LOF） | 025857, 110011, 005827 | 趋势 + 净值节奏 + 事件 | neodata 净值 + 公告 |
| 场内 ETF | 510300, 159915, 588000 | 趋势 + K线 + VWAP + 资金流 + 事件 | westock-data K线/资金流 |

> 代码以 `51`/`56`/`58`/`159` 开头 → 自动识别为场内 ETF，其余 6 位纯数字 → 场外基金。

---

## 工作原理

### 五维评分模型

| 维度 | 范围 | 如何计算 |
|------|------|---------|
| **趋势** (30日) | -2 ~ +2 | 基金区间涨跌幅 vs 跟踪指数 |
| **结构** (5日) | -1 ~ +1 | 场内: K线阳阴比 / 场外: 净值涨跌比 |
| **VWAP 偏离** | -2 ~ +2 | 收盘价相对 20 日均价的偏离（仅场内） |
| **资金流** | -2 ~ +2 | 近 5 日主力净流入方向（仅场内） |
| **事件面** | -2 ~ +1 | 公告/新闻汇总，利好 +1，重大利空 -2 |

### 结论映射

| 总分 | 条件 | 输出 |
|------|------|------|
| ≥4 (场内) / ≥3 (场外) | 无重大利空 | **加仓** |
| 1 ~ 3 | — | **持仓** |
| ≤0 | 有效维度 ≥2 | **减仓** |
| — | 止损触发 + 负面确认 | **止损** |
| — | 止盈触发 + 技术疲态 | **止盈** |

> **防御机制**：有效维度 < 2 时，结论最高只能给"持仓"，宁可保守也不因数据不足误判。

### 风险约束

- **止损**：提供持仓成本则按用户止损线（默认 -5%），否则系统三选二 OR 自动判定
- **止盈**：盈利 ≥20% 且出现技术疲态时建议分批止盈
- **仓位控制**：单基权重 ≤20% 正常操作 / 20-40% 加仓降级 / >40% 仅允许减仓

---

## 项目结构

```
fund-trading-signal/
├── SKILL.md                      # CodeBuddy Skill 定义
├── README.md                     # 本文件
├── scripts/
│   ├── run_pipeline.py           # 🚀 端到端编排（交易日检测 → 归一化 → 报告）
│   ├── normalize.py              # 数据标准化（自动识别场内外、计算 VWAP/趋势）
│   ├── build_report.py           # 五维评分引擎 + Markdown 报告渲染
│   ├── backtest.py               # 回测框架（命中率 / 混淆矩阵）
│   ├── fetch_quote.py            # 行情 URL 路由（仅降级用）
│   ├── fetch_announcements.py    # 公告 URL 路由（仅降级用）
│   └── fetch_news.py             # 新闻 URL 路由（仅降级用）
├── references/
│   ├── decision-rules.md         # 完整决策规则（含所有边界条件）
│   ├── metric-definitions.md     # 指标定义与计算口径
│   ├── source-routing.md         # 数据源优先级（API → 结构化页 → 网页抓取）
│   └── report-template.md        # 输出报告模板规范
├── reports/                      # 输出报告目录
└── sample-*.json                 # 示例输入
```

---

## 使用方式

### 方式一：端到端流水线（推荐）

```bash
# 准备好你的基金数据配置（见下方格式），填入 input.json
python scripts/run_pipeline.py --config input.json --output reports/
```

### 方式二：分步执行（调试用）

```bash
# 数据归一化（代码自动识别场内外类型）
python scripts/normalize.py --config raw_data.json --output normalized.json

# 生成报告
python scripts/build_report.py normalized.json --output report.md
```

### 方式三：在 CodeBuddy等Agent 中通过 Skill 调用

```
"帮我分析 510300 今天的交易信号"
"025857 最近表现怎么样，应该加仓还是减仓"
"用 fund-trading-signal 分析一下 588000"
```

---

## 输入格式

> 只需一个 JSON，填入你的基金数据即可。场外基金无需填写 VWAP 和资金流。

```json
{
  "fund_code": "你的基金代码",
  "fund_name": "你的基金名称",
  "manager": "基金公司",
  "benchmark": "跟踪指数名称",
  "nav_series": [
    {"date": "2026-05-22", "nav": 1.4284, "change_pct": 2.01}
  ],
  "events": [
    {"date": "2026-05-13", "title": "公告标题", "source": "来源", "direction": "neutral"}
  ],
  "comparison_return": 4.08,
  "comparison_name": "跟踪指数名称",

  "cost_basis": null,
  "position_weight": null,
  "stop_loss_pct": 0.05,
  "take_profit_pct": 0.20,
  "report_date": "2026-05-25"
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `fund_code` | ✅ | 6 位基金代码，运行时会自动识别场内外 |
| `fund_name` | ✅ | 基金全称 |
| `nav_series` | ✅(场外) | 最近若干交易日的净值序列 |
| `comparison_return` | ✅ | 基准指数近 30 天涨跌幅 |
| `events` | 建议 | 近期公告/新闻，即使为空也要传 `[]` |
| `cost_basis` | 可选 | 你的持仓成本，用于止损/止盈计算 |
| `position_weight` | 可选 | 此基金在组合中的权重（0~1） |

---

## 能力边界

| 维度 | 状态 | 说明 |
|------|------|------|
| 任意场外基金分析 | ✅ | 趋势 + 净值节奏 + 事件，自动识别 |
| 任意场内 ETF 分析 | ✅ | 完整五维评分 |
| 止损/止盈双机制 | ✅ | 支持用户成本线 + 系统默认 |
| 组合仓位约束 | ✅ | 三档集中度（20% / 40%） |
| 交易日自动检测 | ✅ | 周末 + 2026 节假日自动回退 |
| 回测校准 | ⚠️ | 框架就位，需补充历史数据 |
| 数据自动获取 | ⚠️ | 需在 CodeBuddy 中联动 neodata/westock skill |

---

## 免责声明

本系统仅提供量化分析参考，**不构成任何形式的个人投资建议**。评分模型中的阈值基于经验设定，未经大规模历史数据回测校准。投资者应结合自身风险承受能力独立决策。基金投资有风险，入市需谨慎。

---

## 许可证

MIT License
