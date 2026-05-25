---
name: fund-trading-signal
description: |
  基金交易信号分析系统。对指定场外/场内基金进行全面分析，输出五维评分（趋势、结构、VWAP偏离、资金流、事件），
  映射为 加仓/持仓/减仓/止损/止盈 五种操作建议，生成标准化 Markdown 报告。
agent_created: true
triggers:
  - 基金分析
  - 交易信号
  - 加仓/减仓/止损/止盈
  - 场外基金净值分析
  - ETF技术分析
  - 仓位评估
  - 基金回测
  - 025857
  - 电网ETF
  - 华夏中证电网ETF
allowed-tools:
  - Read
  - Bash
  - WebFetch
  - Skill(westock-data|neodata-financial-search)
---

# Fund Trading Signal

对指定的场外/场内基金进行全面技术面和事件面分析，输出可执行的交易信号建议。

## 核心能力

| 能力 | 说明 |
|------|------|
| 五维评分 | 趋势(30日) / 结构(5日K线或净值) / VWAP偏离 / 资金流 / 事件面 |
| 结论映射 | 加仓(>=4分) / 持仓(1~3分) / 减仓(<=0分) / 止损 / 止盈 |
| 风险管理 | 止损线 / 止盈线 / 组合仓位集中度约束 |
| 场内/场外差异化 | 场外基金跳过VWAP和资金流维度，最多3个有效维度 |
| 交易日检测 | 周末自动回退 + 2026中国节假日日历 |
| 回测验证 | 基于历史归一化数据的命中率+混淆矩阵分析 |

## 工作流

用户输入基金代码 + 参数(cost_basis/position_weight/stop_loss_pct/take_profit_pct)
  |
  +-- 步骤0: 交易日检测 -> 周末/节假日回退至最近交易日
  |
  +-- 步骤1: 数据采集
  |     +-- 场内基金: westock-data quote/kline/asfund + neodata 公告/研报
  |     +-- 场外基金: neodata 净值序列/公告 + westock-data 指数行情
  |     +-- 数据源路由: API优先 -> 结构化页面 -> 网页抓取(降级)
  |
  +-- 步骤2: 数据归一化
  |     python scripts/normalize.py --config input.json --output normalized.json
  |
  +-- 步骤3: 生成报告
  |     python scripts/build_report.py normalized.json --output reports/<日期>.md
  |
  +-- 步骤4: (可选) 回测验证
        python scripts/backtest.py backtest-data/ --forward 5 --output report.md

### 一键运行

    # 完整流水线(需准备配置JSON)
    python scripts/run_pipeline.py --config input.json --output reports/
    
    # 仅检查交易日
    python scripts/run_pipeline.py --code 025857 --check-date
    
    # 生成数据采集指令(无数据时)
    python scripts/run_pipeline.py --code 025857 --name 华夏中证电网ETF联接C --instruct

## 五维评分模型

每个维度得分范围 **-2 ~ +2**，起始分 0。

### 1. 趋势(30日涨跌幅 vs 比较对象)

| 条件 | 得分 |
|------|------|
| 近30天跑赢比较对象 >=1pct | +2 |
| 近30天为正但优势 <1pct | +1 |
| 近30天为负但同步 | -1 |
| 近30天跑输比较对象 >=1pct | -2 |
| 数据缺失 | 0(不计入有效维度) |

### 2. 近5日结构

- **场内基金**: >=3阳线且最新日确认强势 -> +1; >=3阴线且最新日确认弱势 -> -1
- **场外基金**: >=3净值上涨日且最新日上涨 -> +1; >=3净值下跌日且最新日下跌 -> -1

### 3. 20日VWAP偏离(仅场内)

- 收盘价高于VWAP 1%以上 -> +2; 低于1%以上 -> -2
- 偏离在+/-1%之间 -> +/-1; 等于VWAP -> 0(持平中性)

### 4. 资金流(仅场内)

- 近5日>=3天净流入为正 -> +1; >=3天为负 -> -1
- 额外 +/-1: 累计净流入方向与VWAP偏离方向对齐

### 5. 事件面

- 正向事件 -> +1; 中性/无事件 -> 0; 轻度负面 -> -1; 重大风险公告 -> -2

