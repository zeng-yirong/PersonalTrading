# 实现方案与验收标准

> 目标本身写在 [goat.md](goat.md)——本文件承载**功能设计、实现方案与验收**。
> 编号与 goat.md 的「目标分层」一一对应（0.x / 1.x / 2.x / 3.x），第 4 节对应「质量属性」。
> 验收命令默认在仓库根目录执行，后端跑在 `127.0.0.1:8010`；涉及模型的用例标了 token 预算，跑之前先确认 `.env` 里的 key。

执行顺序与剩余任务见 [todo.md](todo.md)。下列索引区分已存在的入口和待建接口；验收条件不等于已经通过验收。

## 通用约定

- **能跑才算验收**：每条验收都是一个命令、一个端点或一条 pytest 用例，不接受"看起来对"。
- **口径先于结论**：改复权、as-of、单位、百分比，必须同时改测试与 [DESIGN.md](DESIGN.md) 中对应功能的规则说明，并在验收里给出改前 / 改后数字。
- **缺数据显式**：新增数据依赖时，验收必须包含"上游为空时报告里怎么写"。
- **可复现**：涉及排序或并列值的查询，末尾固定 `symbol ASC`；同一输入连跑三次结果一致。**同一数据指纹**下结果必须一致：扫描与回测都记录 `fingerprint`（窗口内整数和摘要），指纹不一致时接口标 `stale=true` 并提示重扫，不许把两个快照的结果放一起比较。
- **门槛预注册**：因子 / 策略 / 技能的晋级门槛写成常量，改动单独提交并写明原因。

## 交易决策链

**前两层的已实现接口**：`POST /api/backtest/run` 接受固定 `fixed`、动态 `market_v1` 至 `market_v5`，以及共享默认 `market_v5_2d`（v5 + 升仓两日确认）。新请求未指定模式或固定上限时使用共享默认值；`GET /api/backtest/meta` 的 `defaults.budget_mode` 和 `budget_profiles` 返回默认值、可选版本及确认天数。`market_v5_2d` 继承 v5 的权重（趋势/宽度/流动性/情绪/风险 25/15/40/10/10）、45/65 分界和硬性否决，取当日与上一实际交易日通过数据和行业检查后的预算较低值（0/50/100%）；缺数据时不新增风险，当日硬关闭不等待确认。回测和自动模拟组合均在调仓信号日用此上限，不增加选股频率；非调仓日保留模拟持仓的个股退出与组合独立约束。手动模拟买入校验成交后的总仓位，卖出不受市场层限制。固定对照另用 `fixed_cap_pct=0..100`。逐期保存 `budget/candidates/unfilled/entry_exposure_pct`，动态模式的 `comparisons` 保留固定 100% 和近似等实际仓位参照。历史记录按原版本复现，不补造快照。

以下是跨模块的**契约**。①② 由回测与模拟持仓共用；③④ 自 2026-12-03 起在「模拟持仓」的五本账里逐日连通，随后模拟执行（旧日不补造意向）。箭头表示决策权限的传递，不要求研究任务串行运行。

| 环节 | 输入 → 输出 | 权限边界 |
|---|---|---|
| ① 市场层：仓位控制 | 截至决策日的大盘、情绪、风格证据 → 是否允许新开/加仓、总仓位上限、理由 | 区分整体风险和风格轮动。风格变化可以改变候选偏好，不必自动减总仓；禁止新增风险不等于强制清掉旧仓。 |
| ② 选股层 | 同日股票范围、可见数据、选股规则 → 有序候选名单及入选依据 | A–F 是这一层生成规则的来源，不是六种仓控或决策方式。零预算时仍可留存候选作对照。 |
| ③ Agent 个股决策 | 候选股及已有持仓、当时可见的研究材料 → 逐股意向、证据与推翻判断的条件 | 对候选可建议买入、观察或放弃；对已有持仓可建议继续持有、减持或退出。落选不等于卖出，意向也不是订单。 |
| ④ 确定性组合构建 | 冻结的个股意向、风险预算、当前持仓、现金及单股/行业上限 → 目标权重、调整差额与受限原因 | 不让模型临场决定权重，不为用满预算而补票。这里是股票级仓位分配，不是 P9 的多子策略资金分配。 |
| 执行（非决策层） | 目标与当前持仓之差 → 本地模拟的成交、未成交原因、实际持仓 | 目标不等于成交；停牌等导致无法降仓时，保留实际敞口并说明，不假设已满足预算。不接实盘券商。 |

**模块分工（设计决定）**：

- **策略与回测 = ① + ②**。输出同一决策日的预算与有序候选；用固定、公开的基线假设（如等权、定期调仓、计入成本）回放并比较固定与动态预算。基线成交与净值只是验证手段，不调用个股 Agent，也不建设账户级目标持仓功能。
- **模拟持仓 = ① + ② + ③ + ④，随后模拟执行**。五本账每天：冻结同一决策日的预算与候选 → 逐股意向 → `allocate()` 确定性分配 → 次日收盘模拟成交。只有 `intent_trial` 的 `*_rank` 臂、建账时的永久静态对照和回测仍走原排名基线，用来回答“加这一层到底有没有用”。不另造一套选股或预算口径。

**验收场景**（1、2 已由单测覆盖；3 仍在积累配对样本）：

1. 市场关闭新增风险时，仍产出候选、允许研究和减持；即使 Agent 建议买入，也不能新开或加仓。另测总仓位上限为零且有旧仓：目标清仓，未成交部分仍记在实际持仓。
2. 输入三只同业买入意向并设置行业上限；目标权重须同时满足总仓、单股、行业和可用资金约束，允许剩余现金。冻结同一份输入重放三次，目标权重与限制原因一致。
3. 用「固定 / 动态仓位」×「原排名 / Agent 否决或重排」四组对照；共享选股规则、历史窗口、成交与成本口径。记录收益、回撤、平均仓位、换手及被否决标的的后续表现。另用相同平均仓位的固定配置对照，区分择时效果和单纯少持股的效果。Agent 只读当时可见材料，保存决策快照供重放。

## 目标 → 实现 → 验收 索引

| 目标 | 主要实现入口 | 验收入口 |
|---|---|---|
| 0.1 全市场面板 | `backend/app/data/store.py`、`sync.py`、`backfill.py`、`datasets.py` | `scripts/sync_market.py status` |
| 0.2 日更可靠性 | `sync_market.py day`、`ops/health.py`、`daily_chain.py` | `scripts/ops.py health` |
| 0.3 数据质量护栏 | `topic/context.py`、`agents/context.py`、`data_gaps` | 主题报告 + 快照对账 |
| 0.4 数据可迁移 | `data/backup.py`、`scripts/backup_panel.py` | `backup_panel.py --dry-run` / 实跑 |
| 0.5 数据版本 | `data/fingerprint.py`、`/api/data/fingerprint` | 指纹两次对比 |
| 0.6 搜索与自选 | `services/symbols.py`、`routers/watchlist.py` | `/api/search`、`/api/watchlist` |
| 1.1 单股研究 | `services/market.py`、`indicators.py`、`fundamentals.py`、`detail.py` | `/api/stocks/{symbol}/detail` |
| 1.2 多智能体推演 | `agents/graph.py`、`nodes.py`、`prompts.py`、`runner.py`、`guards.py` | `scripts/research.py` |
| 1.3 主题研究 | `topic/context.py`、`prompts.py`、`service.py` | `scripts/topic.py` |
| 1.3.1 今日复盘 | `daily/context.py`、`daily/service.py`、`routers/daily.py` | `/api/daily/today`、`/api/daily/context` |
| 1.4 整体研究 | `overall/scan.py`、`overall/prompts.py`、`overall/service.py`、`routers/overall.py` | `/api/research/overall/context`、`/api/research/overall` |
| 2.1 选股器 | `screener/fields.py`、`nl.py`、`snapshot.py` | `scripts/screen.py` |
| 2.2 回测 | `backtest/spec.py`、`features.py`、`engine.py`、`service.py` | `scripts/backtest.py` |
| 2.3 模拟盘 + 复盘 | `paper/service.py`、`paper/review.py`、`fees.py` | `scripts/paper.py` |
| 2.4 统一决策账本 | `ops/ledger.py`、`routers/ops.py` | `scripts/ops.py ledger` / `chain` |
| 2.5 基础置信度 | `agents/runner.py`、`guards.py` | 报告「最终置信度」、决策体检 |
| 2.6 今日推荐 | `picks/service.py`、`picks/agent.py`、`picks/store.py`、`routers/picks.py` | `/api/picks`、`/api/picks/generate`、`/api/picks/history` |
| 2.7 主题侧出手闸门 | `overall/gate.py`、`overall/store.py`、`routers/overall.py` | `/api/research/gate/latest`、`/api/research/gate/check` |
| 3.0 技能加载 | `app/skills/`、`agents/runner.py`、`agents/commentary.py` | `pytest`、`commentary` 接口 |
| 3.0.1 技能进化 | `strategy-compose` 已接入 `scripts/evolve_strategy_compose.py`；待接真实封存历史与获准模型 | 冻结协议 + 配对 bootstrap + 自动晋级／回滚 |
| 3.1 记忆检索 | `agents/memory.py`、`memory_index` / `memory_fts` | `scripts/memory_eval.py` |
| 3.1.1 经验记忆 | `agents/experience.py`、`experiences` / `experience_recalls` 表 | `/api/experiences`、`scripts/experience.py` |
| 3.2 因子挖掘 | `factor/library.py`、`promoted.py`、`evaluate.py`、`service.py` | `scripts/factor.py` |
| 3.2.1 外部因子导入 | `factor/alpha158.py`、`academic.py`、`gtja.py`、`fundamental.py` | `factor.py --source ... --incremental` |
| 3.3 策略自进化 | `strategy/store.py`、待建 `strategy/generator.py` | `/api/strategies` |
| 3.4 策略周期分类 | `strategy/horizon.py`、`backtest/engine.py`（新指标） | `python scripts/preset_backtest.py` |
| 3.5 策略来源 A–F | A：`scripts/seed_manual_batch.py`；B–F 生成器待建 | A：失效条件为空返回 400；B–F 见 §3.5 |

## 0. 数据资产（L0）

### 0.1 全市场面板

**实现**

- `data/store.py` 用 DuckDB 建 `symbols` / `calendar` / `daily` / `daily_basic` / `sync_log`；`daily` 存**未复权** OHLCV + 累计 `adj_factor`，后复权 `close × adj_factor`、前复权再除以最新因子，两种口径在查询层还原。
- `data/datasets.py` 是数据集注册表：接口 → 表、模式（按日 / 按代码 / 按报告期）、单位换算（Tushare 手 → 股、千元 → 元）、`daily=True` 是否进日更、`retry_days` 回补天数。
- `data/sync.py` 编排日历 / 列表 / 快照 / 历史；`data/backfill.py` 负责断点续传（`dataset_progress`）、幂等 upsert、全局限速（默认 180 次/分钟，40203 自动退避）。
- `data/providers/` 按能力选源：Tushare → 新浪 → 东财，token 无效时进程内跳过。

**验收**

- `python scripts/sync_market.py status`：标的 ≥ 5000、日线 ≥ 1300 万、最早日期 ≤ 2016-12-01、最新日期 = 最近交易日，`token_status` 可见。
- 抽 10 只票核对：`close × adj_factor` 与东财 / 同花顺后复权收盘误差 ≤ 0.01 元。
- 单位抽 3 行：`daily.volume` 是股、`amount` 是元，与上游原始值按 ×100 / ×1000 对得上。
- 单日全市场截面查询（约 6500 行）p95 ≤ 300 ms（见第 4 节）。

### 0.2 日更可靠性

**实现**

- 工作日 18:00 跑 `sync_market.py day`，20:30 再跑一次补晚发布数据；`retry_days` 让当日为空的按日数据集自动回补前 1–2 个交易日。
- 交易日历驱动，非交易日直接跳过；日历超过 15 天未更新则拒绝写快照；15:05 前拒绝写日线（除非显式 `--allow-intraday`）。
- `ops/health.py` 覆盖 17 张关键表，输出最新日期、滞后交易日、残缺日。
- 失败可见：任务退出码非 0、`sync_log` 记 failed、体检标红；18:20 三段式在生成复盘前检查面板是否写完。

**验收**

- 连续 5 个交易日：每天 18:00 后 `daily` 最新日期 = 当日，`python scripts/ops.py health` 没有未解释的滞后 / 残缺。
- 非交易日跑 `day` 不写数据、退出码 0。
- 造一次上游失败（错误 token）：退出码非 0，`sync_log` 有 failed 行，health 能看见。
- `margin_detail` 当日为空 → 自动回补前一交易日，不出现"永远差一天"。

### 0.3 数据质量护栏

**实现**

- 快照层做完整性判断：两融按当日标的数对比近期中位数，不完整就回退到上一个完整日并在快照里注明。
- 报告 schema 固定 `data_gaps`，prompt 明令"缺失写缺失"；`topic/service.py` 与 `agents/runner.py` 把它渲染成「数据缺失」而不是 0。
- 北向、申万、涨跌停等滞后块各自带 `as_of`，前端早于面板日打「滞后」标。

**验收**

- 人为把某天 `margin_detail` 删到一半，生成主题报告：`margin` 块跳过该日并写明回退日期，`data_gaps` 出现对应条目。
- `hsgt_top10.net_amount` 近 20 日全空 → `north` 块不出现，`data_gaps` 写明「无法给出北向净流入」。
- 报告里的数字与快照 JSON 逐项对账，0 处不一致（一次性对账脚本）。

### 0.4 数据可迁移

**实现**

- `scripts/backup_panel.py` 把 `market.duckdb`（连同 `.wal`）与 `personaltrading.db` 拷到另一块盘，默认保留最近 5 份，只清理自己命名的 `YYYY-MM-DD_HHMMSS` 目录。
- 拷完回读：表数、`daily` 行数、最新交易日与源一致；SQLite 副本过 `integrity_check`。

**验收**

- `python scripts/backup_panel.py --dry-run` 打印源规模与目标目录，不写文件。
- `python scripts/backup_panel.py --out D:\bk`：结束输出三项校验结果且全部一致（5 GB 量级约 1 分钟）。
- 把副本删掉一行后重新比对 → 校验必须报差异（证明校验真的在比，不是只看"文件存在"）。
- 恢复演练（待做）：停后端 → 放回两个文件 → `sync_market.py status` 与 `ops.py health` 与备份时一致。

### 0.5 数据版本

**实现**

- `data/fingerprint.py` 取 `daily` 最大日期 + 行数 + 各表最新日期，算 12 位 digest；`GET /api/data/fingerprint` 返回。
- 报告头写入 digest（待做）：`runner.build_report` 的 front matter 增加面板指纹，`agent_runs` 加 `data_fingerprint` 列（`init_db()` 用 `PRAGMA table_info` 补列）。

**验收**

