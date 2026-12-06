# 日频因子挖掘系统设计方案

版本：v0.1  
日期：2026-12-06  
范围：PersonalTrading  
目标形态：**日线数据、每天更新因子、周/月调仓、自动挖掘**

---

## 0. 摘要

这套系统要做的不是“每天换仓”，而是：

> **日频研究，周/月执行。**

具体是四件事：

1. 每个交易日收盘后，用日线数据更新全市场因子面板；
2. 每周/每月在固定调仓日，用最新因子构建组合，T+1 开盘执行；
3. 自动生成候选因子、自动评估、自动淘汰/晋级，形成“因子动物园”；
4. 全流程可复现、可审计、可回测，最终接入现有选股/回测/模拟盘。

结论：

- **技术可行**。现有 `factor`、`backtest`、`screener`、`strategy` 四块基础都能复用，不需要从零搭。
- **最大风险不是算力，是过拟合和时点错误**。日频数据会把这两个问题放大。
- 建议 **5 周做 MVP**（日频面板 + 模板挖掘 + 周/月组合 + 因子动物园），**9–10 周做完整版**（GP/AI 生成 + API/UI + 监控）。

### 0.1 已确认参数（2026-12-06）

| 项 | 决定 | 影响 |
|---|---|---|
| 股票池 | 全 A | 不剔除北交所/科创板；靠流动性/ST/次新过滤控制可交易性 |
| 主频率 | 月频（20 日） | 周频作为第二组合，不阻塞 MVP |
| 算力 | 每周 2 小时挖掘窗口 | 4,000 候选/周可接受；GP 种群不必压缩到很小 |
| 退市数据 | 没有 | 接受幸存者偏差；所有结果标注 `survivorship_bias=true`，小盘/反转因子打折看 |
| 人工介入 | 不要 | 晋级/退役全自动，靠门槛 + 事件审计；保留配置级 kill switch，不需要人工审批 |

---

## 1. 目标与非目标

### 1.1 目标

| 编号 | 目标 | 验收口径 |
|---|---|---|
| G1 | 日频因子面板 | 每个交易日收盘后，全市场股票 × 生产因子更新完成，覆盖率 ≥ 90% |
| G2 | 自动候选生成 | 每周自动生成 ≥ 1,000 个合法候选表达式，去重后进入评估 |
| G3 | 自动评估与淘汰 | 按统一门槛自动给出 candidate / validated / watch / champion / retired |
| G4 | 周/月组合 | 用晋级因子构建周频（5 日）或月频（20 日）组合，T+1 开盘成交，含成本 |
| G5 | 可复现与审计 | 公式、数据指纹、代码版本、评估指标、状态变更全部留痕 |

### 1.2 非目标

- 不做日内 / 高频 / T+0。
- 不做每天换仓的日频组合（成本与 T+1 不支持）。
- 不做端到端深度学习模型（至少第一阶段不做）。
- 不做无约束公式搜索（必须有算子白名单、复杂度上限、预算上限）。
- 不做自动实盘下单（只做研究、回测、模拟盘）。

---

## 2. 现状与差距

### 2.1 已有基础

| 模块 | 现状 | 可复用点 |
|---|---|---|
| 数据 | 日线 13.45M 根、8,588 标的、2016-11 起；复权、估值、资金、两融、筹码、财务 | 直接作为日频面板底座 |
| 因子库 | `factor/library.py` 40+ 人工因子；Alpha158 / 学术 / GTJA / 基本面导入 | 作为首批生产因子与模板来源 |
| 评估 | `factor/evaluate.py` 的 IC、ICIR、t、分层、样本外、残差 IC | 指标口径可复用，需改执行时点 |
| 服务/接口 | `factor/service.py`、`routers/factors.py`、`scripts/factor.py` | 任务、落库、API 骨架 |
| 回测 | `backtest/engine.py` 次日开盘成交、费用、滑点、涨跌停 | 周/月组合直接复用 |
| 选股 | `screener/snapshot.py` 每日快照；`screener/fields.py` 字段目录 | 加因子字段/视图即可 |
| 策略 | `strategy/generator.py` 因子组合；`lifecycle.py` 状态机 | 因子动物园可借鉴 |

### 2.2 关键差距

| 差距 | 影响 | 优先级 |
|---|---|---|
| 评估是 close-to-close，回测是 next-open | 日频 IC 会系统性高估，1 日前瞻不可执行 | P0 |
| `HORIZONS` 只有 5/10/20/60 | 没有 1/2 日前瞻，T+1 无法精确建模 | P0 |
| 默认只拉在市股票，无退市股 | 幸存者偏差，小盘/反转因子被高估 | P0 |
| 没有因子 DSL / 表达式引擎 | 无法自动生成、去重、控制复杂度 | P1 |
| 没有候选生成器 | 现在的“挖掘”实质是“评估人工因子库” | P1 |
| 没有日频因子宽表 | 每天更新因子没有落点 | P1 |
| 没有因子动物园/生命周期 | 候选、观察、冠军、淘汰无状态 | P1 |
| 多重检验缺失 | 候选一多，t 值 ≥ 3 会批量产假阳性 | P1 |
| 没有因子专用调度 | 日更、周挖、月评审无固定节奏 | P2 |
| 选股/回测字段是静态目录 | 新因子无法自动进入筛选与回测 | P2 |

---

## 3. 总体架构

```text
收盘数据（daily / adj / basic / moneyflow / margin / cyq / fin）
        │
        ▼
[数据质量门]  freshness + 覆盖率 + 复权 + 退市/ST/停牌
        │
        ▼
[日频因子计算]  DSL 编译器 → factor_daily（宽表，只放生产因子）
        │                         │
        │                         └──→ screen_full 视图 → 选股/策略
        ▼
[日频监控]  覆盖率、NaN、分布漂移、IC 衰减、因子相关性
        │
        ▼
[周度挖掘批次]  模板/GP/AI 生成 → 粗评 → 细评 → 组合回测 → FDR → 晋级
        │
        ▼
[因子动物园]  candidate → validated → watch → champion → retired
        │
        ▼
[周/月组合]  5 日 / 20 日调仓 → engine.simulate（T+1、费用、涨跌停）→ 归因/复盘
```