### 有效维度守卫

**当有效维度 < 2 时，无论总分多少，结论最高只能是持仓。**

## 结论映射

| 总分 | 条件 | 结论 |
|------|------|------|
| >=4 (场内) / >=3 (场外) | 有效维度>=2 且 事件面 > -2 | **加仓** |
| 1~3 | -- | **持仓** |
| <=0 | 有效维度>=2 且 止损未触发 | **减仓** |
| -- | 止损线触发 且(结构/资金流/事件>=1项为负) | **止损** |
| -- | 止盈线触发(盈利>=20%或跑赢>=5pct) 且技术疲态 | **止盈** |

> 场外基金最多 3 个有效维度，总分上限 4。加仓阈值降至 >=3，避免永远无法触发加仓。

## 风险管理

### 止损
- **用户成本止损**(优先): 现价 < cost_basis * (1 - stop_loss_pct), 默认 stop_loss_pct=0.05
- **系统默认止损**: 三选二 OR 触发 — 跑输比较对象 >=3pct / VWAP偏离 >=2%(场内)或净值连跌>=4天(场外) / 事件面为负，满足任意两项即触发

### 止盈
- **用户成本止盈**(优先): 现价 > cost_basis * (1 + take_profit_pct), 默认 take_profit_pct=0.20, 且需末尾连续>=2日下跌确认疲态
- **系统默认止盈**: 跑赢比较对象 >=5pct 且技术疲态, 建议分批而非全部清仓

### 组合仓位约束

| 权重 | 约束 |
|------|------|
| <=20% | 正常操作, 无约束 |
| 20%~40% | 加仓降级为持仓 |
| >40% | 仅允许减仓/止损, 触发高集中度警告 |

## 交易日检测

- 周六/周日 -> 自动回退至上一个周五
- 中国法定节假日(春节、清明、劳动节、端午、中秋国庆、元旦) -> 回退至上一个交易日
- 回退最多10天, 超过则使用上一个周五
- run_pipeline.py --check-date 可单独查询

## 项目文件结构

    fund-trading-signal/
    |-- SKILL.md                      # 本文件
    |-- scripts/
    |   |-- run_pipeline.py           # 端到端编排脚本(3种模式)
    |   |-- normalize.py              # 数据归一化管道
    |   |-- build_report.py           # 五维评分 + 报告生成
    |   |-- backtest.py               # 回测引擎
    |   |-- fetch_quote.py            # 行情数据采集
    |   |-- fetch_announcements.py    # 公告数据采集
    |   +-- fetch_news.py             # 新闻数据采集
    |-- references/
    |   |-- decision-rules.md         # 决策规则详细文档
    |   |-- metric-definitions.md     # 指标定义标准
    |   |-- source-routing.md         # 数据源路由策略
    |   +-- report-template.md        # 报告模板规范
    |-- reports/                      # 生成的报告输出
    |-- sample-input.json             # 输入示例
    +-- sample-clean.json             # 简化配置示例

## 输入 JSON 格式

    {
      fund_code: 025857,
      fund_name: 华夏中证电网ETF联接C,
      fund_type: otc-fund,
      manager: 华夏基金,
      benchmark: 中证电网指数,
      nav_series: [
        {date: 2026-05-19, nav: 1.2345, change_pct: 0.32}
      ],
      comparison_return: 3.38,
      comparison_name: 中证电网指数,
      events: [
        {date: 2026-05-20, title: ..., source: ..., direction: neutral}
      ],
      cost_basis: 1.35,
      position_weight: 0.15,
      portfolio_total: 100000,
      stop_loss_pct: 0.05,
      take_profit_pct: 0.20,
      report_date: 2026-05-25
    }

## 重要约束

1. **数据绝不编造** — 拿不到的数据标注待补充, 不伪造
2. **结论需数字支撑** — 每个判断必须引用前文具体数字
3. **字段来源需标注** — 归一化 JSON 必须记录 source 和 fetch_time
4. **阈值经回测校准** — 当前阈值基于经验设定, 需配合 backtest.py 持续优化
5. **不构成投资建议** — 所有报告末尾必须标注本报告仅供参考, 不构成个人投资建议

---

本报告仅供参考, 不构成个人投资建议.