- `curl /api/data/fingerprint` 两次一致；手工插入一行测试数据后 digest 变化，删除后恢复。
- 报告头出现面板 digest，与 `agent_runs.data_fingerprint` 一致。
- 同一份面板重跑，报告引用的数字完全一致。

### 0.6 搜索与自选

**实现**

- `services/symbols.py` 统一代码 / 名称 / 拼音匹配（含 ETF 与交易所推断）；`/api/search` 返回带类型的候选。
- 自选落 SQLite `watchlist`；前端右键菜单增删，列表与详情状态同步。
- `watchlist` 增 `added_trade_date` / `added_close` / `added_adj` / `added_source`（`init_db` 用 `PRAGMA` 补列）；加入自选时冻结当时的基准价：实时价优先，取不到用面板收盘价。
- `GET /api/watchlist/metrics`：批量 Sina 行情（一次请求、3 秒超时）+ `daily` 最近 8 根，返回 `price` / `pct_chg` / `pct_5d` / `pct_since_add`；行情取不到时退回面板复权收盘，不返回 500。
- 口径：今日优先用行情的 `pct_chg`（交易所 `pre_close` 已除权），否则用面板复权收盘算；近 5 日与添加后都用 `close × adj_factor`；旧自选在第一次读指标时按 `created_at` 回填一次基准。

**验收**

- 搜 `000001`、`平安银行`、`payh` 命中同一标的；ETF `510050` 可搜可加。
- 加自选后重启后端仍在；删除后列表与详情状态同步。
- 不存在的代码返回空列表，不返回 500。
- 6 根日线 10 → 12.5、添加价 10.5：近 5 日 +25.00%、添加后 +19.05%、今日 +4.17%（单测断言）。
- 行情比面板新一天时，近 5 日窗口向前移一根，价格显示行情价；10 送 10（收盘 10→5、因子 1→2）时三个涨跌幅都是 0，不出现 -50%。
- `curl /api/watchlist/metrics` 在面板就绪时 ≤ 0.5 s；行情不可用时 `quote_source=panel` 且字段可读。

## 1. 研究（L1）

### 1.1 单股研究

**实现**

- `services/market.py` 实时行情与 K 线（新浪优先、东财兜底，5 s / 300 s 缓存）；`services/indicators.py` 算 MA / MACD / RSI / BOLL；`services/fundamentals.py` 财务快照；`services/detail.py` 聚合详情。
- `routers/stocks.py` 暴露 `/quote`、`/chart`、`/fundamentals`、`/detail`、`/intraday`；前端 ECharts 画日 / 周 / 月线与成交量。
- 分时走东财 `trends2`、新浪兜底，结果进 SQLite `intraday_cache`（盘中 60 s、收盘后 12 小时），不写市场面板。

**验收**

- `GET /api/stocks/600519/detail` 在面板已同步时 ≤ 3 s，返回报价 + 120 日 K + 因子 + 财务 + 分时 + 近期推演。
- `GET /api/stocks/600519/chart?period=day&limit=250` 返回 250 根，MA5/10/20/60 前 59 根允许为空、之后无空洞。
- 行情接口失败时页面显示占位（「暂无数据」）而不是白屏或 500。

### 1.2 多智能体推演

**实现**

- LangGraph 编排（`agents/graph.py`）：7 位分析师并行 → 多空 N 轮 → 研究主管 → 交易员 → 三方风控并行 → 风控负责人；每个节点在 `nodes.py` 解析固定 JSON，缺字段追加一轮纠正。
- `agents/llm.py` 是 OpenAI 兼容 DeepSeek 客户端（JSON 模式 + usage 统计）；各角色 completion 预算 1600–3400，推理内容计入 `max_tokens`。
- `agents/runner.py` 流式 yield `stage` / `run_start` / `node_start` / `node_end` / `run_end`；`build_plan` 用收盘价算期望收益、下行与赔率（百分比不由模型算）；`guards.py` 做决策体检；`agents/store.py` 落 `agent_runs` + `agent_messages`。
- 置信度：分析师 `confidence`、多空 `conviction`、研究主管 `confidence`、交易员 `conviction`、风控负责人 `confidence`，统一口径为 0–100 的**把握程度**（不是涨跌概率）；交易员仓位必须与信心自洽（`equity-desk` 规则）。
- **不接入持仓**：深度模式不读取实际账户；风控负责人按空仓（0%）/ 轻仓（1%–30%）/ 重仓（>30%）三种假设输出 `position_advice`，每个状态给动作、目标仓位与一句建议，目标仓位不得超过 `final_position_pct`；推演页不再提供直接建仓按钮。
- **多情景与风险预算**：交易员输出 bear / base / bull 三个 `price_scenarios` 与 `risk_budget_pct`；`build_plan` 用收盘价、止损距与仓位计算 `max_loss_pct`，超过预算写入决策体检；报告与前端决策卡展示。
- **历史 diff**：前端对比同一标的上一轮推演的结论/裁定/仓位/目标价/止损/置信；不做角色级校准统计。
- **技术口径复用**：`agents/context.py` 调 `quick.service.diagnose(persist=False)`，把技术阶段、关键位、T+5/T+20 情景与多周期共振作为所有分析师/辩论/交易员/风控的紧凑输入，避免深度模式与快速模式各算一套。

**验收**

- `python scripts/research.py 600519 --rounds 2`：16–18 次调用、≤ 7 万 tokens、2.5 分钟内完成，报告含结论 / 分析师 / 辩论 / 交易员 / 目标与赔率 / 风控 / 决策体检。
- 报告「结论」的研究主管置信度、「交易员草案」的信心，与 `agent_messages.payload_json` 一致。
- mock 一个角色抛错：记入 `errors`、报告标「运行异常」，整轮仍产出裁定。
- 目标价低于现价、止损高于现价、仓位越界、否决却给仓位 → 出现在「决策体检」；20 条陷阱回归全绿。

**快速模式（技术快诊，1.2 的快速入口）**

- 实现：`quick/context.py` 读本地面板 → `quick/engine.py` 用 MA/MACD/RSI/BOLL、量比、52 周位置、筹码成本做确定性阶段分类、关键位、T+5/T+20 情景概率、多周期共振、量价异动与相对强弱；`quick/service.py` 组装，`quick/store.py` 落 `quick_forecasts` 并按 T+5/T+20 实际收盘写入 `quick_reviews`。
- 路由：`POST /api/quick/{symbol}`、`GET /api/quick/watchlist`、`POST /api/quick/review`、`GET /api/quick/review`。
- 边界：不调用模型；同一份面板 + 同一版本规则必须得到同一张卡；预测只写“情景概率”，不写必涨必跌。
- 验收：`POST /api/quick/600519` 返回阶段、关键位、T+5/T+20 概率；`GET /api/quick/watchlist` 对全部自选逐只返回阶段并按阶段排序；到 T+5/T+20 后 `POST /api/quick/review` 写出实际收益、命中与 Brier。

### 1.3 主题研究

**实现**

- `topic/context.py` 把面板打成快照：`indices` / `breadth` / `turnover` / `limits` / `margin` / `north` / `hot_concepts` / `industries` / `industry_detail` / `sw_l1`，每块带自己的 `as_of`。
- `topic/prompts.py` 固定 schema（标题 / 范围 / 裁定 / 信心 / 摘要 / 关键判断 / 驱动 / 风险 / 观察信号 / 数据缺口 / 三段展开）；`topic/service.py` 校验、渲染 markdown、落 `topic_reports`。
- 每日复盘（`app/daily/`）复用整体研究的确定性扫描，18:20 由三段式自动生成：4 个领域角色 + 风险 + 日报主编，当天缓存；昨日对照由代码追加到最后。

**验收**

- `python scripts/topic.py "白酒行业还能拿吗" --context` 只出快照不调模型，≤ 1 s。
- 生成一次 30–90 s、约 1.2 万 tokens；抽查 20 条判断，每条都能在快照里找到对应数字。
- 缺字段触发一次纠正；两次仍缺 → 400，不落库空壳报告。
- 观察信号带阈值与方向（可次日判定），不出现「关注后续走势」。

### 1.3.1 今日复盘

> 实现状态（2026-11-30）：后端 `app/daily/`、`/api/daily/*`、6 角色、快照/审计/SSE、独立 `DailyReviewPanel`、`daily_chain.py` 已落地；真实日报 #33，330 tests/build 通过。旧版大盘复盘卡片已删除；昨日对照已用 2026-11-30 真实数据完成判定（0/2）。

**定位**

- 独立的**大盘日报产品**，不是「整体研究的快速入口」，也不并入主题页。
- 每个交易日收盘后回答五件事：
  1. 今日总结：今天发生了什么；
  2. 当前大盘 / 情绪 / 风格分别是什么状态；
  3. 板块分析；
  4. 操作建议；
  5. 明日观察。
- **昨日观察对照放最后**，不放在报告开头。
- 前端保留大盘页自己的形态；后端可以复用整体研究的确定性扫描、结构化校验、快照、数字审计、SSE、缓存等工程能力。

**输出结构（固定）**

```json
{
  "as_of": "2026-11-27",
  "today_summary": "3-5 句，总结今日指数、宽度、量能、资金与主要矛盾",
  "market_state": {
    "state": "反弹|反转|震荡|防守",
    "text": "一句话：当前大盘状态与核心理由"
  },
  "sentiment_state": {
    "stage": "冰点|修复|中性|扩散|偏热|亢奋|退潮",
    "text": "一句话：当前情绪阶段与持续性"
  },
  "style_state": {
    "style": "大盘|小盘|价值|成长|红利|低波",
    "text": "一句话：当前主导风格与切换判断"
  },
  "sectors": {
    "leaders": [{"name": "...", "pct": 0, "note": "..."}],
    "laggards": [{"name": "...", "pct": 0, "note": "..."}],
    "rotation": "轮动/抱团/退潮的一句话",
    "diffusion": "引用行业上涨占比",
    "continuity": "昨日强势今天是否延续"
  },
  "action": {
    "position_range": "0-2 成 / 3-5 成 / 5-7 成",
    "buy": ["什么条件下买什么方向"],
    "sell": ["什么条件下减仓/止盈"],
    "avoid": ["今天不要做什么"]
  },
  "watching": [
    {"kind": "prediction|trigger", "metric": "score", "op": ">=|<=", "value": 0, "text": "..."}
  ],
  "yesterday_review": {
    "as_of": "上一交易日",
    "evaluated_as_of": "今天或 null",
    "items": [{"kind": "prediction|trigger|legacy", "signal": "...", "status": "兑现|落空|已触发|未触发|待验证", "actual": 0}],
    "accuracy": {"hits": 0, "total": 0, "rate": null}
  },
  "data_gaps": ["..."]
}
```

- 三块状态**只给状态 + 一句话定性**，第一版不强制给「超配/标配/低配/回避」评级。
- `watching` 约束复用现有规则：至少 2 条 `prediction`、最多 2 条 `trigger`，指标白名单、阈值离今日值有最小步长。
- `yesterday_review` 只对照上一交易日；没有下一交易日或没有可判定信号时写「待验证 / 无可判定信号」。

**后端实现（有界 6 角色）**

- **扫描**：复用 `overall/scan.py` 的确定性扫描；今日复盘只压缩使用其中：
  - 大盘：指数、宽度、成交额、涨跌停、两融；
  - 情绪：情绪分、分位、阶段、5 日变化；
  - 风格：6 类风格；
  - 板块：申万一级强弱、行业上涨占比、连续性。
- **角色**：

| 角色 | 输入 | 输出 |
|---|---|---|
| 大盘状态分析师 | 指数、宽度、成交额、涨跌停、两融 | `market_state.state + text` |
| 情绪阶段分析师 | 情绪序列、涨跌停、封板结构 | `sentiment_state.stage + text` |
| 风格分析师 | 6 类风格切片 | `style_state.style + text` |
| 板块轮动分析师 | 申万一级强弱、扩散、连续性 | `sectors` |
| 反方/风险审查 | 上述四份结论 + 数据缺口 | 只给风险/降级，不新增结论 |
| 日报主编 | 四份结论 + 风险 + 昨日对照 | `today_summary / action / watching / data_gaps` |

- **确定性 finalizer**：校验三状态、板块、action、watching；合并去重；`yesterday_review` 由代码追加到**最后**，模型不能改写。
- **昨日对照**：`daily_review` 只对照上一交易日，`prediction` 进命中率、`trigger` 进触发率；没有下一交易日写「待验证」。
- **校验**：必填字段、三状态枚举、sectors/action 结构、watching 指标/阈值/步长；角色失败可降级，主编失败走规则 fallback。
- **数字审计**：对 `today_summary / market_state.text / sentiment_state.text / style_state.text / sectors / action` 做快照数字匹配；落 `number_audit`。
- **快照**：保存 `snapshot_json` / `snapshot_digest`，与整体研究同构；今日复盘和整体研究可以各自保存，不互相覆盖。
- **缓存**：同 `as_of` + 固定主题命中缓存；`force=true` 才重算。
- **存储**：第一版继续复用 `topic_reports` 的固定主题行，避免历史迁移；新报告把 `state` / `yesterday_review` / `fallback` / `agents` 放 payload。
- **SSE**：新增流式阶段事件，复用单主题/整体研究的进度与取消模式。
- **成本**：约 2–3 万 tokens、2–3 分钟（首次真实日报约 2.2 万）；比整体研究短，但不再是单次调用。

**API**

```text
GET  /api/topics/today            # 兼容旧入口：缓存 + 情绪 + 历史
POST /api/topics/today            # 兼容旧入口：生成/复用
GET  /api/daily/stream            # 新：SSE 生成
GET  /api/daily/reports           # 新：日报历史
GET  /api/daily/reports/{id}      # 新：单份日报
```

- 第一阶段保留 `/api/topics/today`，前端逐步切到 `/api/daily/*`；旧数据仍可读。
- 今日复盘不显示闸门授权，也不做个股操作硬拦截；闸门接入留到后续整体操作。

**前端（研究 → 今日复盘 tab）**

- 作为「研究」页的第三个 tab：`今日复盘 / 主题研究 / 整体研究`，今日复盘默认挂载并选中；不新增左侧一级导航。
- 大盘页保留入口按钮：`打开今日复盘`，直接切到「研究 → 今日复盘」。
- tab 结构：

```text
今日复盘
  [今日总结卡]
  [大盘状态] [情绪状态] [风格状态]
  [板块分析：领涨 / 领跌 / 轮动 / 扩散 / 连续性]
  [操作建议：仓位 / 买入 / 卖出 / 回避]
  [明日观察：prediction / trigger]
  [昨日观察对照]（默认折叠，放最后）
```

- 页面展示角色卡/角色进度（6 个角色），但不照搬整体研究的三情景/13 行表。
- 显示「数字核对 x%」「规则兜底」；不显示「是否值得出手」。
- 生成中显示 SSE 阶段与取消按钮。
- 页面入口：大盘页「打开完整今日复盘」；是否加左侧一级导航后续再定。

**验收**