四个原则：

1. **计算与执行分离**：因子每天算，组合只在调仓日动。
2. **候选与生产分离**：候选值不落宽表，只有晋级因子进 `factor_daily`。
3. **评估与组合分离**：IC 好不代表组合好，必须过组合回测。
4. **自动与人工分离**：自动生成/评估/降级；champion 和 retire 保留人工确认。

---

## 4. 关键设计决策

### D1. 日频更新，周/月调仓

- 因子值：每个交易日收盘后更新。
- 信号：周频取每周最后一个交易日收盘；月频取每月最后一个交易日收盘。
- 执行：信号日次一交易日开盘；周频持有 5 个交易日，月频持有 20 个交易日。
- 不做每日调仓：A 股 T+1 + 往返成本约 0.15–0.25%，日频换手的成本无法覆盖。

### D2. 因子用 DSL AST，不用裸 SQL

候选因子必须是**受约束的表达式树**，而不是字符串 SQL。原因：

- 安全：禁止 `eval`、禁止任意 SQL、禁止未来函数；
- 可去重：AST 规范化后哈希；
- 可控制复杂度：节点数、深度、回看窗口；
- 可移植：同一棵树可以编译成 DuckDB SQL（生产）或 NumPy（挖掘）；
- 可解释：可渲染成人读公式，进入因子动物园。

### D3. 宽表只放生产因子

- `factor_daily(trade_date, symbol, m_xxx...)`：只放 `watch/champion` 的生产因子；`validated` 因子在组合回测时按需计算。
- 候选因子在评估时即时计算，不落宽表；指标落 SQLite。
- 理由：候选数量大、生命周期短；宽表列少而稳定，查询快。

### D4. 前瞻收益必须 next-open

- 评估：T 日收盘信号 → T+1 开盘入场 → T+1+h 开盘出场。
- 周/月组合：T 日收盘信号 → T+1 开盘建仓 → 下一调仓日开盘换仓。
- 禁止 close-to-close 作为日频评估口径；它把 T→T+1 的隔夜跳空算进了收益，而实盘买不到。

### D5. 挖掘有预算、有门槛、有淘汰

- 每周候选预算：4,000 个（模板 3,000 + GP 1,000）。
- 分阶段漏斗：4,000 → 400 → 80 → 12 → ≤3 晋级。
- 候选池上限 300；每周淘汰 ≤5。
- 复杂度：节点 ≤ 20，深度 ≤ 5，回看 ≤ 250 日。
- 多重检验：批内 FDR q ≤ 0.10；晋级需过最终 holdout。

### D6. MVP 先窄后宽

MVP 只做：

- 20 个生产因子（现有库里挑）；
- 模板枚举（不做 GP/AI）；
- 周/月纯因子组合；
- 因子动物园 + CLI；
- 日频面板 + 监控。

GP/AI、API/UI、选股器动态字段放到第二阶段。

---

## 5. 数据模型

### 5.1 DuckDB：日频因子宽表

```sql
CREATE TABLE IF NOT EXISTS factor_daily (
    trade_date DATE NOT NULL,
    symbol     VARCHAR NOT NULL,
    -- 生产因子列，按需 ALTER TABLE ADD COLUMN
    -- "m_example" DOUBLE,
    PRIMARY KEY (trade_date, symbol)
);

CREATE TABLE IF NOT EXISTS factor_daily_runs (
    trade_date       DATE PRIMARY KEY,
    computed_at      TIMESTAMP,
    rows             BIGINT,
    coverage         DOUBLE,
    data_fingerprint VARCHAR,
    status           VARCHAR,
    detail           VARCHAR
);
```

说明：

- 列名统一 `m_` 前缀，避免与 `screen_snapshot` 现有字段冲突。
- 新因子晋级时 `ALTER TABLE factor_daily ADD COLUMN`，并回填 5 年。
- `factor_daily_runs` 用于幂等、审计、监控。

### 5.2 SQLite：动物园、指标、任务

```sql
CREATE TABLE IF NOT EXISTS factor_zoo (
    name             TEXT PRIMARY KEY,
    label            TEXT NOT NULL,
    category         TEXT NOT NULL,
    direction        INTEGER NOT NULL,      -- +1 / -1 / 0
    formula_json     TEXT NOT NULL,
    formula_text     TEXT NOT NULL,
    complexity       INTEGER NOT NULL,
    source           TEXT NOT NULL,          -- template|gp|ai|manual|imported
    status           TEXT NOT NULL DEFAULT 'candidate',
    provenance_json  TEXT,
    data_fingerprint TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    promoted_at      TEXT,
    retired_at       TEXT
);

CREATE TABLE IF NOT EXISTS factor_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    factor_name  TEXT NOT NULL,
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    reason       TEXT NOT NULL,
    metrics_json TEXT,
    actor        TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS factor_metrics (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    factor_name   TEXT NOT NULL,
    run_id        INTEGER,
    window        TEXT NOT NULL,             -- is|validation|test|live
    rebalance     INTEGER,
    horizon       INTEGER,
    ic_mean       REAL,
    ic_std        REAL,
    icir          REAL,
    t_nw          REAL,
    positive_ratio REAL,
    monotonicity  REAL,
    spread_pct    REAL,
    turnover      REAL,
    coverage      REAL,
    residual_icir REAL,
    metrics_json  TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mining_jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    batch       TEXT NOT NULL,
    source      TEXT NOT NULL,
    budget      INTEGER NOT NULL,
    seed        INTEGER,
    status      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    stats_json  TEXT
);

CREATE TABLE IF NOT EXISTS mining_candidates (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       INTEGER NOT NULL,
    formula_hash TEXT NOT NULL,
    formula_json TEXT NOT NULL,
    formula_text TEXT NOT NULL,
    stage        TEXT NOT NULL,              -- generated|coarse|fine|portfolio|promoted
    metrics_json TEXT,
    status       TEXT NOT NULL,
    parent_hash  TEXT,
    generation   INTEGER,
    created_at   TEXT NOT NULL,
    UNIQUE(job_id, formula_hash)
);

CREATE TABLE IF NOT EXISTS factor_portfolios (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    factor_name  TEXT NOT NULL,
    rebalance    INTEGER NOT NULL,
    top_n        INTEGER NOT NULL,
    start_date   TEXT,
    end_date     TEXT,
    metrics_json TEXT NOT NULL,
    equity_json  TEXT,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_runs (
    job         TEXT NOT NULL,
    run_key     TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    detail      TEXT,
    PRIMARY KEY (job, run_key)
);

CREATE INDEX IF NOT EXISTS idx_factor_metrics_name
    ON factor_metrics(factor_name, window, created_at);
CREATE INDEX IF NOT EXISTS idx_factor_events_name
    ON factor_events(factor_name, created_at);
CREATE INDEX IF NOT EXISTS idx_mining_candidates_job
    ON mining_candidates(job_id, status);
```

