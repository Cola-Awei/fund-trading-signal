# 数据源路由

数据获取分三级优先级：**API skill（首选）→ 结构化页面 → 通用网页抓取（降级）**。

## 核心原则

1. **API 优先**：优先使用 `westock-data` 和 `neodata-financial-search` 两个 skill，它们返回结构化数据，比网页抓取稳定可靠
2. **单一数据源**：同一指标只用一种来源，避免口径不一致
3. **降级有标记**：API 不可用时降级到网页抓取，并在报告中注明来源
4. **缺数据不打肿脸**：拿不到的数据标注"待补充"，不伪造

---

## 数据获取路由表

### 场内基金（ETF / LOF / REITs）

| 数据需求 | 首选来源 | 命令示例 | 降级方案 |
|---------|---------|---------|---------|
| 实时行情 | `westock-data quote` | `westock-data quote sh510300` | 东方财富行情页 |
| K 线（日线） | `westock-data kline` | `westock-data kline sh510300 --period day --limit 30` | 新浪历史行情 |
| 资金流向 | `westock-data asfund` | `westock-data asfund sh510300 --start 2026-05-12 --end 2026-05-25` | 东方财富资金流 |
| ETF 净值 | `westock-data etf-nav` | `westock-data etf-nav sh510300 --start 2026-04-25 --end 2026-05-25` | 天天基金净值页 |
| ETF 详情 | `westock-data etf` | `westock-data etf sh510300` | — |
| 公告/新闻 | `neodata-financial-search` | 查询"510300 近期公告"（data_type=doc） | 交易所/管理人官网 |
| 机构研报 | `neodata-financial-search` | 查询"510300 最新研报" | — |
| 跟踪指数行情 | `westock-data quote` | `westock-data quote <指数代码>` | — |
| 同类对比 | `neodata-financial-search` | 查询"同类 ETF 近30天表现" | 手动查多个标的 |

### 场外基金

| 数据需求 | 首选来源 | 命令示例 | 降级方案 |
|---------|---------|---------|---------|
| 净值历史 | `neodata-financial-search` | 查询"025857 近30天净值走势"（data_type=api） | 天天基金净值页 |
| 基金基本信息 | `neodata-financial-search` | 查询"025857 基金详情"（product_info） | 管理人官网 |
| 同类排名 | `neodata-financial-search` | 查询"025857 同类排名" | 天天基金排名 |
| 公告/新闻 | `neodata-financial-search` | 查询"025857 近期公告"（data_type=doc） | 管理人官网 |
| 比较基准（指数） | `westock-data quote` | `westock-data quote <指数代码>` | — |
| 基金经理 | `neodata-financial-search` | 查询"025857 基金经理"（manager_info） | 管理人官网 |

### 比较对象（指数/同类）

| 数据需求 | 首选来源 | 命令示例 |
|---------|---------|---------|
| 指数行情 | `westock-data quote` | `westock-data quote sh000001` |
| 指数 K 线 | `westock-data kline` | `westock-data kline sh000001 --period day --limit 30` |
| 同类基金对比 | `neodata-financial-search` | 查询"同类基金近30天平均收益" |

---

## westock-data 数据提取要点

### 从 K 线输出提取结构化数据

`westock-data kline` 返回 Markdown 表格，列结构：
```
| 日期 | 开盘 | 收盘 | 最高 | 最低 | 成交量 | 成交额 | 涨跌幅 | 换手率 |
```

提取后构造为 `normalize.py` 可接受的 kline_series 格式：
```json
[
  {"date": "2026-05-19", "open": 4.12, "close": 4.18, "high": 4.20, "low": 4.10, "volume": 123456789},
  ...
]
```

### 从资金流输出提取结构化数据

`westock-data asfund` 返回表格含主力净流入等字段，提取后构造：
```json
[
  {"date": "2026-05-19", "net_flow": 0.52},
  ...
]
```

### 从 quote 输出提取价格

`westock-data quote` 返回最新价、涨跌幅、PE/PB 等，提取 `latest` 和 `change_pct` 字段。

---

## neodata-financial-search 数据提取要点

### API 模式（data_type=api）

返回结构化 `apiRecall`，type 为 `basic_info` 的内容含行情、财务数据（文本格式，需解析）。

示例查询策略：
```bash
# 获取基金净值 + 基本信息
python3 scripts/query.py --query "025857 近30天净值 最新净值 涨跌幅" --data-type api

# 获取公告和新闻
python3 scripts/query.py --query "025857 近期公告 重要新闻 2026年5月" --data-type doc
```

### 文档模式（data_type=doc）

返回 `docData.docRecall[].docList[]`，含 `title`、`publishTime`、`source`、`content`。
用于填充事件面数据，需判断每条文档的方向（positive/negative/neutral）。

---

## 数据管道完整工作流

```
用户输入基金代码
    │
    ├─→ 1. 查询 neodata-financial-search（获取基本信息 + 事件）
    │       python3 scripts/query.py --query "<代码> 基金净值 近期公告"
    │
    ├─→ 2a. 场内基金 → westock-data kline（获取K线 + VWAP计算基础）
    │       westock-data kline <code> --period day --limit 30
    │   → 2b. westock-data asfund（获取资金流）
    │       westock-data asfund <code> --start <30天前> --end <今天>
    │
    ├─→ 2c. 场外基金 → neodata（获取净值序列）
    │       用 neodata api 模式拉取净值数据
    │
    ├─→ 3. 获取比较对象（跟踪指数）
    │       westock-data quote <指数代码>
    │       westock-data kline <指数代码> --period day --limit 30
    │
    ├─→ 4. 数据归一化
    │       python scripts/normalize.py --config input.json --output normalized.json
    │
    └─→ 5. 生成报告
            python scripts/build_report.py normalized.json --output reports/<日期>.md
```

---

## 快照与审计

无论使用哪种数据源，归一化 JSON 中都应记录：

- `source`：数据来源（如 `westock-data`、`neodata`、`东方财富`）
- `fetch_time`：数据抓取时间（ISO 8601）
- 原始 URL（如适用）

## 冲突处理

同一个指标不同来源不一致时：

1. 优先信任 API skill 返回的数据（westock / neodata）
2. 其次是交易所或管理人官网一手数据
3. 门户网站仅做交叉验证
4. 在报告中写出冲突
5. 冲突未排除前，不给出过于确定的建议

## 网页抓取（仅降级时使用）

当 API skill 不可用或返回空时，降级到网页抓取：

- 公告：交易所披露页 > 基金管理人官网 > 巨潮 > 门户聚合
- 行情/净值：交易所行情页 > 大型财经门户 > 其他门户

网页抓取纪律：
- 页面是 JS 渲染时，优先找底层 XHR/fetch 请求
- 不要在没确认底层请求之前写脆弱的选择器
- 保存原始快照或响应用于审计