- `GET /api/daily/reports/{id}` 返回固定结构：`today_summary`、三状态、sectors、action、watching、`yesterday_review` 在最后。
- 报告保存 `agents`：4 个领域角色 + 风险 + 日报主编；每个角色有 status/summary。
- 三状态不出现评级字段；不出现 `gate` / 个股操作建议。
- 同一 `as_of` 连续请求命中缓存；`force=true` 才重新调用模型。
- 角色失败可降级，不产生空壳报告；主编失败返回规则 fallback 且标记 `fallback=true`。
- 数字审计落库并在前端显示；低于阈值标黄。
- 昨日对照只在最后；无下一交易日时显示「待验证」，不把今日预测当成已判定。
- SSE 可显示角色/阶段进度、可取消。
- 独立 tab 可从大盘页进入；未进入时不加载日报重请求。
- 测试覆盖：三状态结构、6 角色、watching 阈值、昨日对照、fallback、缓存、数字审计。

**不做**

- 不把今日复盘做成独立一级导航；它是「研究」的第三个 tab。
- 不照搬整体研究的 13 行总表/三情景；日报只保留自己的五段结构。
- 不显示闸门「是否值得出手」，不做个股侧硬拦截。
- 不做全量新闻/公告解读；数据缺口显式声明。

### 1.4 整体研究


**产品位置**

- 放在「主题」页内，作为二级 tab：`单主题研究 / 整体研究`，不新增一级导航。
- 整体研究只回答**方向与配置**，不推荐具体股票。个股只在主题行里提供「下钻」入口，跳到单主题/个股研究/技术快诊。
- 时间尺度固定为：**1–3 个月为主判断，1–4 周给触发与证伪信号**。

**研究范围（固定为 13 行）**

| 类型 | 数量 | 口径 |
|---|---:|---|
| 大盘 | 1 | 上证/沪深300/创业板等指数、宽度、成交额、涨跌停、两融 |
| 情绪 | 1 | 情绪分数、250 日分位、阶段、5 日变化、封板/连板结构 |
| 风格 | 6 | 大盘、小盘、价值、成长（代理）、红利、低波 |
| 行业 | 5 | 按「5 日资金流相对 20 日常态的偏离」绝对值取前 5 |

不满足准入条件的行业**不补位**，返回少于 5 行并在 `data_gaps` 说明。整体研究不再包含题材行；题材仍只在单主题研究中回答。

**行业 Top 5 口径（申万一级，预注册）**

- 行业口径固定使用申万一级 31 个行业（`sw_daily` 的 `801xxx0.SI`），不再使用 Tushare 细分行业作为展示口径。
- 面板没有申万成分股表，因此先按固定映射 `TUSHARE_TO_SW1` 把 Tushare 细分行业归并到申万一级，再汇总当日个股 `moneyflow.net_mf_amount`：

```text
net_flow_yi(sw1) = sum(当日该申万一级下所有个股 net_mf_amount) / 1e4
flow_shock       = abs(net_flow_yi)
```

- 排序：`flow_shock` 降序；并列按申万一级行业名升序。**流入和流出都按绝对值参与排名**，方向保留在 `net_flow_yi` 的符号里。
- 每个行业输出 `net_flow_yi`、`flow_date`、`flow_shock`，并带 `value_basis=sw_l1_net_flow`；收益/PE/PB/成交额来自 `sw_daily` 申万一级指数，不是成分股中位数。
- 如果 `moneyflow` 最新日期落后于 `daily`，使用最近可用资金流并在 `data_gaps` 明说。

**风格口径（代理指标，必须在报告中声明）**

股票池：`asset_type='stock'`、非 ST、上市 ≥60 个交易日、20 日均额 ≥5000 万。

| 风格 | 分桶 |
|---|---|
| 大盘 | `total_mv` 前 20% |
| 小盘 | `total_mv` 后 20% |
| 价值 | `z(-pe_ttm) + z(-pb) + z(dv_ttm)` 前 20%，要求 pe/pb > 0 |
| 成长（代理） | `z(ret60) + z(pe_ttm)` 前 20%；没有稳定财报增速数据时只叫“成长代理” |
| 红利 | `dv_ttm` 前 20% |
| 低波 | 20 日收益率标准差后 20% |

- 每个风格等权合成日收益，输出 5/20/60 日收益、相对沪深300 超额、上涨占比、资金流、估值中位、20 日最大回撤。
- 风格之间允许重叠，报告必须写“不是互斥分类”；`dv_ttm` 全空时红利/价值降级并写缺口，不造假。

**多智能体实现（有界 6 角色）**

```text
确定性扫描（scan.py）
  → 13 行指标 + 分数 + 评级
  → 闸门引擎（gate.py，纯规则）
  → 四个领域分析师并行（大盘 / 情绪 / 行业 / 风格）
  → 反方/风险审查（只能降级）
  → 配置经理（只能引用 13 个 id，不能改闸门）
  → 确定性 finalizer（合并分数 / 过滤白名单 / 生成三情景）
  → schema 校验 + 数字审计 + 快照冻结 + 落库
```

- **扫描阶段不调用模型**：所有分数、排序、评级由固定公式产生，同一面板重复跑结果一致。
- **四个领域角色只拿自己的切片**：行业角色只拿 5 个行业，风格角色只拿 6 个风格；避免 13 行 × 6 份重复上下文。
- **风险审查只能降级**：`downgrades` 的 `delta` 限制在 -1..-15；不能新增主题、不能升级、不能改闸门。
- **配置经理只做取舍**：输入是 13 行扫描 + 四份角色结论 + 风险意见 + 只读闸门；输出的 `buy/avoid` 必须引用已有 `theme_id`。
- **确定性 finalizer 收口**：分数合并公式、评级阈值、闸门白名单过滤、`buy` 为空/白名单过滤都在代码里完成；模型输出不合约直接丢弃/降级，不把最终排序交给模型。
- **模型不能修改闸门**：闸门先算、只读传入；报告里的 gate 与数据库不一致时以数据库为准。

角色输入输出（固定 schema）：

| 角色 | 输入 | 输出 |
|---|---|---|
| 大盘/择时 | 指数、宽度、成交额、涨跌停、两融、闸门 | 1 行大盘、stance、confidence |
| 情绪/资金 | 情绪序列、宽度、涨跌停 | 1 行情绪、阶段、风险 |
| 行业 | 5 个行业切片 + 指数背景 | 5 行行业评分/买入/回避 |
| 风格 | 6 个风格切片 | 6 行风格评分/切换判断 |
| 反方/风险 | 13 行 + 四份结论 | 只给 downgrade/风险/缺口 |
| 配置经理 | 扫描 + 四份结论 + 风险 + 闸门 | regime、buy/avoid、三情景、watching |

- 报告里的 `buy`/`avoid` 最多各 5 条，必须是 `theme_id` 引用，不能写股票代码/名称。

**输出 schema（固定）**

```json
{
  "as_of": "2026-11-27",
  "regime": {
    "label": "进攻|均衡|防守|冰点",
    "score": 0,
    "summary": "3-5 句，至少 4 个数字",
    "drivers": ["..."],
    "risks": ["..."]
  },
  "themes": [
    {
      "id": "market|sentiment|style:large|industry:白酒",
      "name": "白酒",
      "kind": "market|sentiment|style|industry",
      "stage": "启动|扩散|高潮|退潮|震荡|防御",
      "score": 0,
      "rating": "超配|标配|低配|回避",
      "horizon": "1-4w|1-3m",
      "now": "现在怎样",
      "why": "为什么",
      "entry": "什么条件下才买",
      "avoid": "什么情况下不碰/退出",
      "evidence": [{"claim": "...", "source": "表/字段/日期"}]
    }
  ],
  "buy": [{"theme_id": "industry:白酒", "priority": 1, "conditions": "...", "position_range": "..."}],
  "avoid": [{"theme_id": "industry:...", "reason": "...", "trigger": "..."}],
  "styles": [{"style": "大盘", "rating": "超配", "reason": "..."}],
  "scenarios": {
    "base": {"probability": 50, "path": "...", "triggers": ["..."]},
    "bull": {"probability": 25, "path": "...", "triggers": ["..."]},
    "bear": {"probability": 25, "path": "...", "triggers": ["..."]}
  },
  "watching": [
    {"kind": "prediction|trigger", "metric": "...", "op": ">=|<=", "value": 0, "text": "..."}
  ],
  "data_gaps": ["..."]
}
```

- `themes` 必须恰好包含 1 个 `market`、1 个 `sentiment`、6 个 `style`、最多 5 个 `industry`；缺数据时允许少，但要有 `data_gaps`。整体研究不包含 `concept` 行。
- `watching` 复用单主题的结构化判定格式，指标限定在 `SIGNAL_METRICS`；至少 2 条 `prediction`，最多 2 条 `trigger`。
- 数字审计、快照持久化、SSE、取消、同快照缓存、`snapshot_digest`、`number_audit` 与 1.3 共用同一套实现，不另造一套。

**数据模型**

```sql
overall_reports(
  id INTEGER PRIMARY KEY,
  as_of TEXT NOT NULL,
  model TEXT,
  regime TEXT,
  markdown TEXT,
  report_json TEXT NOT NULL,
  snapshot_json TEXT,
  snapshot_digest TEXT,
  number_audit_json TEXT,
  prompt_tokens INTEGER,
  completion_tokens INTEGER,
  gate_id INTEGER,
  created_at TEXT NOT NULL
)
```

- 保留最近 50 份；`gate_id` 指向 2.7 的 `gate_states`，允许为空（报告失败但扫描/闸门仍成功）。
- 快照、指纹、数字审计与 1.3 同构，便于前端复用快照面板。

**API**

```text
GET  /api/research/overall/context      # 只扫描，不调模型
POST /api/research/overall              # 生成/复用整体报告
GET  /api/research/overall/stream       # SSE：scan → gate → model → validate → save
GET  /api/research/overall/reports
GET  /api/research/overall/reports/{id}
```

**验收**

- `GET /api/research/overall/context` 只出扫描结果、不调模型，≤2 s；fixture 下恰好 13 行（或按缺口少行并列出 `data_gaps`）。
- 行业 Top 5 必须是申万一级名称；`flow_shock` 用 `sw_daily` 成交额可手算复现；连跑三次顺序一致；并列按名称升序。
- 整体研究不返回题材行；题材只在单主题研究中回答。
- `POST /api/research/overall` 约 5–7 万 tokens、3–5 分钟；`themes` 数量、`kind` 分布、`gate` 与确定性闸门完全一致。
- `buy`/`avoid` 中不出现股票代码/名称（fixture 断言）；出现即拒收/纠正。
- 报告保存 `snapshot_json`、`snapshot_digest`；旧报告的快照不被当前面板覆盖。
- 缺字段纠正一次；两次仍缺 → 400，不落空壳报告；数字核对低于阈值标黄。
- 前端「主题 → 整体研究」tab 能显示闸门横幅、13 行总表、4 个领域角色 + 风险 + 配置经理的角色卡、买入/回避、风格、情景、缺口；切回单主题不丢状态。
- 同一主题页下的整体研究与单主题研究各自历史、缓存互不干扰。

**成本与缓存**

- 扫描阶段 0 模型；整体报告 7 次角色调用（5 领域并行 + 风险 + 配置），目标 ≤7 万 tokens、≤5 分钟。
- 同 `as_of` + 同输入摘要命中缓存；「重新生成」强制刷新。
- 模型失败时，闸门（确定性）仍可用；报告失败不阻塞卖出/风控动作。

**不做**

- 不做“所有概念”的全覆盖排名；整体研究不做题材行，题材只在单主题研究中回答。
- 不做个股推荐清单；不做自动下单。
- 不让模型修改闸门状态、阈值或 `buy`/`avoid` 的规则来源。

## 2. 决策与验证（L2）

### 2.1 选股器

**实现**

- `screener/fields.py` 维护 53 字段白名单（含 8 个晋级因子）；`screener/nl.py` 调模型把自然语言翻成 `{filters, sort}`，字段名必须在白名单、运算符限定集合。
- 值一律参数绑定，只有白名单字段名拼进 SQL；`screener/snapshot.py` 把每股一行物化成 `screen_snapshot`（约 6500 行，首次约 0.9 s，同一交易日复用）。
- 辅助数据按各自最近可用日期取，`GET /api/screener/meta` 返回每个数据块的日期。

**验收**

- `python scripts/screen.py --fields` 列出 53 个字段；未知字段返回 400 并附可用字段。
- `python scripts/screen.py "市盈率低于30、ROE大于15%、20日主力净流入为正"` 返回结果 ≤ 2 s。
- `POST /api/screener/run` 传入非白名单字段 → 400，不执行任何 SQL。
- 解析失败给一轮纠正；两次失败 → 400，不跑"猜的"查询。

### 2.2 回测

**实现**

- `backtest/spec.py` 校验参数与默认值；`backtest/features.py` 一次物化所有调仓日截面（MA、涨幅、52 周高点、按 `ann_date` 关联财报、按当日关联资金 / 筹码 / 热度）。
- `backtest/engine.py`：信号在调仓日收盘后算、次日**开盘价**成交、涨停买不到 / 跌停卖不出 / 停牌跳过或顺延、费用走 `app/fees.py`、收益用复权口径、每期等权最多 `top_n` 只。
- `backtest/service.py` 算指标（年化 / 超额 / 回撤 / 胜率 / 仓位 / 空仓期）并直接返回结果，**不落 `backtest_runs`**；`pe_pct_3y` 显式拒绝。

#### 退出规则（可选）

**实现**

- `app/exits.py` 是唯一判定：止损 / 止盈 / 移动止损 / 最长持有，0 = 关闭；回测与模拟盘调用同一个 `Rule`，不再各自实现一套。
- **收盘判定、次日成交**：信号在当日收盘算，按 `fill` 在下一交易日卖出。满足 T+1；不用日线 high/low 猜盘中触价，跳空按实际成交价承担。
- 触发顺序 stop → take → trail → time；调仓日整仓卖出优先，同一天不重复计数。
- `spec.exits` 进 `to_dict()` 与 `/api/backtest/meta`；`metrics.exits` 记四类触发次数，`metrics.exit_rule` 回显参数；持仓带 `exit_reason` 与 `mae_pct` / `mfe_pct`（持有期最大浮亏 / 浮盈），用来说明规则是否 binding。
- 默认全关；`0` 与不传等价，既有基线与历史结果不变。`meta.exits_presets` 与 CLI `--exits` 提供按周期的推荐档：短线不设退出、中线止损 10%、长线移动止损 15%、止盈一律 0（依据见 reports/exits-verify-2026-12-03）。

**验收**

- `python scripts/exit_ab.py --strategy a14-below-book-repair --days 720` 输出五组对照、极值分布与止损后 5/10 日走势。
- 单测：止损在触发日的**次日**成交、触发日仍持有、全 0 时结果与基线逐字段一致、调仓与止损同日只记一次、参数越界或拼错键返回 400。
- 模拟盘沿用同一 `Rule`（档案里的 `stop_loss_pct` / `take_profit_pct` / `max_holding_days`），回测可复现模拟盘的出场。