### 5.3 统一选股视图

```sql
CREATE OR REPLACE VIEW screen_full AS
SELECT s.*, f.* EXCLUDE (trade_date, symbol)
FROM screen_snapshot s
LEFT JOIN factor_daily f
       ON f.trade_date = s.trade_date
      AND f.symbol = s.symbol;
```

- 选股器、策略生成器以后统一读 `screen_full`。
- `factor_daily` 没有当天数据时，因子列为 NULL，不阻塞原有字段。
- 新增因子不需要改 `screen_snapshot` 的静态列。

---

## 6. 日频计算管线

### 6.1 时间表

| 时间 | 任务 | 说明 |
|---|---|---|
| 16:00 | 数据同步 | 复用现有 `sync_market.py`，日线/复权/估值/资金/两融/筹码 |
| 17:00 | 数据质量门 | `panel_freshness()`；不新鲜则等待/重试/告警 |
| 17:30 | 因子计算 | `factor_daily.py compute --if-due` |
| 18:00 | 因子监控 | 覆盖率、NaN、分布漂移、IC 衰减 |
| 18:15 | 日报 | 写入现有复盘/通知 |
| 周六 09:00 | 周度挖掘 | `factor_mine.py --batch weekly` |
| 每月首个交易日 08:30 | 月度评审 | 晋级/降级/退役/组合再平衡 |

### 6.2 计算步骤

1. **加载基础面板**：`daily`、`daily_basic`、`moneyflow`、`margin_detail`、`cyq_perf`、`index_daily`、财务（as-of `ann_date`）。
2. **构造派生字段**：`c_adj/o_adj/h_adj/l_adj`、`ret_1/5/20/60`、`vwap = amount / volume`、`log_mv`、行业。
3. **编译生产因子**：从 `factor_zoo` 取 `champion/watch`，DSL → DuckDB SQL；一次扫描算出所有列。
4. **写 `factor_daily`**：`INSERT OR REPLACE`，按 `(trade_date, symbol)` upsert。
5. **写 `factor_daily_runs`**：行数、覆盖率、指纹、耗时。
6. **刷新 `screen_full`**：视图自动可见；如需物化快照，再刷新 `screen_snapshot`。
7. **监控**：覆盖率 < 80%、单日 NaN 激增、因子分布漂移 > 3σ、IC 连续 4 周为负 → 告警。
8. **失败处理**：单因子失败不影响其他因子；任务级失败重试 3 次；DuckDB 写锁冲突则退避。

### 6.3 增量与回填

- 每日只算**最新交易日**；窗口函数需要历史，SQL 内部回看 400 天，不落历史中间值。
- 新因子晋级：一次性回填最近 5 年（约 1,200 个交易日）。
- 修正数据：按 `trade_date` 重算当天，幂等。
- 回填与日更共用同一编译器，避免两套口径。

### 6.4 时点规则

- **价格**：一律 `close * adj_factor` 等复权价；分红是收益，拆股不是暴跌。
- **财务**：按 `ann_date` as-of，绝不用 `end_date`。
- **收盘后数据**：`daily_basic`、`moneyflow`、`cyq_perf`、`stk_factor` 都是收盘后发布；用于 T 日收盘信号、T+1 开盘成交，合法；但**不能**用于 T 日收盘成交。
- **宇宙**：`list_date <= T`；`delist_date IS NULL OR delist_date > T`；排除 ST、停牌、涨停（建仓时）、次新（上市 < 250 日）。
- **ST 历史**：`symbols.name` 只是最新名称，回测里用它会前视；需补 `namechange` 历史，或按日快照存 ST 标记。

---

## 7. 因子 DSL 与评估

### 7.1 表达式语法

```text
expr := number
      | variable
      | unary(expr)
      | binary(expr, expr)
      | ts_op(expr, window)
      | cs_op(expr)
      | where(cond, expr, expr)
```

**变量**（首批）：

```text
open, high, low, close, volume, amount, vwap,
turnover_rate, total_mv, circ_mv, pe_ttm, pb, ps_ttm, dv_ttm,
roe, gross_margin, net_margin, debt_ratio, revenue_yoy, profit_yoy,
mf_net_1d, mf_net_20d, margin_bal, margin_chg_20d, chip_winner
```

**算子**（白名单）：

| 类别 | 算子 |
|---|---|
| 算术 | `add, sub, mul, div_safe, neg, abs, log, sqrt, sign, power` |
| 时序 | `delay, delta, ts_sum, ts_mean, ts_std, ts_min, ts_max, ts_rank, ts_argmax, ts_argmin, ts_corr, ts_cov, decay_linear, ts_skew` |
| 截面 | `cs_rank, cs_zscore, cs_demean, cs_winsor, cs_scale, cs_neutralize(industry/size)` |
| 条件 | `where, gt, lt, ge, le, eq` |

**约束**：

- 深度 ≤ 5；节点 ≤ 20；回看 ≤ 250 日。
- 常数范围 `[0.001, 100]`；`div_safe` 分母加 `1e-9` 或返回 NaN。
- 禁止未来函数：所有时序算子只允许 `t` 及以前。
- 禁止纯价格水平：必须至少含一个时序或截面算子，避免“按股价排序”。
- 禁止对 `industry` 做算术；只能用于 `cs_neutralize`。

### 7.2 AST 示例

公式：

```text
cs_rank(ts_mean(ret_1, 20) / (ts_std(ret_1, 20) + 0.001))
```

AST：

```json
{
  "op": "cs_rank",
  "args": [
    {
      "op": "div_safe",
      "args": [
        {"op": "ts_mean", "args": [{"var": "ret_1"}, 20]},
        {
          "op": "add",
          "args": [
            {"op": "ts_std", "args": [{"var": "ret_1"}, 20]},
            0.001
          ]
        }
      ]
    }
  ]
}
```

规范化：

- 交换律算子（`add/mul`）按子节点哈希排序；
- 常数统一 `round(6)`；
- 生成 canonical JSON → SHA1 → `formula_hash`；
- 渲染 `formula_text` 供人读。

### 7.3 两套后端，一套语义

| 后端 | 用途 | 说明 |
|---|---|---|
| DuckDB SQL | 生产日更 | 一次扫描算多列，利用窗口函数 |
| NumPy/Pandas | 挖掘/回测 | 矩阵化，适合批量候选 |

要求：

- 同一 AST 在两套后端结果一致（`np.allclose`，NaN 对齐）；
- 用 50 个黄金公式做回归测试；
- 任何语义差异以 SQL 为准，修 NumPy 实现。

### 7.4 评估指标

| 指标 | 定义 | 用途 |
|---|---|---|
| IC | 每日截面 Spearman(因子值, 前瞻收益) | 基础预测力 |
| ICIR | mean(IC) / std(IC) | 稳定性 |
| t_NW | Newey-West 调整后的 t | 显著性 |
| 正 IC 占比 | IC > 0 的截面比例 | 方向一致性 |
| 分层单调性 | 五分组收益与组号的 Spearman | 是否只靠一端 |
| 多空价差 | Q5 平均收益 − Q1 平均收益 | 经济幅度 |
| 换手 | 组合单边换手均值 | 成本 |
| 净价差 | 价差 − 换手 × 往返成本 | 可交易性 |
| 覆盖 | 非空样本 / 全市场 | 可投资性 |
| 衰减 | 1/5/10/20 日 IC 曲线 | 信号半衰期 |
| 残差 ICIR | 扣掉市值/换手/动量/行业/冠军因子后的 ICIR | 增量信息 |
| 分年 IC | 每年 IC 及同号比例 | 稳健性 |
| 分组 IC | 行业/市值分组 IC | 结构性偏差 |

### 7.5 next-open 前瞻收益 SQL（示意）

```sql
-- h=5：T 日收盘信号 → T+1 开盘入场 → T+6 开盘出场
WITH px AS (
    SELECT symbol, trade_date,
           open * COALESCE(adj_factor, 1) AS o_adj,
           LEAD(open * COALESCE(adj_factor, 1), 1) OVER w AS entry,
           LEAD(open * COALESCE(adj_factor, 1), 6) OVER w AS exit_px
    FROM daily
    WHERE trade_date BETWEEN DATE '2021-01-01' AND DATE '2026-11-30'
    WINDOW w AS (PARTITION BY symbol ORDER BY trade_date)
)
SELECT symbol, trade_date, exit_px / NULLIF(entry, 0) - 1 AS fwd
FROM px
WHERE trade_date IN (SELECT d FROM bt_dates)
  AND entry IS NOT NULL AND exit_px IS NOT NULL;
```

要点：

- 用 `open * adj_factor`，不用 `close`；
- `LEAD(..., 1)` 是入场，`LEAD(..., 1+h)` 是出场；
- 只对调仓日/评估日取数；
- 1 日前瞻时 h=1，出场是 `LEAD(..., 2)`，满足 T+1。

### 7.6 多重检验

- 批内 FDR：Benjamini-Hochberg，q ≤ 0.10。
- 晋级 Bonferroni：按批内候选数校正，`p < 0.05 / N`。
- 最终 holdout：2024–2026 只用一次；访问写 `factor_events`。
- 组合回测加 Deflated Sharpe（可选），至少报告“试验次数”。

---

## 8. 自动挖掘引擎

### 8.1 候选来源

| 来源 | 做法 | 首批规模 |
|---|---|---|
| 模板枚举 | Alpha158/101/GTJA 算子 × 窗口 × 变换（raw / cs_rank / cs_zscore / 行业中性） | 3,000 |
| 遗传规划 | AST 子树交叉/变异；种群 200，12 代 | 1,000 |
| LLM 假设 | 给因子动物园、近期失效、经济逻辑，让模型写 AST + 假设 + 失效条件 | 10–20 |
| 人工 | 研究员提交 | 不限 |

LLM 只负责“提出假设”，不参与评估、不享受特殊通道；所有候选走同一套门槛。

### 8.2 适应度函数

```text
fitness =
    0.35 * z(IS_ICIR)
  + 0.35 * z(OOS_ICIR)
  + 0.10 * z(monotonicity)
  + 0.10 * z(coverage)
  - 0.15 * complexity_norm
  - 0.15 * turnover_norm
  - 0.20 * max_corr_with_champions
```

硬约束：

- IS/OOS 同号；
- 覆盖 ≥ 60%；
- 有效取值 ≥ 10；
- 回看 ≤ 250 日；
- 与已有因子相关性 ≤ 0.85（超过则去重，不进入下一阶段）。

### 8.3 分阶段漏斗

| 阶段 | 样本 | 评估 | 通过 |
|---|---|---|---|
| S0 生成 | 全量 | 语法/复杂度/去重 | 4,000 |
| S1 粗评 | 月度采样（约 120 个截面） | 20 日 IC、覆盖 | 400 |
| S2 细评 | 日频 1/5/10/20 日 | IC、NW t、分层、衰减 | 80 |
| S3 组合 | 周/月调仓 | 净价差、换手、回撤 | 12 |
| S4 晋级 | 最终 holdout + FDR | 全部门槛 | ≤ 3 |

### 8.4 去重

- AST 哈希完全相同 → 丢弃。
- 参数邻域：同一模板窗口 ±1 → 只保留 ICIR 最高。
- 相关性 > 0.85 → 保留复杂度更低/更可解释的。
- 与冠军相关性 > 0.70 → 不晋级（但可留作观察）。

### 8.5 搜索预算