**验收**

- `python scripts/backtest.py "ROE大于15%、市盈率低于30"` 默认近一年、20 日调仓；5 年 61 期约 7 s。
- 每个信号日先按策略指定的字段排序，并列或未指定排序时按当日总市值从大到小（缺失排最后），仍并列则按股票代码升序，最后截取前 N 只。显式指定市值升序的小盘策略保留原方向。
- 构造"次日一字涨停"样本 → 买入被跳过；"次日跌停" → 卖出顺延；停牌 → 跳过 / 顺延。
- look-ahead、日期边界、复权口径的既有用例全绿。

### 2.3 模拟盘 + 复盘

**实现**

- `paper/service.py` 虚拟账户：按面板收盘价成交、100 股一手、费用走 `app/fees.py`（佣金万 2.5 最低 5 元 + 印花税 0.05% + 过户费 0.001%）；净值由交易重放，停牌沿用上一收盘。
- 退出规则与回测共用 `app/exits.py`：收盘判定、次日成交（T+1）。按周期取 2026-12-03 的量化结论——短线不设个股退出、中线止损 10%、长线移动止损 15%，止盈与最长持有全关；旧档案按「仍是旧默认值」迁移，手工改过的不动。
- 个股侧闸门接入**暂不启用**：当前只做整体研究里的确定性闸门，模拟盘硬拦截留到后续整体接入。
- `paper/review.py`：每条推演冻结 as-of 日收盘价为入场价，算 T+5 / T+20 收益与相对沪深300 超额；看多需上涨、空仓 / 否决需下跌，|收益| < 1% 记中性；`prediction` 与 `trigger` 分开统计。

**验收**

- `python scripts/paper.py buy 600519 --amount 200000` 取整到 100 股，现金与手续费可手算复现。
- `python scripts/paper.py nav` 与逐笔重放结果一致；连跑两次同一条曲线。
- `python scripts/paper.py review` 输出 T+5 / T+20 判定与命中率；|T+20| < 1% 不计入正误。

### 2.4 统一决策账本

**实现**

- `ops/ledger.py` 把 `agent_runs` / `topic_reports` / `paper_trades` 归一成一行（类型 / 时间 / 标题 / 数据日 / 结论 / 仓位或分数 / 复盘 / tokens），只读不造第五份真相；回测不再留档，账本里不会出现回测条目。
- `source_run_id` 从回测 / 主题 / 成交挂回推演；`chain` 展开「推演 → 复盘 → 回测 → 主题 → 成交」；`init_db()` 用 `PRAGMA` 补列，老库免迁移。

**验收**

- `python scripts/ops.py ledger --limit 20` 四类记录都能出现且字段齐全。
- `python scripts/ops.py chain 10` 展开完整链路。
- 带 `--source-run 10` 的回测 / 主题，在 `chain 10` 里能查到。
- `GET /api/ledger/summary` 的计数与各表 `COUNT(*)` 一致。

### 2.5 基础置信度（不做统计校准）

**实现**

- 各角色输出 `confidence` / `conviction`，统一为 0–100 的**把握程度**，不是涨跌概率。
- 报告「结论」增加**最终置信度**：来源优先级 风控负责人 `confidence` → 交易员 `conviction` → 「未给出」（缺省不写 0）。只渲染，不落库。
- `guards.check_proposal` 增「信心 < 50 却给 > 20% 仓位」，命中写进决策体检。

**不做**

- 不新增 `confidence` / `confidence_source` 列，不落库最终值（报告与 `agent_messages` 已可追溯）。
- 不做 10 分档、Brier、常数基线、角色校准接口 `/api/agents/calibration` 与前端分档表；样本与口径都不支持，等以后有样本再议。

**验收**

- `python scripts/research.py 600519` 报告「结论」出现「最终置信度 xx/100（来源：风控负责人 / 交易员）」；模型未给时显示「未给出」。
- pytest：来源优先级与降级、信心-仓位体检各 1 条。

### 2.6 今日推荐

**状态：已实现（含 Agent 逐股甄别）。** 以最近已收盘交易日为信号日，手动生成其下一交易日早盘关注清单（单策略最多 8 只、单行业 4 只、总数 12 只），并展示最近 5 个应生成清单的信号交易日。选股层产出候选后，Agent 层对候选逐股给出买入／观察／放弃；仓位、入场区间与配额仍由固定规则决定。仅供研究参考，不验证推荐效果、不下单、不写模拟持仓。

#### 生成规则

1. 信号日 T 为最近已收盘的交易日，目标日 `for_date` 为 T 后第一个交易日。未收盘时用上一交易日的收盘数据推荐今日早盘，快照不读取晚于 T 的数据；收盘后切换到当日信号。休市日按日历顺延目标。信号日数据或目标日历缺失时明确提示，不拿更早的数据冒充，也不猜目标日期。
2. 观察（`watch`）和正式（`champion`）的选股策略均可参评，不要求超额为正、双窗口完整、成绩在 10 个交易日内或有失效条件。读取截至 T 的最新稳定性批次；只用定义匹配的有效成绩按近一年收益中位数排序取**前 3 名**（2026-12-18 起；此前只取第 1 名）。未评分排在有成绩之后，同分或均未评分按策略 ID；不从旧预设榜单补成绩。仅推荐股票。
3. 用榜单前 3 名策略各自的原筛选和排序跑 T 日快照，每条取靠前的候选后合并去重（同一代码只保留最优先来源），合计取前 `picks_agent_pool`（2026-12-18 起默认 30）只作为候选池；保留原有 ST、新股、流动性及成交过滤。**选股本身不调用模型**，规则可复现。前 3 名都没有命中时才不从其他策略补位。
4. **Agent 逐股甄别（第 ③ 层）**：把候选池的材料（代码、名称、行业、排名、收盘价、策略与周期、命中条件、实际字段值、策略失效条件）按 `picks_agent_batch`（默认 8）分批交给模型，`temperature=0`，只允许输出「买入／观察／放弃」+ 优先级（1–100 整数）+ 理由 + **实际引用的字段名** + 可验证失效条件。引用的字段在材料中不存在或为空的，该股整条作废；同一只出现两次以上按作废处理；不在本批候选里的代码一律忽略。模型只判意向，**不决定仓位、入场价或行业配额**。
5. **组合规则（第 ④ 层）**：买入意向按（优先级，策略名次，代码）排序后套用原配额——每策略最多 8 只、同一行业最多 4 只、最多 12 只、参考仓位 `min(10%, 100% / 实际推荐数)`、入场区间 T 收盘价 ±1.5%。被配额挡下的买入进「观察」并注明原因，不悄悄丢弃。
6. 观察与放弃分桶留档：观察 = 不买入、等条件确认或配额腾出；放弃 = 证据与假设矛盾。允许「全部放弃」，此时清单为空并写明原因，不用观察补位、不从其他策略补位。
7. **降级要显式**：没有 key、开关关闭或模型调用失败时，退回按名次出清单，但每只标「未评估」并在批次里写明原因；`partial`（部分批次失败）时失败那批同样标「未评估」。未评估不等于同意，不会被当成买入依据。降级批次允许再次生成并重问模型；已成功判断且选择未变的清单直接复用，不再调用模型。

#### 持久化、接口与页面

- SQLite 通过 `pick_batches`（含 `agent_json`：模型、状态、token、观察／放弃／未评估名单）与 `daily_picks`（`evidence_json` 内含 `intent`）保存批次、策略库成绩、逐股推荐证据和逐股意向；同一信号日、同一策略、同一成绩且判断成功的非空清单直接复用，榜首策略或成绩变动后手动生成更新当前信号日；历史日不回填。
- 判断结果随批次冻结，页面与 `GET /api/picks?date=` 只读已存记录，**重放不调用模型**，同一份记录每次渲染一致。
- API：`GET /api/picks?date=` 查单日，`POST /api/picks/generate` 生成当前清单，`GET /api/picks/history` 返回当前信号日之前的 5 个信号交易日原始清单；排除当前清单，保留历史空清单和未生成日，不倒推历史。
- 页面突出目标早盘日期，区分信号日与生成状态，并显示「Agent 判断：N 只候选 → 买入/观察/放弃」，未参与时显示原因。股票卡片展示意向徽章、理由、引用字段与失效条件；观察、放弃、未评估各自折叠列出。历史按日折叠并显示意向徽章，入场区间仅为操作参考，不模拟成交或追踪结果。
- 清单生成由模块内手动触发，不接入「今日复盘」或 `daily_chain.py`，不改写上游。系统能力更新仍由模拟持仓、策略研究和主题研究各自承担。

#### 验收

- 策略资格：候选、暂停、淘汰均排除；观察和正式统一排序只取第一，未评分策略仍可参评。策略与行业配额不变，同输入重复生成不重复写入。
- Agent 判断：买入按优先级重排、观察/放弃分桶、无证据字段的条目被判「未评估」、全部放弃返回空清单与原因、配额挡下的买入进观察并注明；重放同一份记录结果一致且不再调用模型。
- 降级：无 key / 开关关闭 / 调用失败时仍按名次出清单，每只标「未评估」并写明原因；降级后再生成会重问模型，成功后覆盖。
- 时点：未收盘用上一交易日数据，收盘后切换信号日，节假日按交易日历顺延目标；不使用晚于信号日的回测成绩，更新策略或成绩不改写历史信号日。
- 页面：区分空清单、未生成和数据未就绪；历史最多显示 5 个信号交易日，不显示推荐效果指标。
- 集成：真实面板验证策略资格和空清单路径；跑后端测试与前端构建；生成路径只在有候选且开关打开时调用模型。

### 2.7 主题侧出手闸门

**定位**

> 当前实现范围：只生成并展示整体研究里的确定性闸门；个股侧硬拦截**暂不启用**。下表是后续整体接入的设计，不是当前已生效行为。

- 闸门是「整体研究（1.4）→ 个股策略操作」之间的**硬前置**：只有主题侧允许，个股策略才能产生新的买入动作。
- 闸门本身是**确定性规则**，不依赖模型。整体研究报告只解释它，不能修改它；模型失败时闸门仍然可用。
- 不阻塞研究、回测、观察、卖出/减仓/止损；只阻塞**新开多头仓位**。
- **闸门只管资格，不管仓位**：输出只有状态与主题白名单，没有 `position_cap_pct`；总仓位上限统一由市场预算（§2.2 / 1.4）决定，最终可买 = `min(预算上限, 策略/组合约束)` 且闸门不是 `closed`。

**状态与语义**

| 状态 | 语义 | 新开多头 | 卖出/减仓 | 研究/回测 |
|---|---|---|---|---|
| `open` | 主题侧通过，可正常进攻 | 允许（仍需逐主题检查） | 允许 | 允许 |
| `selective` | 只允许指定主题/风格 | 仅白名单 | 允许 | 允许 |
| `closed` | 主题侧不通过 | 禁止 | 允许 | 允许 |

- `selective` 必须带 `allowed` 白名单；白名单为空时等同 `closed`。
- `closed` 不是“看空”，只是“不开新仓”；不得阻止止损、减仓、风控退出。
- 闸门过期（`as_of` 不是最新交易日）按 `closed` 处理，并在 API 返回 `stale=true`。

**评分（预注册常量）**

```python
GATE_WEIGHTS = {
    "trend": 0.30,
    "breadth": 0.20,
    "liquidity": 0.15,
    "sentiment": 0.15,
    "risk": 0.20,
}
GATE_SELECTIVE_SCORE = 45
GATE_OPEN_SCORE = 65
```

- `trend`：沪深300 相对 MA20/MA60、20 日收益、5 日收益；
- `breadth`：上涨占比、站上 MA20 比例；
- `liquidity`：成交额 / 20 日均额；
- `sentiment`：情绪分数 250 日分位；
- `risk`：跌停家数、两融 5 日变化、20 日波动；风险越高分越低。
- 每项 0–100，按权重合成 `gate_score`；具体映射写进 `overall/gate.py` 常量与单测，不在报告里临时改。

**硬否决（优先于分数）**

任一命中 → `closed`：

- 沪深300 收盘 < MA20，且全市场站上 MA20 比例 <30%；
- 跌停家数 >50；
- 成交额 / 20 日均额 <0.65；
- 两融余额 5 日变化 < -5%；
- 数据缺失/滞后/`as_of` 不是最新交易日。

**白名单生成**

- 行业：1.4 扫描中的 5 个行业里，`rating` 为超配/标配且 `score >= 60` 的，最多 5 个；
- 风格：1.4 扫描中评分最高的 1 个风格；
- `open` 仍保留白名单：不是“所有板块都能买”，而是“闸门打开 + 该主题自身通过”；但白名单不额外缩到 3/2 个，避免与“只操作前 5”口径冲突。

**数据模型**

```sql
gate_states(
  id INTEGER PRIMARY KEY,
  as_of TEXT NOT NULL,
  status TEXT NOT NULL,             -- open | selective | closed
  score INTEGER NOT NULL,
  allowed_json TEXT NOT NULL,       -- [{kind,key,rating,score}]
  position_cap_pct INTEGER NOT NULL,   -- legacy：固定 0，仓位由市场预算决定
  reasons_json TEXT NOT NULL,       -- 逐项分数/硬否决/缺口
  snapshot_digest TEXT,
  report_id INTEGER,                -- 可为空：模型失败也有闸门
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
)

gate_checks(
  id INTEGER PRIMARY KEY,
  gate_id INTEGER NOT NULL,
  requested_kind TEXT NOT NULL,     -- industry | style | market | unknown
  requested_key TEXT NOT NULL,
  action TEXT NOT NULL,             -- buy | add | sell | reduce
  allowed INTEGER NOT NULL,
  reason TEXT NOT NULL,
  created_at TEXT NOT NULL
)
```

- `gate_states` 每个交易日最多一条“当前闸门”；重算保留历史，最新一条生效。
- `gate_checks` 只追加，用于回答“这笔买入当时为什么被拦/放行”。
- 买入决策（推演、今日推荐、模拟盘）应记录 `gate_id`，便于事后审计。

**API**

```text
GET  /api/research/gate/latest?refresh=true
POST /api/research/gate/check
GET  /api/research/gate/history
```

`POST /check` 参数：

```json
{"kind": "industry", "key": "白酒", "action": "buy"}
```

返回：

```json
{
  "allowed": false,
  "status": "selective",
  "reason": "白酒不在本周白名单",
  "gate_id": 12,
  "as_of": "2026-11-27",
  "stale": false
}
```

- `refresh=true` 用当前面板重算，0 模型调用；无面板/数据缺口时返回 `closed`，不返回“未知”。
- `check` 必须落 `gate_checks`；`action` 为 `sell/reduce` 时永远 `allowed=true`，只记录不拦截。

**与个股策略的接入点**（2026-12-05 已接入；回测除外）