- 每周 4,000 个候选；单次挖掘 < 2 小时（4 进程）。
- 候选池上限 300；超过则暂停生成，先评审。
- 每周晋级 ≤ 3；退役 ≤ 5。
- LLM token 单独记账，月度预算上限。

### 8.6 挖掘循环伪代码

```text
for batch in weekly_batches:
    zoo = load_zoo(status in {validated, watch, champion})
    candidates = []
    candidates += enumerate_templates(zoo, budget=3000)
    candidates += evolve_gp(zoo, budget=1000, seed=batch.seed)
    candidates += propose_llm(zoo, limit=20)

    candidates = validate_syntax(candidates)       # 白名单/深度/回看
    candidates = dedupe(candidates, zoo)           # AST hash + 相关性 > 0.85

    coarse = evaluate(candidates, sample="monthly", horizon=20)
    fine   = evaluate(top(coarse, 400), sample="daily", horizons=[1,5,10,20])
    ports  = backtest(top(fine, 80), rebalance=[5,20], top_n=30)

    survivors = gate(ports, fdr_q=0.10)
    for factor in survivors[:3]:
        promote(factor, to="validated")

    monitor_and_retire(zoo)                       # 降级/退役
    write_job_stats(batch)
```

### 8.7 反过拟合清单

每个晋级因子必须回答：

1. 经济逻辑是什么？为什么现在还有效？
2. 参数是否稳定（窗口 ±1 是否同号）？
3. 分年/分行业/分市值是否同号？
4. 扣成本后还有没有？
5. 和已有冠军的相关性多少？
6. 失效条件是什么？

答不上来，不晋级。

---

## 9. 因子动物园与晋级

### 9.1 状态机

```text
candidate → validated → watch → champion → retired
     │           │          │
     └─ rejected ┘          └─ 降级回 watch
```

| 状态 | 含义 | 进入条件 |
|---|---|---|
| candidate | 已生成，未评估 | 生成即入 |
| rejected | 评估未过 | 任一硬门槛失败 |
| validated | 统计显著、有增量 | IS/OOS/残差/FDR 全过 |
| watch | 组合观察中 | 周/月组合回测过门槛，观察 ≥ 8 周 |
| champion | 正式配置 | 观察期满 + 组合净超额（自动，无需人工确认） |
| retired | 淘汰 | 连续 3 个月 OOS ICIR < 0.1 → 先降 watch；连续 6 个月不达标或人工确认 → retired |

### 9.2 晋级门槛

| 门槛 | 阈值 |
|---|---|
| 覆盖 | ≥ 60% |
| 有效取值 | ≥ 10 |
| IS ICIR | ≥ 0.30 |
| IS t_NW | ≥ 3.0 |
| 正 IC 占比 | ≥ 55% |
| 分层单调性 | ≥ 0.60 |
| OOS ICIR | ≥ 0.30，且与 IS 同号 |
| 最终 holdout ICIR | ≥ 0.20，同号 |
| 残差 ICIR | ≥ 0.15 |
| 与冠军最大相关 | ≤ 0.70 |
| 分年同号 | ≥ 60% |
| 周/月组合净超额 | > 0（扣成本） |
| FDR q | ≤ 0.10 |

> 注：门槛先按现有 `evaluate.py` 的 0.30/3.0/0.15 体系设定；跑完第一批 1,000 个候选后，用实际分布校准一次，校准记录写入方案附录，避免“拍脑袋阈值”。

### 9.3 事件与审计

每次状态变化写 `factor_events`：

- 谁（`auto:mining` / `auto:monitor` / `manual`）；
- 为什么（规则 + 指标快照）；
- 当时的数据指纹、代码版本、公式哈希。

### 9.4 淘汰

- 自动降级只降到 `watch`，不直接 `retired`。
- 连续 6 个月不达标自动 `retired`；不需要人工确认；每次退役写事件与指标快照。
- 配置级 kill switch 可暂停自动晋级/退役，但默认不启用。
- 退役因子保留公式和指标，便于复盘“为什么失效”。

---

## 10. 周/月组合

### 10.1 信号

- 单因子组合：按因子值排序，取 Top N。
- 复合因子：冠军因子方向调整后做 `cs_zscore`，等权相加；`m_composite` 写入 `factor_daily`。
- 不做样本内权重优化；等权是默认，避免过拟合。

### 10.2 调仓

| 频率 | 信号日 | 执行 | 持有 |
|---|---|---|---|
| 周频 | 每周最后一个交易日收盘 | 次一交易日开盘 | 5 个交易日 |
| 月频 | 每月最后一个交易日收盘 | 次一交易日开盘 | 20 个交易日 |

- 用 `engine.simulate`：次日开盘、费用、滑点、涨跌停、T+1。
- 周频/月频都不做日内止损；止损会引入额外换手，先不做。

### 10.3 组合规则

- Top N：默认 30（20–50 可调）。
- 等权；单票上限 5%；行业上限 30%。
- 过滤：ST、次新（< 250 日）、停牌、涨停、20 日均成交额 < 5,000 万、价格 < 2 元。
- 缓冲：现有持仓排名在 1.5N 以内不卖，降低换手。
- 现金：不加杠杆；未投资现金不计息。

### 10.4 成本与容量

- 佣金万 2.5、印花税万 5（卖出）、过户费、滑点 5bps。
- 组合回测必须扣成本；报告毛/净两套。
- 容量：按 20 日均成交额的 5% 估算单票上限；超过则降权或剔除。

### 10.5 基准与归因

- 基准：沪深 300 / 中证 500 / 中证 1000，按市值风格选。
- 报告：年化超额、信息比率、最大回撤、换手、行业暴露、市值暴露。
- 归因：Brinson 行业/选股；因子贡献分解。

---

## 11. API / CLI / UI

### 11.1 API

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/factors/mine` | 提交挖掘任务，返回 job_id |
| GET | `/api/factors/mine/{job_id}` | 进度、漏斗、Top 候选 |
| GET | `/api/factors/zoo` | 因子动物园，按状态/来源过滤 |
| GET | `/api/factors/{name}` | 元数据、指标、IC 序列、衰减 |
| GET | `/api/factors/{name}/values?date=` | 某日因子值 |
| POST | `/api/factors/{name}/promote` | 人工晋级 |
| POST | `/api/factors/{name}/retire` | 人工退役 |
| POST | `/api/factors/portfolio/backtest` | 周/月组合回测 |
| GET | `/api/factors/monitor` | 日频监控摘要 |

挖掘任务用独立进程执行（避免阻塞 API、避免 DuckDB 写锁冲突）；API 只入队和查询。

提交示例：

```json
POST /api/factors/mine
{
  "batch": "weekly-2026-12-12",
  "source": "templates",
  "budget": 3000,
  "start": "2016-11-22",
  "end": "2026-11-30",
  "rebalance": [5, 20],
  "horizon": 20,
  "universe": "all",
  "seed": 42
}
```

返回：

```json
{"job_id": 17, "status": "queued"}
```

### 11.2 CLI

```bash
# 日更
python scripts/factor_daily.py compute --if-due
python scripts/factor_daily.py monitor
python scripts/factor_daily.py backfill --factor m_xxx --years 5

# 挖掘
python scripts/factor_mine.py --batch weekly --source templates --budget 3000
python scripts/factor_mine.py --batch weekly --source gp --budget 1000
python scripts/factor_mine.py --batch weekly --source ai --limit 20

# 持久队列 worker（API /mine 只入队）
python scripts/factor_worker.py --once
python scripts/factor_worker.py --interval 5

# 动物园
python scripts/factor_zoo.py list --status validated
python scripts/factor_zoo.py promote m_xxx
python scripts/factor_zoo.py retire m_xxx