| 入口 | 行为 |
|---|---|
| 今日推荐 `picks` | 生成前读取当日闸门；`closed` 直接返回空清单 + 原因（不调用模型）；`open/selective` 按行业白名单过滤候选，全部被挡也返回空清单 + 原因 |
| 模拟盘 `paper` | 手动买入：`closed` 或行业不在白名单 → **409**；自动组合 `closed` 时禁止加仓；卖出/减仓放行 |
| 选股器 `screener` | 查询不拦截；每行带 `executable` / `gate_reason`，前端提示“只研究，不可执行” |
| 个股深度/技术快诊 | 不拦截研究；报告头显示闸门状态；不产生自动买入 |
| 回测 | 不接入闸门，避免用未来闸门污染历史；只在报告里注明“回测未模拟闸门” |

**展示**

- 主题页「整体研究」顶部固定闸门横幅：`open/selective/closed`、分数、白名单、过期时间、硬否决原因；仓位上限显示市场预算的值，不取自闸门。
- 横幅下方「闸门复盘」折叠表：最近 5 次闸门的 T+5 / T+20、误开/误关，只展示、不自动改阈值。
- 选股页、个股页、今日推荐、模拟盘显示同一枚闸门徽章；点击回到整体研究。
- `closed` 时按钮文案改为「禁止新开仓（可卖出）」，不要只把按钮置灰而不解释。

**复盘与阈值复核**

- 每个交易日保存闸门快照；T+5 / T+20 计算：
  - `open/selective` 后 5 日沪深300 收益、最大回撤；
  - `closed` 后 5 日沪深300 收益（衡量是否错过）。
- `gate_reviews` 记录 `gate_id / as_of / t5_return / t5_drawdown / t20_return / false_open / false_closed`。
- 样本 <20 只展示、不下结论；**不因短期结果自动改阈值**；阈值改动必须单独提交并写明原因。

**验收**

- `GET /api/research/gate/latest` 在 fixture 上返回 `open/selective/closed` 三组；同一面板连跑三次结果一致。
- 硬否决 4 条各 1 个用例；任一条命中不得返回 `open`。
- `closed` 时 `paper buy` 返回 409/拒绝，`paper sell` 成功；`picks/generate` 返回空清单 + 原因。
- `selective` 时白名单内买入放行、白名单外拒绝；`gate_checks` 每次都有记录。
- 旧闸门（`as_of` 落后最新交易日）返回 `stale=true`，按 `closed` 拒绝新开仓。
- 模型生成失败时，闸门仍可由 `refresh=true` 计算并用于拦截；整体报告 `report_id` 可为空。
- 前端在主题页、选股页、个股页、今日推荐、模拟盘显示一致的闸门状态；`closed` 有明确原因。
- 复盘：fixture 造 T+5 上涨/下跌样本，`false_open` / `false_closed` 计算与手算一致；样本 <20 不写结论。

**风险**

| 风险 | 对策 |
|---|---|
| 闸门变成追涨杀跌的择时 | 阈值预注册；`closed` 只拦新开仓，不拦卖出；按 T+5/T+20 复盘而非当天涨跌 |
| 模型绕过闸门 | 闸门先算、报告只读；报告里的 `gate` 与数据库不一致直接拒收 |
| 数据缺失导致“假 open” | 缺数据/滞后一律 `closed`，fail-closed |
| 白名单过窄导致永远不能买 | 白名单按分数与评级生成；`open` 也保留白名单，避免“一开就全买” |
| 回测被未来闸门污染 | 回测不接入闸门；闸门只用于实时/模拟操作 |

## 3. 进化（L3）

### 3.0 技能加载

**实现**

当前注册 7 个 skill（分析层保留现有证据规则）：

| skill | 功能 | 加载点 | 适应度 |
|---|---|---|---|
| `equity-desk` | 单股推演 | 交易员 + 风控负责人 | 仓位加权超额 − 破止损惩罚 + 方向 Brier；**已声明，样本不足，尚未接入自动进化** |
| `theme-desk` | 主题 / 行业 / 情绪 | 主题研究调用 | 观察信号命中率 + 缺口精确率 |
| `portfolio-decision` | 模拟持仓决策 | 生成目标仓位 | 模拟盘 20 配对日前瞻门槛 |
| `strategy-compose` | AI 选股假设生成 | F 路径默认启用 | 合法率、重复率、失效条件可验证性、多起点稳健性 |
| `strategy-review` | 回测 / 因子评审 | 回测或因子评估之后 | 与真实样本外结果的一致率 |
| `review-desk` | 复盘与归因 | 复盘时 | 建议被采纳后下轮适应度是否提升 |
| `manual-advisor` | 手动持仓顾问 | 手动账户建议 | T+1/T+5 命中率（尚未接入进化） |

- `app/skills/` 按 `manifest.json` 校验并向对应角色注入技能。选股器的自然语言解析规则直接维护在 `screener/nl.py` 的系统提示词中，不单独注册技能。
- 启动校验：总数 ≤ 7、每个角色最多 1 个正式版、正文 ≤ 2400 字（约 1.5k tokens），超了抛 `SkillError` 而不是静默跳过。
- 推演把 `equity-desk@v0.1` 写进 `agent_runs.skill_version`；其余加载点写 `skill_calls`（模块 / 技能 / 版本 / 对应 id）。
- 回测、因子、复盘本身没有模型调用，走 `POST .../commentary`：先跑确定性 rubric，再让模型解释。

**进化前先诊断**：`python scripts/agent_diagnose.py --markdown reports/agent-desk-diagnosis-2026-12-05.md` 只读 `agent_runs` / `agent_messages` / `agent_reviews`，区分研究主管方向、最终动作和最终仓位，并按 symbol + as_of 去重；它不调用模型、不改 skill。当前样本 11 个独立评审、0 个 T+20，不够做 `equity-desk` 的正式进化。

**每日采集**：`python scripts/collect_evolution_samples.py --status` 查看 `equity-desk` 上下文/T+20 与 `manual-advisor` 建议日/已判定进度；`--run` 每天最多跑 3 个不同 symbol、2 轮深度模式，同一天已跑的跳过，收盘后刷新 T+5/T+20 与手动建议判定。默认 dry-run，不调用模型、不写库。

**验收**

- 故意加第 8 个技能 → 启动失败并报错；`pytest` 全绿。
- `python scripts/research.py 600519` 报告头带 `equity-desk@v0.1`，`skill_calls` 有对应行。
- `python scripts/agent_diagnose.py --markdown ...`：输出独立上下文、T+5/T+20 覆盖、研究主管方向、最终动作/仓位和「批准但 0 仓」；不调用模型、不改 skill。
- `POST /api/backtest/runs/5/commentary` 先返回四条硬门槛 rubric，再返回解释；模型不可用时 rubric 仍可用。

### 3.0.1 技能进化