# 组合
python scripts/factor_backtest.py --factor m_xxx --rebalance 20 --top 30
```

### 11.3 UI（第二阶段）

- 因子动物园表格：状态、IC、ICIR、换手、相关性、最近更新。
- 因子详情：IC 热力图、分层收益、衰减曲线、分年/分行业。
- 挖掘任务：漏斗进度、Top 候选、失败原因。
- 组合：净值、超额、回撤、换手、行业暴露。

第一版可以只做 API + CLI，UI 后置。

---

## 12. 调度与运维

### 12.1 任务编排

```text
16:00 sync_market
17:00 freshness gate
17:30 factor_daily compute
18:00 factor monitor
18:15 daily report
Sat 09:00 factor_mine weekly
Monthly D1 08:30 factor_zoo review
```

- 复用 `panel_freshness()`；不新鲜则等待/重试/告警。
- 任务幂等：`job_runs(job, run_key)`；成功则跳过。
- 锁：`data/.factor.lock`；DuckDB 单写者，避免与同步任务并发。
- 失败：单因子失败不阻断；任务失败重试 3 次；最终告警写日报。

### 12.2 监控

- 日更耗时、行数、覆盖率、NaN 比例。
- 因子分布漂移（均值/标准差/分位 vs 过去 60 日）。
- IC 滚动 4 周均值；连续为负告警。
- 因子相关性矩阵；新因子与冠军相关性。
- 组合回测：净值、超额、回撤、换手。

### 12.3 备份

- `market.duckdb` 与 `personaltrading.db` 每日备份；因子宽表可重算，元数据不可丢。
- 公式、事件、指标定期导出 JSON/Parquet。

---

## 13. 测试与验证

| 测试 | 内容 |
|---|---|
| DSL 单元 | 解析、渲染、复杂度、非法算子、回看超限 |
| 语义一致性 | 50 个黄金公式，SQL vs NumPy 结果一致 |
| 前视测试 | 截断到 T 日，因子值在 T 日不变；未来数据不影响 |
| PIT 测试 | 财务 `ann_date`；股东户数 `ann_date`；ST 历史 |
| 合成面板 | 植入因子必须被找到；纯噪声必须被拒绝 |
| 多重检验 | 1,000 个噪声候选，FDR 后假阳性 ≤ 预期 |
| 执行对齐 | next-open 收益与手工计算一致；T+1 不可当日卖 |
| 组合回测 | 费用、滑点、涨跌停、停牌、缓冲换手 |
| 幂等 | 同一日重复计算不产生重复行/重复任务 |
| 性能 | 5,000 股票 × 1,200 日 × 100 因子 < 10 分钟 |
| API | 任务提交/查询/晋级/退役 |

---

## 14. 实施计划

| 阶段 | 周期 | 交付 | 退出条件 |
|---|---|---|---|
| P0 数据与口径 | 1 周 | 退市股、ST 历史、1/2 日前瞻、next-open 评估 | 20 个因子日频 IC 可复现 |
| P1 DSL + 日频面板 | 2 周 | AST/编译器、`factor_daily`、`screen_full`、20 个生产因子 | 日更 < 20 分钟，覆盖率 > 90% |
| P2 模板挖掘 + 动物园 | 2 周 | 模板生成、漏斗、FDR、zoo、CLI | 每周 1,500 候选，≤3 晋级 |
| P3 GP + AI + API | 2 周 | GP、LLM 假设、任务队列、API、监控 | 每周 4,000 候选，< 2 小时 |
| P4 组合 + 模拟盘 | 2 周 | 周/月组合、复合因子、paper watch | 净超额 > 0，观察 8 周 |
| P5 运营 | 持续 | 月度评审、退役、扩容 | 3 个月 3–5 个 validated |

MVP = P0–P2（约 5 周）；完整版 P0–P4（约 9 周）。  
人力：1 名熟悉 Python/DuckDB 的量化工程师；2 人可压到 6 周。

---

## 15. 风险与对策

| 风险 | 表现 | 对策 |
|---|---|---|
| 过拟合 | 候选越多，OOS 越差 | 嵌套 OOS、FDR、复杂度惩罚、经济逻辑、paper watch |
| 前视 | 财务/股东户数/收盘数据被提前用 | as-of、next-open、截断测试、代码审查 |
| 幸存者偏差 | 小盘/反转因子虚高 | 补退市股、point-in-time 宇宙 |
| 数据质量 | 缺失、异常、口径变化 | freshness、覆盖率、漂移监控、异常值处理 |
| 算力 | 候选太多跑不动 | 两阶段漏斗、缓存、降采样、多进程 |
| 公式爆炸 | 搜索空间失控 | 白名单、深度/节点/回看上限、预算 |
| 运营 | 任务冲突、锁、失败无人管 | 幂等、锁、重试、告警、日报 |
| 经济 | 扣成本后无 alpha | 周/月调仓、成本感知适应度、容量约束 |
| 组织 | 因子动物园膨胀 | 候选池上限、每周晋级/退役配额、月度评审 |

---

## 16. 验收标准

**技术**

- 日更成功率 ≥ 99%，耗时 < 30 分钟。
- 因子覆盖率 ≥ 90%；无前视测试失败。
- 每周 4,000 候选，挖掘 < 2 小时。
- 所有晋级因子有公式、指标、事件、数据指纹。

**研究**

- 3 个月内 ≥ 3 个 validated，≥ 1 个 champion。
- champion 的 OOS ICIR ≥ 0.30，残差 ICIR ≥ 0.15。
- 周/月组合扣成本后年化超额 > 0，信息比率 ≥ 0.5。
- 因子与现有冠军最大相关 ≤ 0.70。

**运营**

- 任务可重跑、可审计、可回滚。
- 因子退役有记录，不静默消失。

---

## 17. 已确认与待确认

**已确认（2026-12-06）**

| 项 | 决定 |
|---|---|
| 股票池 | 全 A |
| 主频率 | 月频 20 日 |
| 算力 | 每周 2 小时挖掘窗口 |
| 退市数据 | 没有；接受幸存者偏差，结果标注 `survivorship_bias=true` |
| 人工介入 | 不要；晋级/退役全自动，保留事件审计与配置级 kill switch |

**待确认**

1. **成本假设**：滑点 5bps 是否足够？小盘股可能需要 10–20bps。
2. **LLM 预算**：AI 生成是否启用？每月 token 上限多少？
3. **样本期**：2016-11 起全样本，还是 2019 起（减少早期小盘壳股影响）？

---

## 18. 代码改造清单（按文件）

| 文件 | 改造 | 阶段 |
|---|---|---|
| `app/factor/evaluate.py` | 增加 `execution="next_open"`、`horizon=1/2`、Newey-West、日频/周频/月频模式；拆出共用指标 | P0 |
| `app/factor/metrics.py`（新） | IC、NW t、分层、单调性、换手、残差等纯函数 | P0 |
| `app/data/datasets.py` / `sync.py` | 补 `namechange`（ST 历史）；退市股无数据，结果标注幸存者偏差 | P0 |
| `app/factor/dsl/`（新） | `ast.py`、`parser.py`、`compiler_sql.py`、`compiler_numpy.py`、`ops.py` | P1 |
| `app/factor/daily.py`（新） | 日更：加载面板、编译、upsert `factor_daily`、写审计 | P1 |
| `app/factor/zoo.py`（新） | 因子 CRUD、状态机、事件、指标落库 | P1 |
| `app/factor/store.py` | 新表 DDL、迁移、索引 | P1 |
| `app/factor/mining/`（新） | `generate.py`、`templates.py`、`gp.py`、`llm.py`、`pipeline.py`、`gates.py` | P2 |
| `app/factor/portfolio.py`（新） | 周/月信号、Top N、缓冲、调用 `engine.simulate`、落 `factor_portfolios` | P2 |
| `app/screener/fields.py` | 动态加载 `factor_daily` 列，合并为字段目录 | P2 |
| `app/screener/query.py` | 查询表从 `screen_snapshot` 切到 `screen_full` | P2 |
| `app/backtest/features.py` | 回测截面 `LEFT JOIN factor_daily`（按需动态列） | P2 |
| `app/strategy/generator.py` | `FACTOR_CUTS` 从动物园冠军读取；`live_quantiles` 读最新因子 | P3 |
| `app/routers/factors.py` | 新增 mine/zoo/portfolio/monitor 端点 | P3 |
| `scripts/factor_daily.py`（新） | `compute/monitor/backfill` | P1 |
| `scripts/factor_mine.py`（新） | `templates/gp/ai` 三种来源 | P2 |
| `scripts/factor_zoo.py`（新） | `list/promote/retire/review` | P2 |
| `scripts/factor_backtest.py`（新） | 单因子/复合因子周月组合回测 | P2 |
| `scripts/daily_chain.py` 或新 `factor_chain.py` | 日更编排；失败不阻断 | P2 |
| `tests/` | DSL、前视、PIT、合成面板、FDR、组合、幂等、性能 | 全程 |

---

## 19. 附：最小可行版本（MVP）清单

- [x] 退市股无数据 → 明确样本限制并标注幸存者偏差；ST 历史已接 `namechange`
- [x] `HORIZONS` 增加 1/2 日；`_build_forward` 支持 next-open
- [ ] DSL：20 个算子、AST、校验、SQL/NumPy 编译器
- [ ] `factor_daily` + `factor_daily_runs`
- [ ] `factor_zoo` + `factor_events` + `factor_metrics`
- [ ] `scripts/factor_daily.py compute/monitor`
- [ ] `scripts/factor_mine.py --source templates`
- [ ] 模板生成 1,500 个/周；漏斗；FDR
- [ ] 周/月纯因子组合回测（复用 `engine.simulate`）
- [ ] `screen_full` 视图
- [ ] 单元测试 + 合成面板测试
- [ ] 日报接入

---

## 20. P0–P4 执行记录（2026-12-06）

### P0：口径与地基

| 改动 | 文件 | 说明 |
|---|---|---|
| 前瞻期 1/2 日 | `app/factor/evaluate.py` | `HORIZONS = (1, 2, 5, 10, 20, 60)` |
| 次日开盘口径 | `app/factor/evaluate.py` | T 收盘信号 → T+1 开盘入 → T+1+h 开盘出；停牌/缺 bar 置空 |
| Newey-West t | `app/factor/evaluate.py` | `lag=max(0, 前瞻−调仓间隔)` |
| ST 历史 | `app/factor/evaluate.py`、`app/data/datasets.py` | `namechange` 数据集；as-of ST 过滤，缺数据回退最新名称 |
| 宇宙标注 | `app/factor/evaluate.py`、`app/factor/service.py` | `survivorship_bias=true`，CLI 警告 |

### P1：DSL + 日频面板

| 模块 | 内容 |
|---|---|
| `app/factor/dsl.py` | AST、解析/渲染、白名单校验、复杂度/回看限制、NumPy 求值（时序/截面/条件算子） |
| `app/factor/panel.py` | `bt_feat` → date×symbol 面板；next-open 前瞻收益 |
| `app/factor/production.py` | 20 个生产因子公式（动量/反转/波动/换手/技术/估值/规模/资金/筹码/PEAD） |
| `app/factor/daily.py` | `factor_daily` 宽表、`factor_daily_runs`、`screen_full` 视图、`compute/monitor/backfill/materialize`（`features.build` 旧路径） |
| `app/factor/daily_sql.py` | 专用窄表 SQL：一次扫描直接产出 20 个生产因子；1 日约 2.3 秒、60 日约 2 秒 |
| `scripts/factor_daily.py` | `compute / backfill / materialize / monitor`；默认走 `daily_sql`，`--legacy` 走旧路径 |
| `app/screener/fields.py`、`query.py` | 20 个生产因子进入选股字段；查询优先走 `screen_full` |

### P2：模板挖掘 + 动物园 + 组合

| 模块 | 内容 |
|---|---|
| `app/factor/metrics.py` | Rank IC、ICIR、Newey-West t、分层、单调性、FDR |
| `app/factor/mining.py` | 模板枚举、月度网格评估、IS/OOS 同号、FDR、自动晋级 |
| `app/factor/zoo.py` | `factor_zoo/events/metrics/mining_jobs/candidates/portfolios/watch` |
| `app/factor/portfolio.py` | 月/周 TopN 等权组合、成本、基准、回撤、换手 |
| `scripts/factor_mine.py`、`factor_zoo.py`、`factor_backtest.py` | 挖掘/动物园/组合 CLI |

### P3：GP + AI + API

| 模块 | 内容 |
|---|---|
| `app/factor/gp.py` | 受约束随机表达式生成；全部过 DSL 校验 |
| `app/factor/ai.py` | LLM 只生成公式假设；无 key 返回空；不绕过门槛 |
| `app/routers/factors.py` | `/zoo`、`/zoo/{name}`、`/promote`、`/watch`、`/review`、`/mine`（持久队列）、`/mine/{id}`、`/portfolio/backtest`、`/monitor` |
| `scripts/factor_worker.py`（新） | 原子 claim / 心跳 / 超时 requeue / `--once` 或常驻 |

### P4：组合观察与自动生命周期

| 模块 | 内容 |
|---|---|
| `app/factor/lifecycle.py` | `validated → watch → champion → retired` 自动流转；事件留痕；`materialize` 晋级后写入日频面板 |
| `portfolio.backtest` | 直接调用 `backtest.engine.simulate`：T+1、涨跌停、停牌、费用、整手；多因子 `composite`；方向调整；ST/流动性/价格过滤 |
| `factor_watch` | 模拟观察表；`review` 自动晋级/降级/退役 |

### 验证

- 全量 `backend/tests`：**631 passed**
- 新增测试：DSL 6、日频面板 2、挖掘/生命周期 6、组合 2；因子相关合计 60+。
- 真实面板 smoke：
  - `factor_daily compute --days 1`：5,578 行、覆盖率 81.7%；
  - `factor_mine --source templates --budget 50`：8 个合格、2 个 validated；
  - `factor_zoo watch`、`factor_backtest`、`lifecycle.review` 均可运行。

### 已知限制（必须知道）

1. **退市股没有数据源**：幸存者偏差无法消除；结果按“偏乐观”解读。
2. **`namechange` 只回填了一小部分**：2026-12-06 实测按 symbol 回填约 10 分钟只写入 49 行 / 24 只，远慢于 5,500 只的需求；已停止。当前 ST 过滤同时使用“最新名称”和“已回填的 as-of 窗口”，未覆盖的股票仍按最新名称判断。
3. **5 年因子回填已完成**：`market.duckdb` 已复制到本地盘 `C:\Users\Administrator\AppData\Local\PTFactor\market.duckdb`；新增 `daily_sql.py` 专用窄表 SQL，21 个 60 日 chunk 共写入 **6,437,810 行 / 1,250 个交易日**，覆盖率 **99.65%**。日更 1 日约 2.3 秒，60 日约 2 秒。`.env` 已指向本地库；需重启后端生效。
4. **组合回测已接 `engine.simulate`**：包含 T+1、涨跌停、停牌、费用、整手；但 `factor_portfolios` 仍是研究落库，不是模拟盘账本。
5. **AI 源已用 `.env` 的 `PERSONALTRADING_DEEPSEEK_API_KEY` 验证**：`settings.deepseek_api_key` 已加载，`ai.generate(limit=1)` 成功生成一条合法公式。
6. **API `/mine` 已是持久队列**：SQLite `mining_jobs` 存 `queued/running/ok/error`、payload、worker、heartbeat；`scripts/factor_worker.py` 原子 claim、心跳、超时 requeue。需要单独常驻 worker 进程（或定时 `--once`），API 重启不丢 queued 任务。

### 20.1 运维执行记录（2026-12-06）

| 项 | 结果 |
|---|---|
| AI key | `.env` 的 `PERSONALTRADING_DEEPSEEK_API_KEY` 已验证；`ai.generate(limit=1)` 成功生成合法公式 |
| 本地行情库 | 5,295 MB → `C:\Users\Administrator\AppData\Local\PTFactor\market.duckdb`，13,502,533 根日线 |
| 日频回填 | 1,250 个交易日 / 6,437,810 行 / 覆盖率 99.65%，已完成 |
| `.env` 切换 | 已添加 `PERSONALTRADING_MARKET_DB_PATH` 指向本地库；**重启后端生效** |
| `namechange` | 按 symbol 回填过慢（10 分钟 49 行/24 只），已停止；当前用“最新名称 + 部分 as-of”双保险 |
| 全量测试 | 631 passed |

---

*本方案以“可证伪、可复现、可淘汰”为第一原则；任何因子，无论 IC 多高，过不了样本外、残差和成本三关，都不进组合。*