本节是所有 Skill 共用的进化与发布规范。各模块只定义样本单位、主指标、风险护栏和验收数据；策略生成的专项口径见 [§3.5 F](#f-ai-自构建)。版本、评估与发布记录已接入 `skills/registry.py`；首个使用统一发布机制的模块是 `strategy-compose`，其它模块仍使用原清单。

1. **版本与变更**：每个 Skill 一个正式版、至多四个待评估挑战版，同时最多运行两个挑战版；挑战版不接正式任务。以可追溯的失败证据提交提案，每版最多改两处行为，规范化正文字符数相对正式版增长 ≤15%；新增数值门槛须有数据依据。正文与摘要冻结，内容改变必须发新版本。
2. **预注册配对**：评估前冻结版本、数据指纹、样本单位、模型、基础提示词、生成设置、主指标、最低改善幅度及护栏。正式评估目标为 30–50 个独立历史上下文；同一上下文的两个版本只改变 Skill。温度默认 0，专项可预注册其他固定值；相同设置不保证模型逐字复现，保存原始输出用于审计和重算。
3. **验收与隔离复核**：按独立上下文或预注册的相关性分块做配对 bootstrap，主指标改善须达到最低改善幅度，且 95% 区间下界 >0；模块护栏须通过。复核可采用影子流量，也可使用未参与提案和参数选择的封存历史区间；历史模式须证实时点可见性，不应称为线上验证。没有合格样本、区间或快照时，判为证据不足。
4. **自动提案、发布与回滚**：提案器只能产出结构化改动和证据引用，不能写正式配置、改评测门槛或选验收窗口。对照通过后，由确定性规则引擎签发判定，发布事务原子切换正式指针，无逐案人工确认。未通过、缺数据、评审不确定或服务异常时保留现版并留档，不进入人工待批队列。发布后自动监测模块护栏，触发条件时回滚到最近已验证的健康版本；只影响后续调用。手动停机开关可以保留，但不是流程依赖。
5. **留档**：运行记录实际 `skill_id@version` 与正文摘要；通用 `skill_runs` 保存配对协议、数据／报告摘要、区间、护栏、结论和证据位置。原始输入及模型输出可保存在本地受控目录，不必写入数据库或 Git。

首期已建 `skill_versions`、`skill_runs`、`skill_releases`，分别保存冻结版本与提案、冻结评估协议与结果、自动切换与回滚事件。发布事务须校验基线仍是当前正式版、报告与挑战版摘要匹配、冻结的政策版本有效、证据未被其他提案用作正式验收；保存系统动作、理由、时间和旧指针。任务开始时固定版本。manifest 仅作初始正式版来源，不由实验脚本改写。预算和开关由独立配置设定；默认每个 Skill 每 20 个交易日最多发布一次、每月最多两次自动提案（保护性回滚不受发布间隔限制）。冻结、预算耗尽与回滚后都记录原因，不循环重试。

**P4-2 实现（2026-12-05）**：`skills/holdout.py` 对已完成的 `skill_runs` 做只读审计，校验开发/留出/隔离复核三段上下文与块互斥、报告配对与冻结协议逐条一致、留出区间已登记且未与其他运行重叠、报告/协议摘要与发布记录自洽；`archive_run()` 把审计结果、留出与复核指标、发布记录写成 `reports/skill-releases/*.json|md`。`scripts/skills.py versions|runs|audit --run|archive --run|releases` 提供只读入口。它不调用模型、不写数据库、不改正式指针；具体评估仍由模块（首个为 `strategy-compose`）执行。

**P4-3 实现（2026-12-05）**：`skills._runtime` 对 `portfolio` / `strategy_compose` 角色走 `registry.resolve`；模拟盘 `skill_evolution.baseline()` 改用 `skills.for_role("portfolio")`，因此正式指针指向的晋级版本会被模拟盘直接引用。模拟盘前瞻门槛通过时，本地 `paper_skill_releases` 之外再调用 `registry.publish_manual()` 原子登记版本、写 `skill_releases` 并切换指针；回滚调用 `registry.rollback_skill()`。`status()` 同时返回本地 active 与 registry 版本；桥接失败只记日志，不丢本地发布记录。

**P4-4 实现（2026-12-05）**：`registry.reserve()` 允许同一 Skill 最多 2 个 `running` 挑战者（此前直接互斥为 1）；`skills/tournament.py` 把 champion、最近两个挑战版、最近一次裁决、Δ/95% CI 和名额拼成只读赛程，超过两个的未封禁历史挑战版进 `overflow`，保留审计但不占赛程。晋级仍由 `registry.finish()` / `publish_manual()` 写发布记录，回滚仍由 `rollback_skill()` 留档；锦标赛视图不直接改指针。

**验收**

- 给定同一冻结报告、评审结果和统计种子，重算指标与发布判定一致；不要求重新调用模型时输出一致。
- 试验版、缺证据或未过门槛的版本无法发布；自动发布、重复请求、并发切换和自动回滚均有测试和审计。
- `pytest backend/tests/test_skill_holdout.py -q`：留出/复核分区与窗口一致时通过；报告配对不符、留出区间被前次运行复用、发布缺记录时拒绝；archive 写出 JSON + Markdown 且不写库。
- `python scripts/skills.py audit --run <id>` 对合格运行返回 0，对缺报告/区间复用返回非 0；`archive --run <id>` 只写 `reports/skill-releases/`。
- `pytest backend/tests/test_skill_bridge.py -q`：`publish_manual` 切换 registry 指针后 `skills.for_role("portfolio")` 返回新版本；重复发布幂等；回滚恢复旧版；基线已变时拒绝。模拟盘 `skill_evolution.baseline()` 与 `status()["registry"]` 跟随指针。
- `pytest backend/tests/test_skill_tournament.py -q`：赛程只展示一个 champion + 最近两个挑战者，第三个进 `overflow`，blocked 版本不占名额。
- `pytest backend/tests/test_compose_evolution.py -q`：两个并发 `reserve` 都成功，第三个返回 `busy_or_already_processed`。

### 3.1 记忆检索

**实现**

- `agents/memory.py`：`memory_index` + `memory_fts`（FTS5 trigram，中文子串可搜），索引推演与主题结论；`sync()` 全量补齐，`rebuild()` 可重建。
- **as-of 截止**：`agent_runs.as_of` 记录面板日期（旧库从 `context_json` 回填）；`for_symbol(symbol, as_of, window_days=180, limit=3)` 只召回截止日之前、窗口内的结论。
- **检索面**：同标的（决策层）；同主题报告（主题研究，`for_topic`，窗口 365 天）；全文检索 `search(q, as_of)`；同行业补位 `for_industry` **默认关闭**（`MEMORY_PEER_ENABLED=false`），打开后最多 2 条并单独标「同行业对照」。
- **注入**：交易员与风控负责人带同标的最近 3 条；主题研究带 2 份同主题历史报告；每条带日期 / 裁定 / 事后判定，整块标「不是事实」；`context_json.memory_ids` 落库可审计；正文数字不进 prompt。
- **预算**：整块 ≤900 字符（≈300 tokens），超了先丢最旧条目；标题截 30 字，日期 / 裁定 / 事后判定保留。
- **降权**：最近 3 条同标的判定全为「错误」时，只注入 1 条并加警告；块内错误条目最多 2 条。
- **口径**：`stats.judged` join `agent_reviews`；索引正文只用于全文检索，注入块不含正文。
- **API / CLI / UI**：`GET /api/memory`、`GET /api/memory/stats`、`POST /api/memory/rebuild`；`scripts/memory.py stats/recent/search/rebuild`；运维面板「记忆」tab。
- **配对评测**：`scripts/memory_eval.py --paired` 先检查门槛（≥30 上下文 + ≥30 已判定 + ≥30 可配对），再以 temperature 0 只重跑决策层（交易员 → 三方风控 → 负责人），on/off 各一遍，输出 ΔBrier、Δ仓位加权超额与 bootstrap 95% 区间。它不重跑分析师，不替代 P2-5 的完整回放。

**验收**

- `pytest backend/tests/test_memory.py backend/tests/test_replay.py -q`：as-of 穿越、180 天窗口、3 连错警告、900 字符预算、rebuild 幂等、中文 2/3 字检索、主题截止、同行业分组、配对摘要。
- `python scripts/memory.py search 白酒 --as-of 2026-11-27` 只返回 ≤11-27 的记录；`python scripts/memory.py stats` 的 `judged` 等于 `agent_reviews` 中非空判定的数量。
- `curl /api/memory?q=白酒&as_of=2026-11-27`、`/api/memory/stats`、`POST /api/memory/rebuild` 可用；运维面板能搜到并显示事后判定。
- `python scripts/memory_eval.py --paired` 在样本不足时明确打印「样本不足」，不跑模型；满足门槛后加 `--live` 才调用模型，输出配对表与 95% 区间。
- 注入块中不出现历史报告的价格数字（单测断言）；第二次推演 payload 里 `memory_ids` 与块内条目一致。

### 3.1.1 经验记忆

**它和 3.1 的区别**

3.1 是**情景记忆**：这只票上次怎么判断、后来怎样，按 `symbol` 召回。3.1.1 是**经验记忆**：从复盘、策略验证、因子复核里抽出可复用的教训（“这类情形通常错在哪”），**只在作出新决策时召回**；策略验证与因子复核是经验的来源，不是召回入口。3.0 的技能是人写的纪律；经验卡是从结果里长出来的，必须过证据门槛，能降级、能淘汰。

**实现（P8-0 ~ P8-6 已落地；等样本）**

- **P8-0 影子召回**：`agents/experience.py` 建 `experiences` + `experience_recalls`；`extract()` 从已复盘记录按规则抽候选（逆风加仓 / 强市空仓 / 超买追多），按 fingerprint 去重合并证据；`shadow_recall()` 在推演开始时只记录“会召回哪些卡”，`injected=0`，**不改 prompt**。`paper.review.refresh()` 写完复盘自动抽取；API `/api/experiences` 与 `scripts/experience.py` 可查。当前真实库尚未到 T+20，抽取结果为 0 张卡。
- **P8-1 证据门槛与人工确认**：`change_status()` 白名单（candidate→active/retired、active→candidate/retired、retired→candidate）；升 active 必须 ≥3 条独立证据，任何状态变更必须写 reason；`POST /api/experiences/{id}/status`；运维「经验」tab 可看证据、执行生效/退役；candidate 与 retired 都不进召回。
- **P8-2 决策注入**：`build_context` 用决策前特征（指数 20 日、RSI、偏离 MA20、行业）召回 active 卡（默认 2 条），存入 `context["experience"]` 与 `experience_ids`；`nodes._make_trader` 与 `_make_risk_manager` 在 3.1 历史结论之后追加独立块「经验（不是事实）」，块 ≤300 字符；报告头显示「经验 N 条」。candidate / retired 不注入；冲突卡同时展示，不静默选一个。
- **P8-3 评测与毕业**：`experience.evaluation()` 算影子召回精确率 / 覆盖率（只有失败型卡计入命中）；`preflight()` 门槛 ≥30 判定 + ≥30 可配对 + ≥1 张 active；`replay.run_paired(layer="experience")` 固定 3.1 记忆，只切 active 经验做 on/off 配对；`graduate()` 把 active 卡固化到 skill / guard / manual 并退役。API `/evaluation`、`/{id}/graduate`；CLI `evaluation` / `paired` / `graduate`。
- **P8-3 现状**：工具齐了，但真实库没有 active 卡、T+20 判定为 0，`paired` 会按门槛返回「样本不足」，不调用模型。
- **P8-4 反馈回写**：`feedback()` 把 `experience_recalls` 与 `agent_reviews` join；失败型卡命中=该 run 判错，误报=判对；写 `hits` / `misses`、按 `40 + 10×证据 + 4×命中 − 8×误报` 重算置信度；active 卡在 ≥2 次误报且误报 ≥ 命中时自动 `retired`，写 `status_reason`；`judged` 标记保证重复调用不重复计数。`paper.review.refresh()` 自动调用；`POST /api/experiences/feedback` 与 `scripts/experience.py feedback` 可手动重跑。
- **P8-5 早筛与验证来源**：`extract(horizon=5)` 用 T+5 收益先生成候选，证据标 `horizon=5`，置信度封顶 55；T+20 到达后同一 `(kind, ref_id)` 原地升级，不重复计数；升 active 仍要求 `mature_evidence ≥3`（只看 T+20）。`extract_strategy()` 从最新 2 年 `strategy_runs` 抽“超额 ≤−2% / 回撤 ≤−30% / 胜率 <45%”的失败策略；`extract_factors()` 从 `factor_runs` 抽样本外 IC 符号翻转或复核未过（要求 \|IC\|≥0.01）。策略/因子卡用 `strategy_validation_failed` / `factor_oos_failed` 触发条件，**不匹配决策特征、不自动注入**，只进运维供人审核。`extract_all()` 串起 T+5、T+20、策略、因子四条写路径，复盘刷新与 API/CLI 都走它。
- **P8-6 闭环加固**：策略/因子卡用稳定 `fingerprint_key`（`strategy:<id>` / `factor:<name>`），指标放 evidence/action，不再因数字滚动生成重复卡；`extract(20)` 对 T+20 判对的 run 调 `_reconcile_t5()`，移除其 T+5 证据，证据清空则自动 `retired`（理由“T+20 证伪”）。`evaluation()` 分开输出 `shadow` 与 `injected` 两组精确率/覆盖，`judged_runs` 统一按 `d20_return IS NOT NULL`。记忆索引改为写完即索引：`agent_runs` finish、`topic_reports` save 后调用 `memory.index_run/topic`；策略 `refresh()` 与因子 `run()` 完成后各自触发 `extract_strategy/extract_factors`。
- **模块级应用（P1-4 / P1-5 / P2-8~10）**：主题研究在 2 份历史报告之外，按主题文本召回 1 条 active 行业经验；新增 `topic_reviews`（沪深300 T+5/T+20），`for_topic` 带「事后正确/错误」，`ops.review.run` 自动刷新。策略生成读 `memory_strategy_limit` 条情景记忆 + `experience_strategy_limit` 条失败策略/因子归档，作为“避免重复”的只读负样本。模块预算落到 settings：推演 180 天/3 条、主题 365 天/2 份+1 条行业、组合 90 天/3 条、经验召回 180 天。`recall` 按 role→decision→industry→market 优先级排序，`memory_ids`/`experience_ids` 去重；`memory.search` 支持 `window_days`，组合账本不再无限召回旧教训。
- **数据模型**：`experiences(id, scope, scope_key, source, trigger_json, lesson, action_json, evidence_json, confidence, status, as_of, created_at, updated_at, version)` + `experience_fts`（trigram）。`scope` ∈ market / industry / decision / role；`source` ∈ review / strategy / factor；`status` ∈ candidate / active / retired；`trigger_json` 存**决策时能判定**的条件（市场状态、波动、宽度、行业、持有周期、动作、信心档），`evidence_json` 存 `{kind, ref_id, date, metric}`。
- **抽取来源**（默认纯规则、0 次模型调用）：
  - `agent_reviews`：目标价无锚、止损过宽、仓位与信心不匹配、逆风加仓、失效条件未执行；按结果对 / 错生成候选。
  - `strategy_runs` / `horizon.gate_check`：样本外超额 ≤0、回撤破线、与 champion 相关 ≥0.8、邻域不稳、滑点后转负、周期用错；**能落到决策动作的**才转成 decision scope，纯“选哪个策略”的结论只留在验证报告里，不进决策记忆。
  - `factor_runs`：样本外符号翻转、残差 IC 不过；同样只在能转成决策动作时入库。
- **去重与证据**：按 `hash(scope, scope_key, trigger_json, lesson)` 去重；同一教训合并证据并 `version++`，不新增重复卡。
- **生命周期**：候选只有 1–2 条证据，**不注入**；≥3 条独立证据（不同标的 / 不同策略，或两段不重叠区间）才升 `active`，升级需人工确认；后续出现 ≥2 条反证或样本外翻转 → `retired`，留档不删。`confidence = min(90, 40 + 10×独立证据数 − 15×反证数)`，样本外证据 +10。
- **召回（只在新决策时）**：
  - 交易员与风控负责人：按行业 + 当前市场状态 + 持有周期 / 动作召回 top 2，各带一块，标「经验（不是事实）· 来自 N 次复盘」，整块 ≤300 字符。
  - 策略库 / 周报：只读展示相关经验，供人判断，**不自动注入、不改门槛**。
  - 决策 Agent 也可以显式查询（scope + 关键词），不必等自动注入。
  - 主题研究：按行业召回 top 2，可选。
  - 与 3.1 历史结论**分块**，不混在同一条 prompt 里。
- **时点**：抽取在 18:20 复盘刷新之后；策略经验在周度全量回测之后；`as_of` 取最新证据日，召回只看到截止日前的经验。
- **API / CLI / UI**：`GET /api/experiences?scope=&status=&q=&as_of=`、`POST /api/experiences/extract`、`POST /api/experiences/{id}/status`（必须带 reason）；`scripts/experience.py stats/extract/search/retire`；运维面板「经验」tab（证据、状态、来源）。
- **不训练权重**：经验仍是文本检索；不做微调。

**验收**

- 造 3 条不同标的、同一失败模式的复盘 → 只生成 1 张候选卡，证据 n=3；n<3 时 `recall()` 返回空。
- P8-1：2 条证据调 `status=active` 返回 400；3 条 + reason 才 active；无 reason 返回 400；active 退役后 `recall()` 为空。
- P8-2：active 卡命中时，交易员 / 风控 prompt 出现「经验（不是事实）」块，报告头「经验 N 条」，`context_json.experience_ids` 与块一致；candidate / retired 不出现；块 ≤300 字符。
- P8-3：3 条召回且对应 run 都判错 → `precision_pct = 100`、`coverage_pct = 100`；非失败型卡不计入命中；`graduate()` 只接受 active，固化后 `retired` 且 `graduated_to` / `graduated_at` 落库；`paired` 在 active=0 或判定 <30 时打印「样本不足」、不调用模型。
- P8-4：1 次命中 → `hits=1`、置信度上升；再 2 次误报且误报 ≥ 命中 → active 自动 `retired` 并写「自动反证」理由；重复 `feedback()` 的 `judged=0`；candidate 只更新置信度、不会自动升 active。
- P8-5：只有 T+5 证据时 `mature_evidence=0`、不能升 active；补上 T+20 后同一 run 原地升级、`evidence_count` 不翻倍且可晋级；失败策略/因子各生成 1 张 candidate 卡，触发条件不匹配决策特征、`recall()` 为空；`extract_all()` 连跑两次不新增重复卡。
- P8-6：策略 2 年指标滚动后仍只有 1 张卡、证据数递增；T+20 判对后 T+5-only 卡自动 `retired` 且证据清空；`evaluation()` 的 `shadow` / `injected` 分开计数；`memory.index_run()` / `index_topic()` 写完即可检索，随后 `sync()` 返回 0。
- 模块级：`topic_reviews` 能给主题报告补 T+5/T+20，`for_topic` 返回 outcome；主题 prompt 命中 1 条同行业经验；策略 `ai_context()` 带失败归档；同一上下文 `memory_ids` / `experience_ids` 无重复，scope 优先级稳定。
- 证据够 3 条但未人工确认时仍是 candidate，`recall()` 返回空；确认 `active` 后才注入。
- `POST /api/experiences/extract` 连跑两次：候选数不变、证据数不翻倍（hash 去重）。
- `as_of` 截止：晚于截止日的证据不进召回；`scope` 过滤不串域（行业卡只进同行业决策，`decision` 卡按条件匹配；`source` 不参与过滤）。
- 召回块带「经验（不是事实）」「来自 N 次复盘」；决策块 ≤300 字符；与 3.1 块分开渲染。
- 反证：同一教训出现 2 条反证 → 状态 `retired`，仍可查到，但不再注入。
- 同输入重复抽取，卡片 id / 哈希 / 证据顺序完全一致；0 次模型调用。
- 测试：抽取、去重合并、证据门槛、as-of、域过滤、预算、退役、API/CLI 各 1–2 条。

### 3.2 因子挖掘

**实现**

- 面板因子：37 内建 + 4 技术（KDJ / CCI）+ 8 晋级 = 49；外部：Alpha158 无量纲子集 50、学术 9、GTJA191 子集 31、基本面 3。
- `factor/evaluate.py`：截面 Spearman IC、ICIR、t 值、5 分组分层、样本外分段、残差 IC（对 log 市值 / 换手 / 20 日动量逐日截面回归取残差，先去行业均值）。
- 门槛：|ICIR| ≥ 0.3 且 |t| ≥ 3；样本外同号且 |ICIR| ≥ 0.3；残差 |ICIR| ≥ 0.15 且同号；稀疏因子（> 90% 为 0）只报秩相关、不做分组。

**验收**

- `python scripts/factor.py` 默认 3 年、月度截面、20 日前瞻，输出 49 个面板因子表。
- `python scripts/factor.py --oos-months 12 --incremental` 输出三道门通过数（当前双通过 12 个）。
- 手工构造"未来收益的秩"当因子 → IC ≈ 1 且分层严格单调，证明评估器方向正确。
- 每期截面 < 30 只、或有值天数 < 8 期的因子不出结论。

### 3.2.1 外部因子导入

**实现**

- 只按公开公式实现无量纲因子（不抄代码），出处与公式写进模块 docstring；Alpha158 去掉价量水平项，GTJA 丢掉 RANK 外壳与递归 SMA。
- 导入 → 三道门 → 晋级才进 `bt_feat` / `screen_snapshot`；`factor/promoted.py` 维护晋级清单。

**验收**

- 每个外部因子有公式与出处；`python scripts/factor.py --source alpha158 --incremental` 输出 57 个导入 / 7 个双通过。
- 晋级因子出现在 `/api/screener/fields`，可直接写条件、可在回测里排序。
- 未过残差门的因子不进面板（如 `ac_amihud_20` 扣掉市值后方向反转 → 不晋级）。

### 3.3 策略自进化

**实现**

- `strategy/store.py`：`strategies` / `strategy_runs` 两张表 + 窄状态机（template → candidate → watch → champion，可逐级降级，任意状态可淘汰且必须带 reason）。
- `seed_from_presets()` 幂等导入**模板**（`status=template`，不是 champion）：这 12 条是 2026-11-24 选股器 UI 的手写示例，**没有做过参数搜索 / 样本外 / 分组测试**；`provenance_json` 记录 `origin=hand`、`verified=false`、口头依据与建立时间。旧库中误标为 champion 的示例行由 `backfill_legacy_presets()` 一次性改回 template（已人工升级过的行不动）。
- 每周全量回测跑的是 `list_testable()`（champion + template）：模板的成绩正是"值不值得升为候选"的依据；champion 只留给过了门槛、走完观察期的策略。
- 候选生成（待建，P6-2）：`strategy/generator.py` 三条路——因子组合（1–3 个面板因子 + 方向 / 分位阈值）、参数邻域（champion 阈值 ± 20%）、模板（估值 / 质量 / 动量 / 情绪）；输出统一 `ScreenQuery`，复用回测引擎。
- 门槛（P6-4）：`CHAMPION_GATE`（观察 4 周、最近 12 个月超额 > 0、回撤 ≤ 25%、胜率 ≥ 50%、与任一 champion 日收益相关 < 0.8、滑点 5→20bp 仍为正、阈值 ±20% 的 5 个点里 ≥ 4 个超额为正）；`RETIRE_RULE`（连续 12 周跑输 / 回撤破 -30% / 连续 12 周后 25%）；不足 8 周不下淘汰结论。
- 建议（P6-3）：每周六 09:00 全量跑 1 年 + 2 年两个窗口，出「建议晋级 / 淘汰」清单，只建议不执行；状态变更人工确认并写理由。

**验收**

- `POST /api/strategies/generate {"n":10}`（待建）一次产出 5–10 个候选且全部有回测指标；重复执行内容 hash 相同不重复入库。
- 门槛未过时 `POST /api/strategies/{id}/status` 返回 400 并逐项列出未过项；通过时写 `promoted_at`。
- 淘汰清单每周出现；人工确认后 `retired_at` + `retire_reason` 落库，`GET /api/strategies?status=retired` 可查。
- 新 champion 与既有 champion 日收益相关 ≥ 0.8 时被拒。
- 同一候选连跑 3 次指标一致。

### 3.4 策略周期分类（horizon）

**为什么必须分**

同一个信号在不同调仓周期下测的是**不同的策略**。2026-11-28 实测（同一份面板、同一年份）：

| 策略 | 20 日调仓 | 5 日调仓 | 3 日调仓 |
|---|---|---|---|
| 量价齐升 | −65.2%（胜率 42%，226 笔） | −47.9%（469 笔） | −48.0%（胜率 56%，463 笔） |
| 涨停回踩 | −51.6%（胜率 25%） | −72.3% | −79.0%（换手翻倍） |

短周期信号的半衰期只有几天；把它持有 20 天，测的是"追高后一个月"的另一种效应。
用一套参数给所有策略排名，既不公平也失真。

**实现**

- `strategy/horizon.py`：三组默认参数与门槛（策略自己的 `params_json` 优先）
  - `short`：3 日调仓 / 5 只；门槛 = 交易 ≥200 笔、胜率 ≥45%、盈亏比 ≥1.3、年化费用拖累 ≤25%、回撤 ≥-35%
  - `mid`：10 日 / 8 只；门槛 = 交易 ≥60 笔、超额年化 >0、回撤 ≥-30%、胜率 ≥45%
  - `long`：20 日 / 10 只；门槛 = 期数 ≥12、超额年化 >0、回撤 ≥-25%、胜率 ≥50%
- `strategies.horizon` 字段（迁移幂等）；`presets.json` 每个预设标注周期；种子导入时带上。
- 回测引擎新增五个指标：`avg_holding_days`、`turnover_pct`（年化单边换手）、`fee_drag_pct`（年化费用占净资产）、`win_loss_ratio`、`skipped_buys`（涨停买不进次数）。
- **淘汰建议**（2026-12-02）：淘汰开关保持关闭，但每周自动判定并列出建议——连续 12 周跑输沪深300、最近回撤 ≤-30%、连续 12 个批次后 25%；回撤规则只对 champion/watch 生效（候选回撤大只说明不够格晋升）；少于 8 周且少于 3 批时不下结论。接口 `GET /api/strategies/retire-suggestions`，只读不改状态。\n- **自动更新**（2026-12-03 起由 `strategy/ladder.py` 统一裁决）：每周读最近一期稳定性批次，按周期分组排名后写入 `strategy_decisions`（每策略一行，含 `reason_code` 与证据）。规则：候选「过门槛且中位超额 >10%」单期进观察；观察满 4 周且过门槛按名额升正式（短 6 / 中 6 / 长 4），名额满时只有领先现任最弱正式 ≥2pp 的挑战者能顶替；观察/正式「门槛连续两期不过」才降一级（正式另有排名连续两期掉出名额×2）。缺成绩记 `no_score`、成绩过期记 `stale`，都不改状态；同一批次重复跑幂等。`stability.rebuild()` 只算成绩，改状态的只有 ladder（手动回测的即时晋升是唯一例外）。`watch_since` 离开观察即清零。每次状态变化写 `strategy_events`（from/to/reason/actor/指标快照），台账可查 `GET /api/strategies/decisions`。
- **相关性去重**（2026-12-01）：`strategy_runs.nav_json` 存日净值；`dedupe.plan()` 按日收益相关 ≥0.8 分族，每族按「状态 > 近一年超额」保留一条，其余转 `paused` 并写理由——同一份风险不能当多个独立证据。
- **策略相关性审计（原 P9-0，只读）**：`strategy/correlation.py` 取每个策略最新一条已落 `nav_json` 的 run，只比较 `start/end/budget_mode` 相同的组；两两日收益相关（默认 ≥60 个共同交易日）与调仓期持仓重叠（`|A∩B| / min(|A|,|B|)`）。输出 `strategies/pairs/duplicates/summary/excluded`，`coverage` 显式给出该窗口有多少策略落下了净值。CLI：`python scripts/correlation.py [--window 1y|2y] [--threshold 0.8] [--all] [--json] [--markdown PATH]`。2y 回填后 1y/2y 各有 84 条策略、3486 对；相关 ≥0.8 的重复对 1y 36 对、2y 32 对，配对并不完全重合。它只做父策略筛选与去重，**不做组合权重**。
- **策略融合 B v1**（2026-12-05，只读构建 + 评估）：`strategy/fusion.py` 把两条 champion/watch 父策略按固定算子拼成一条新 `ScreenQuery`；v1 只支持 `and`（合并筛选条件，排序继承一条）与 `select_sort`（选股来自一条、排序来自另一条）。父策略 1y/2y 日收益相关必须都 <0.8，父 query 在融合时快照写入 `provenance.origin=ai_fused`。`strategy/fusion_eval.py` 提供 `--evaluate`：先跑 1y，空仓比例超过父策略较高者 +10pp 或交易数过少则拒绝；通过后跑 2y，要求超额领先较好父策略 ≥2pp、回撤不差于较差父策略 5pp、换手 ≤父策略较高者 1.5 倍，并与父策略相关 <0.95、与库内其他策略 1y/2y 都 <0.8。只输出报告，**不写库、不改状态**。CLI：`python scripts/fuse_strategies.py --parents A,B --operator and --sort-from A --horizon mid --hypothesis ... --invalidation ... [--evaluate]`。
- **跨窗口重复审计**（2026-12-05，只读）：`strategy/correlation.compare()` / `cross_window()` 取 1y、2y 两个窗口都判 `duplicate` 的配对，按连通分量成族；族内按 champion > watch > candidate、1y 超额、id 决定保留者。成员分两类：与保留者两窗口都直接 ρ≥阈值的「建议暂停」，以及只通过族内其他成员相连的「间接同族」。CLI：`python scripts/dedupe_crosswindow.py [--threshold 0.8] [--all] [--markdown PATH] [--json]`；不写库、不改状态，单窗口重复只列出作对照。
- 排名**分组进行**：先按 short → mid → long，再在组内按超额年化；`rank` 是组内名次，不跨组混排。
- **推荐参数**（2026-12-01）：每条策略可带自己的回测参数。解析顺序 = 策略显式 `params_json` > 参数扫描的稳健区间 > 周期默认；`POST /api/strategies/{id}/scan` 跑 15 点网格（调仓 2/3/5/10/20 × 持仓 5/8/10），只认「连续 ≥2 个点通过门槛」的区间中点，落 `strategy_scans`；回测请求带 `strategy_id` 时服务端按上述顺序解析并回显 `spec.params_source`。

**验收**

- `pytest backend/tests/test_strategy.py -q`：`params_for` 三组参数不同、短线圈门槛能逐项列出未过项、长线圈对"低波动"这类稳态策略放行。
- `python scripts/preset_backtest.py`：输出按 horizon 分组，短线策略用 3 日调仓（`avg_holding_days` ≈ 3）。
- 策略库面板可按周期筛选；分组后组内 <3 条时只展示不排名（人工判读）。
- `pytest backend/tests/test_strategy_correlation.py -q`：同序列 ρ=1、反序列 ρ=−1、不足 60 天与零方差不下结论、空仓期不计重叠、窗口不一致被排除、落库快照与覆盖口径一致、跨窗口只取两边都 duplicate 的配对。
- `python scripts/correlation.py`：1y/2y 各输出 84 条策略 / 3486 对；`reports/portfolio-matrix-latest.md` 与 `reports/portfolio-matrix-2y.md` 可复现，2y 覆盖缺 0 条。
- `pytest backend/tests/test_fusion.py -q`：AND 合并取更严边界、重复条件去重、相等值/区间冲突拒绝、universe 交集、超 12 条拒绝、select_sort 只取一侧选股与另一侧排序、父策略重复/状态不合格拒绝、失效条件必填、规则 id 可复现、validation 能识别重复规则。
- `python scripts/fuse_strategies.py --parents A,B --operator and --sort-from A --horizon mid ...`：dry-run 打印 query 与 provenance；父策略 ρ≥0.8 或状态不是 champion/watch 时拒绝；不写库。
- `pytest backend/tests/test_fusion_eval.py -q`：合成指标下跑赢两个父策略为 pass、2y 落后为 fail、与父策略相关 1.0 为 fail、缺 2y 为 insufficient、换手超限为 fail。
- `python scripts/fuse_strategies.py ... --evaluate`：真实候选先过 1y 空仓/交易数，再跑 2y 与两个父策略对比；报告给出 pass/fail 与逐项检查，不写库。
- `pytest backend/tests/test_strategy_correlation.py -q`（追加）：跨窗口只取两边都 duplicate 的配对；形成族后区分直接可暂停与间接同族；单边重复只进 `only_1y/only_2y`。
- `python scripts/dedupe_crosswindow.py --markdown reports/duplicate-crosswindow-2026-12-05.md`：输出 25 对 / 4 族、直接可暂停 10 条、间接同族 3 条；命令不改任何策略状态。
- 同一策略连跑三次，五个新指标完全一致（`symbol ASC` 兜底）。

### 3.5 策略来源（A–F）

**为什么需要这一节**

策略库的管道已经跑通了（template → candidate → watch → champion，分组参数、门槛、周度排名都在），但库里 `champion = 0`。缺的不是管道，是**候选从哪来**。下面五个来源是允许的入口；除此之外不许直接往库里塞条件（比如"看着像"的随手一写）。

五个来源的统一约束：

- 产出物必须是 `ScreenQuery` + `horizon` + **`invalidation`（失效条件）+ `provenance.origin`**（取值 `hand` / `factor_combo` / `neighbourhood` / `profile` / `ai_composed` / `ai_fused`）；
- 都走同一条流水线：分组参数 → 回测（1 年 + 2 年，含费用/涨跌停/T+1）→ `horizon.gate_check` → candidate → 观察 4 周 → champion（人工确认）；
- **生成类来源（B/C/D）不调模型**：必须可复现、可计多重检验（每周生成数记入 `generated_count`，门槛按 N 收紧）；
- `invalidation` 为空时 `POST /api/strategies` 返回 400——"没有失效条件的策略"等于永远不淘汰。

| 来源 | 一句话 | 实现入口 | 状态 |
|---|---|---|---|
| A 人工假设 | 盘面/研报/观察 → 一句可证伪的假设 → 条件 → 回测 | `scripts/seed_manual_batch.py` + `POST /api/strategies` | ◐ 脚本/API 已用（63 条）；选股页「存为候选」按钮待做 |
| B 因子组合 | 7 个因子两两组合 × 两档切点 + 兜底 | `strategy/generator.py::from_factors` | ✅ 2026-12-01：6 条入库、hash 去重、5 条过门槛 |
| C 参数邻域 | 阈值 ×0.8/×1.2 + 调仓/持仓网格扫描 | `generator.neighbourhood` / `recommend.scan` | ✅ 2026-12-01：±20% 变体生成 + 15 点网格推荐 |
| D 反向构造 | 最好/最差那一期持仓的市值/PE/换手分位 → 反推条件 | `generator.profile_query` | ✅ 2026-12-01：需 `periods_json`，样本 <5 拒绝 |
| F AI 自构建 | 模型读策略库 / 记忆 / 技能 / 因子写条件，统一回测 | `generator.from_ai` + `--source ai` | ✅ 2026-12-01：真实模型跑通（3 条候选），假字段/无失效条件全部拒收 |

**实现顺序与前置（记录，以后再实现）**

| 来源 | 依赖 / 前置 | 备注 |
|---|---|---|
| A 人工假设 | 无 | 已落地（脚本 + `invalidation` 校验） |
| B 因子组合 | 无（读 `factor/promoted.py`） | 唯一可批量、0 模型调用、可复现的生成器，**最先做** |
| C 参数邻域 | 已有策略（B 的产出或模板） | 只做稳健性判断，不选最优 |
| D 反向构造 | **回测每期持仓要先落库**（现在 `strategy_runs` 只存指标） | 需新增前置：`periods[].holdings` 入库 |
| F AI 自构建 | B/C/D 的素材 + 记忆条目 + 技能版本 | **最后做**：素材不足时只能编条件 |

#### A. 人工假设（成本最低，现在就能用）

**实现**

- `strategies.invalidation TEXT` 字段 + `POST /api/strategies` 强制校验（留空 400）——**已实现**；
- `scripts/seed_manual_batch.py`：批量录入手写假设（假设 / 条件 / 失效条件），可带 `--backtest` 一次跑完并自动晋级过门槛的——**已实现（2026-11-28 首批 50 条）**；
- 选股页「存为候选策略」按钮（UI）：把当前 `query`、`horizon`、`notes`（假设原话）、`invalidation`（失效条件）提交到 `POST /api/strategies`——**待做**；
- `provenance = {"origin": "hand", "rationale": "<假设原话>", "invalidation": "...", "verified": false}`。

**验收**

- 从选股条件一键建候选，库里出现 `status=candidate`、`source=hand`、`provenance.origin=hand`；
- `invalidation` 留空时返回 400 并说明"必须写失效条件"；填了则原样落库并可查；
- `python scripts/retire_batch.py --horizon short --dry-run` 先列出会淘汰谁，去掉 `--dry-run` 后逐条写 `retire_reason` 留档；`watch` / `champion` 默认不动（要 `--force`）；
- 新建的候选在下一批周度回测里有成绩（不需要等周六，`POST /api/strategies/{id}/run` 即可出 1 年成绩）。

#### B. 因子组合

**实现**

- `strategy/generator.py::from_factors(n)`：从 `factor/promoted.py` 的 7 个晋级因子（`a_vstd_20` / `a_vstd_5` / `a_qtl20_60` / `a_corr_20` / `a_corr_5` / `a_mingap_60` / `a_kbar_kup`）里取 2–3 个；
- 每个因子按分位切一刀（20/40/60/80），方向按因子在评估里 IC 的符号；再叠一个估值或流动性兜底条件（`pe_ttm` / `amount`），避免选出一堆无法成交的票；
- 生成数量上限 `n`（默认 10），按条件内容 hash 去重，重复执行不重复入库；
- `provenance = {"origin": "factor_combo", "factors": [...], "quantiles": [...], "verified": false}`。

**验收**

- `python scripts/generate.py --source factor_combo --n 10`：一次产出 ≤10 个候选，全部自动回测并入库为 `candidate`；
- 同一命令连跑两次，第二次新增 0 条（hash 去重）；
- 0 次模型调用（脚本内无 LLM 依赖）；
- 每个候选的 `provenance.factors` 能指回 `factor/promoted.py` 里的因子名。

#### C. 参数邻域 / 市场状态变体

**实现**

- `neighbourhood(strategy_id)`：对策略每个数值阈值生成 `×0.8` / `×1.2` 两个变体，调仓周期换成 3/5/10/20 中与当前不同的两个；
- 输出一组"邻域"结果，**不做最优选择**，只回答"这条策略是不是靠在某个点上碰巧正收益"；
- 稳健标记：5 个邻域点里 ≥4 个同向（超额为正）记为 `steady=True`，否则 `fragile`。

**验收**

- 对任一 champion 生成 5 个邻域变体并全部回测，输出 `steady` / `fragile`；
- 报告里给出邻域明细（每个变体的超额年化），不只给结论；
- 结果只影响"是否建议晋级"，不自动改状态。

#### D. 反向构造（画像）

**实现**

- `profile_from_run(strategy_id, best: bool)`：取该策略最好（或最差）的一期的 holdings，统计画像：行业中位数、市值分位、`pe_ttm` 分位、`a_vstd_20` 分位、`ret20` 分位；
- 把画像写成条件（例如"市值 200–800 亿、PE <30、20 日波动 <0.35、近 20 日涨幅 >5%"），生成候选；
- 报告里必须带样本数（那一期几只票）与"该期是最好还是最差"。

**验收**

- `python scripts/generate.py --source profile --strategy <id> --best`：产出 1 个候选 + 画像摘要；
- 样本 <5 只时拒绝生成（"画像不足以支撑条件"）；
- 生成的候选明确标注"由某一期反推，存在选择性偏差"。

**共同的退出口**

任何来源的候选，最终只由两件事决定生死：**分组门槛（§3.4）+ 观察期（§3.3）**。来源只影响"从哪来"，不影响"能不能留下"。

#### F. AI 自构建

模型读**已有策略 + 记忆 + 技能 + 因子库**，自行提出假设并写出可执行条件，再统一回测。

**输入（从本地库提取，相同一批上下文用于有／无 Skill 对照）**

| 输入 | 来源 | 作用 |
|---|---|---|
| 已有策略 | 正式／观察策略名称，及最多 12 条正式／观察／候选规则示例 | 避免重复思路，不向生成模型回灌回测成绩 |
| 历史参考 | 最近 4 条记忆索引的标题与裁定摘要 | 提供上下文，不视为事实 |
| 生成技能（默认启用，可关闭） | `skills/strategy-compose.md` | 假设、起点稳健性和可证伪约束；与 `strategy-review` 分离 |
| 因子与字段目录 | 因子生成器与筛选字段白名单（含单位、定义及易混淆因子的公式和方向） | 防止编造字段、反用方向或误判数值口径 |

**输出（严格 JSON，只允许这些键）**

```json
{"strategies": [{"name": "...", "hypothesis": "...", "invalidation": "...",
 "horizon": "mid",
 "filters": [{"field": "pe_ttm", "op": "<=", "value": 20}],
 "sort": [{"field": "roe", "desc": true}]}]}
```

模型只产出**假设与条件**，不产出结论、不接触回测分数。

**硬约束（缺一不可）**

- **一轮生成、统一回测**：不允许"看到分数再改条件"的多轮迭代——那是曲线拟合；
- 候选条数受调用配额约束；条件通过 DSL、字段白名单、数值类型和回测支持性检查；单位口径是否符合假设仍需审查；
- 假设或失效条件为空 → 拒收；规范化筛选条件与排序后，同一规则不因改名或交换条件顺序而重复入库；
- `provenance` 记录来源、实际模型、`prompt_id`、`skill_version`（未启用为 `null`）和输入摘要；
- 产出状态一律 `candidate`。

**验收**

- `python scripts/generate.py --source ai --n 3 --backtest` 可入库并首轮回测。单独生成与周度脚本的 F 来源默认加载 `strategy-compose`，可用 `--no-compose-skill` 关闭；对照脚本始终显式区分两组。
- `python scripts/compare_strategy_compose.py --start 2025-12-01 --end 2026-12-01 --output reports/strategy-compose-ab.json` 可在不写候选和审计记录的情况下做配对历史对照。报告列出合法率、重复率、多起点中位超额、最差起点、回撤和滑点压力结果；失效条件可验证性由人工复核，不能把当前上下文下的历史结果当作样本外验证。
- 报告同时列出绝对收益中位数、成交起点占比和起点间的持仓暴露中位数。两档滑点均至少一半起点有成交且暴露中位数不低于 5%，才计入组内收益汇总；低覆盖候选仍保留明细。这只是实验比较口径，不是策略晋级条件。`--regrade 原报告 --output 新报告` 可用原候选、区间和滑点离线复评。

**版本进化试验（沿用 §3.0.1，仅影响 F 的生成提示词，不改策略晋级）**

- 正式版仍是 `v0.1`。`v0.2` 只追加「同批相同收益逻辑和主排序只留一个代表」，不进正式 Skill 清单。两份正文用摘要锁定；`v0.2` 正文增幅约 45%，仅作探索，不具备晋级资格，不原地压缩或重写。
- 首份提案 `SC-001` 的依据是三组 `v0.3` 基础提示词 A/B 历史实验：两边虽无精确重复，但都反复产出「财报后漂移 + 盈利增长」的近似变体。待验证的不是单条最高收益，而是相同配额下能否产出更多合格的不同假设族。
- 新旧版对照沿用同一份冻结输入、模型、配额、行情窗口、仓位和成本。每轮切换运行顺序；每组生成后立刻写入本地 JSONL（含输入快照、零返回、原始候选、校验结果、版本及实际提示词摘要），回测失败也不丢失已写的记录。请使用 Git 忽略的 `.compose-experiments/` 存放快照；其中包含本地策略和记忆摘要，不应分享或提交。
- 旧探索脚本能导出隐藏版本和收益的盲审清单、读取标签并计分；正式入口自动生成独立盲评标签。计分按**同轮同组**折叠同族变体，分母使用原始请求名额，未达成交覆盖不计分。
- `SC-001` 已完成三组生成与回测，两版各 6 条达到成交覆盖，可复用产物验证自动评审管线，不再把人工标注作为下一步。使用现有上下文回看历史，**不作为独立晋级证据**。

**正式实施方案（代码已接入，真实历史归档与模型预算待配置）**

1. **自动归因并生成挑战版。** 从留档聚合重复家族、语义错误、不可验证的失效条件等。只有同一失败至少出现在 3 个独立生成上下文，才自动提交一项证据充分的文本提案；`SC-001` 可测试链路，但不能用其重复的当前上下文凑这个门槛。提案器只读开发集，输出目标条款、替换文本、证据 ID、预期指标与反证条件；确定性校验限制改动范围、正文增长和版本摘要，拒绝修改模型、数据、评审或发布设置。
2. **准备时点快照与预注册协议。** 每个任务保存 `context_id / as_of / source / snapshot_sha256`，仅使用该时点可见的策略规则、记忆和字段版本；没有可信历史版本的动态内容从两组同时移除，无法证明剩余快照的时间边界则不计入。划分开发区间与封存验收区间；每个任务的验收回测从其 `as_of` 之后起算。盘点 30–50 个独立任务，按重叠行情和来源依赖预先分块；同库重复抽样、调仓起点和成本情景都不能补样本。有效独立证据不足，不发布。
3. **自动盲评并配对回测。** 代码先查 DSL、数值类型、精确重复和成交覆盖；语义、假设族与失效条件可验证性由两套冻结的独立评审配置判定，不使用生成者的自评。评审只见匿名候选与字段、可计算指标目录，不见版本、收益或挑战版改动；输出结构化标签及对应规则证据。两份评审都通过且归类一致才计为合格；分歧、不确定或不可核对的不计分，若一组未知率超过 10% 则整次评估证据不足。启用前先过固定校验集（反向字段、同族改名、空泛失效条件等），评审失败不能由生成模型兜底。回测同配额、同仓位 `v5 + 升仓两日确认`、同引擎与费用，用 5／15 bp；技术故障只整对重跑或按预注册规则标无效，零候选、拒收、重复和无成交仍占名额。
4. **两级计分与确定性裁决。**
   - **可研究假设族（诊断）**：DSL、语义与失效条件通过，且对该时点已有策略有实质区别；5／15 bp 两档均至少一半调仓起点有成交，持仓暴露中位数 ≥5%，并报告成交次数。同一主要收益逻辑和主排序，仅改阈值或辅助过滤，算同族；同轮同组只计一个。先在不看成交、收益或回撤的情况下定代表：在通过结构和双评审的候选中，按规范化规则摘要的字典序取第一，规则相同先精确去重；代表覆盖或成绩不达标，不换同族候选补位。
   - **值得继续研究的假设族（主指标）**：先通过上一级；5 bp 下多起点绝对收益中位数 >0、15 bp 下对沪深 300 的超额年化中位数 >0，且最差起点收益和最大回撤通过各周期风险线。还须相对简单选股基线取得预定义的收益或风险改善；基线按主要收益逻辑事前匹配（如公告后漂移只用 `fd_pead` 排序），与候选使用相同历史时点、股票池、仓位规则、调仓日起点、持股数及成本。风险线、基线映射及最低改善幅度只在开发集定标、解封前冻结；无法匹配基线的候选不计入第二级。此标签不是观察或实盘资格。
   - **发布门槛**：每 10 个请求名额的第二级假设族数，配对平均增益 ≥1 且分块 bootstrap 95% 下界 >0；字段语义错误率不升、覆盖达标名额占比不降；默认滑点下绝对收益中位数与最差起点收益中位数分别不劣于现行 Skill 2／3 个百分点，最深回撤的组内中位数不恶化超过 3 个百分点，15 bp 下超额衰减不多于 1 个百分点。缺少可比收益或独立证据，禁止发布。解封后提案器和评审器都不能改政策；不改策略晋级条件。
5. **自动发布和监测。** 裁决器输出 `pass / retain / insufficient_evidence`，证据写入 `skill_runs`；只有 `pass` 且通过并发、版本和预算检查才自动原子切换，不经人工确认。发布后遇摘要不符等完整性错误立即回滚；拟在前 3 次正常生成中，若连续 2 次出现归因于版本的 schema 失败或零合格候选，回滚到最近健康版本并暂停该挑战版继续发布。供应商中断、行情缺失不计成版本退化，也不触发反复切换。正式验收依然只用历史，发布后监测不以未来收益或交易作为放行前提。

触发方式拟接入项目的周度任务之后：先只读盘点新证据、独立样本、模型用途许可和调用预算，满足条件再开始；同一证据快照只处理一次。外部模型仅接收配置允许的字段，不能因缺样本而自动扩大数据范围或调用预算。无可用许可、校验集不过、或不满足数据前置时记录跳过，不阻塞正常策略生成。

已接入 `python scripts/review_strategy_compose.py auto-smoke --report .compose-experiments/sc-001.json --output .compose-experiments/sc-001-auto-review.json`。它用两套窄语域离线规则验证盲评链路，不调用模型、不查策略库、不重跑回测；冒烟分数不可用于晋级。

正式入口 `scripts/evolve_strategy_compose.py` 在正常周度任务末尾按开关触发。首期要求主验收 ≥30 个上下文且 ≥6 个独立块，隔离复核 ≥6 个上下文且 ≥3 个独立块；两份验收合计 36–50 个上下文，均与开发区间隔离，两份都通过才发布。双评审采用不同的实际模型与冻结提示词；没有可信历史归档、模型权限或预算时自动跳过。具体输入格式、状态、预检和重算见[部署文档](STRATEGY_COMPOSE_EVOLUTION.md)。

以下是已实现的 `SC-001` 旧探索工具命令，不是全自动流程；现有产物应复用，脚本不会覆盖原文件。手工标签命令仅用于调试或审计。

```powershell
New-Item -ItemType Directory -Force .compose-experiments
python scripts/compare_strategy_compose.py --start 2025-12-01 --end 2026-12-01 --quota 2 --rounds 3 --baseline v0.1 --challenger v0.2 --capture .compose-experiments/sc-001.jsonl --output .compose-experiments/sc-001.json
python scripts/review_strategy_compose.py export --report .compose-experiments/sc-001.json --key .compose-experiments/sc-001-key.json --output .compose-experiments/sc-001-labels.json
python scripts/review_strategy_compose.py score --report .compose-experiments/sc-001.json --key .compose-experiments/sc-001-key.json --labels .compose-experiments/sc-001-labels.json --output .compose-experiments/sc-001-score.json
```

**为什么排在 B/C/D 之后**

现在 `champion = 0`、已判定复盘只有十几条、记忆条目有限。此时让模型"自由发挥"，它只能从字段目录里编出一个看起来合理的条件——质量约等于 B（因子组合）加上语言润色，**却多了一层不可复现的风险**。先让 B/C/D 攒出素材（尤其是"哪些方向已经失败"），F 才有真正的输入。

## 4. 质量属性

| 属性 | 实现 | 验收 |
|---|---|---|
| 证据链 | 报告结论带数据日期与 `skill_id@version`；`agent_runs.skill_version`、`topic_reports.as_of` | 抽查 10 条结论，每条都能指回表 / 字段 / 日期 |
| 数据指纹 | `data/fingerprint.py` + `/api/data/fingerprint` + 报告头 | 同面板两次一致；改一行后变化 |
| 成本台账 | `ops/ledger.py` 的 usage 汇总 + `/api/usage` | 与 `agent_runs` / `topic_reports` 的 tokens 求和对得上 |
| 数据健康 | `ops/health.py` 覆盖 17 张表 | `python scripts/ops.py health` 无未解释的滞后 / 残缺 |
| 查询性能 | DuckDB 列存 + `screen_snapshot` 物化 | 单查询 p95 ≤ 300 ms；快照构建 ≤ 2 s |
| 测试 | `pytest backend/tests -q` + GitHub Actions | 全绿；输入校验 / 边界 / 无未来函数有对应用例 |
| 可运维 | 一键脚本 + 结构化错误 | 被锁 / 缺表返回可读错误，不是 500 堆栈 |
| 版本 | git + tag + CHANGELOG + 面板指纹 | `git describe` 有 tag；每个版本在 CHANGELOG 有记录 |

## 维护约定

- 目标增删改 → 先改 [goat.md](goat.md)（只写目标与现状），再改本文件（实现 + 验收），最后改 [todo.md](todo.md)（排期与执行）。
- 验收里出现的新命令 / 新接口必须真实存在；尚未实现的标「待建」，不写成既成事实。
- 门槛常量（因子三道门、策略 `CHAMPION_GATE` / `RETIRE_RULE`、技能晋级）改动时，本文件与代码一起改。
