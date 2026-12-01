# 待办与开发路线

> 目标在 [goat.md](goat.md)，实现方案与验收标准在 [spec.md](spec.md)；这里是**执行计划**：做什么、按什么顺序、做完怎么算完成。
> 核对基线：2026-11-30，`cc525d1`。任务表保留原编号与验收条件；已交付部分不重新排期。

| 工作线 | 下一步 | 何时能验收 |
|---|---|---|
| L2-2.6 今日推荐 | 已实现；同步真实面板，等正式策略有新版批量成绩后验收 | 下一交易日早盘清单显示推荐理由、模式与建议；近 5 个推荐日只读 |
| P6 策略库（主线） | P6-2 统一候选入口 → P6-9 因子组合 | 同一输入重复生成，第二次不新增候选；无需模型 |
| P7 / P8 记忆 | 保留现有工具，积累真实配对样本 | ≥30 条上下文且 ≥30 条已判定；经验评测另需 active 卡 |
| P10 整体研究 | 核对个股执行入口；目前只展示闸门，不承诺已拦截买入 | 接入后验证关闭时拒绝新开/加仓、仍允许卖出 |
| P11 今日复盘 | 用相邻两个交易日的真实日报核对昨日观察 | 预测计命中率，条件计触发率，缺后续数据标待验证 |
| 进化层 P3/P4 | P0–P2 已落地（2026-12-01）；P3/P4 见 §5D，等 4–6 周真实样本再开 | 模块参数/策略先验过回测门；skill 附注有 replay A/B 与过期 |

## 0. 完成定义（每个任务都要过这五关）

1. **验收可测**：验收标准从 spec.md 抄，写成能跑的命令或能看的数字。
2. **测试**：新增用例覆盖边界；`pytest backend/tests -q` 全绿。
3. **文档**：README / USAGE 对应章节 + DESIGN 对应功能的设计；改了口径也要同步 DESIGN。
4. **口径**：无未来函数；缺数据显式声明；百分比 ×100 与面板一致。
5. **一次独立提交**：`feat|fix|docs(scope): 说明`，能单独回滚。

## 1. 开发流程（每个任务照这个走）

```
写验收（0.5h） → 先写失败用例（fixture 优先） → 实现 → 真实面板跑一次 → 文档 → 提交
```

- 小改动直接在 `main`；跨模块改动开 `feat/<名字>` 分支，合并前跑「全量 pytest + 前端 build + `ops.py health`」。
- 每次改数据口径（复权、as-of、单位）必须同时改测试与 DESIGN.md 中对应功能的规则。
- 新因子/新策略一律先过门槛（因子：三道门；策略：见 §2.4），不允许直接进预设。

---

## 2. P6 策略库（当前主线）

### 2.1 目标：四件事

1. **建立策略库**：策略从"写死的 JSON 常量"变成有 id、有状态、有历史的实体。
2. **发掘新策略**：从因子库与参数邻域自动生成候选，而不是靠人拍脑袋写条件。
3. **更新预设策略**：把验证过的候选升为正式（champion）；选股页的预设按钮读「模板 + 正式」两类的合集。
4. **淘汰过时策略**：连续跑输/回撤破线/相关性重叠的策略下架，**淘汰也留档**。

### 2.2 现状与缺口

已有的：条件 DSL（53 字段，含 7 个已晋级因子 + `fd_pead`）、防未来函数回测（次日开盘、涨跌停、停牌、费用、复权）、12 个预设的结构化条件（`app/screener/presets.json`）、`strategies` / `strategy_runs` 两张表与窄状态机、分组参数与门槛、周度全量回测、策略库面板（P6-0/1/6/7）、因子三道门的 12 个双通过。

缺的：**候选来源**（见 §2.3 P6-9~P6-13）、晋级/淘汰建议（P6-3）、护栏（P6-4）、失效条件的执行。

> **候选只能从五个来源来**（详见 [spec.md](spec.md) §3.5）：**A** 人工假设、**B** 因子组合、**C** 参数邻域、**D** 反向构造画像、**F** AI 自构建。除此之外不许直接往库里塞条件——"看着像"不是来源。每个来源都必须带 **失效条件（`invalidation`）** 与 `provenance.origin`。

### 2.2a 策略来源路线图（记录，以后再实现）

| 来源 | 前置 / 依赖 | 现在能不能做 | 顺序 |
|---|---|---|---|
| A 人工假设 | 无 | ✅ 已落地（50 + 13 条） | — |
| B 因子组合 | 无（7 个晋级因子已在面板） | 可以，唯一 0 模型、可批量的生成器 | **1** |
| D 反向构造 | 回测每期持仓要先入库（`strategy_runs` 现在只存指标） | 缺前置，需先补 `periods[].holdings` | 2 |
| C 参数邻域 | 已有策略（B 的产出或模板） | 可以，但只做稳健性、不选最优 | 3 |
| F AI 自构建 | B/C/D 素材 + 记忆条目 + 技能版本 | **暂不做**：champion=0、已判定 12 条、记忆条目少，现在生成只会编条件 | 5（最后） |

> F 的定位不是替代 A–D，而是**把 A–D 的产出重新组合**：模型擅长跨域联想（"记忆说高股息在利率下行有效 + 因子库说低波有效 → 试试低波高股息"），不擅长凭空发明信号。因此它的输入质量完全取决于 B/C/D 攒了多少"什么试过、什么失败了"。

> **已完成的前置**：P6-0 / P6-1 已提供策略实体和状态管理，后续生成器直接复用。

### 2.3 任务表

| # | 任务 | 依赖 | 验收（能跑/能看） | 预估 |
|---|---|---|---|---|
| P6-0 | **策略实体化**：`strategies` / `strategy_runs` 两张表 + 状态机（template → candidate → watch → champion，另有 retired / paused）；12 个预设导入为 **template** | — | ✅ 2026-11-28：12 条 template 已导入（幂等）；状态迁移有白名单，淘汰必须带理由 | 1 天 |
| P6-1 | **策略库 API + 面板**：列表（状态 / 近一年 / 近二年 / 最近 4 周趋势 / 最后复核日）、状态变更加理由、克隆、单策略回测；选股页预设改读 champion | P6-0 | ✅ 2026-11-28：策略库 tab 已上线；周度任务改跑 1 年 + 2 年两个窗口 | 1.5 天 |
| P6-2 | **候选生成器骨架**：`strategy/generator.py` 统一入口 + hash 去重 + 批量回测入库；具体来源见 P6-9~P6-13 | P6-1 + 因子库 | 生成器可被 CLI/API 调用，产出统一进 candidate 池；0 次模型调用、可复现 | 1 天 |
| P6-3 | **淘汰建议**：`strategy/retire_rules.py` 按 RETIRE_RULE 自动判定（连续 12 周跑输 / 回撤 ≤-30% / 连续 12 批后 25%），只出建议不改状态；回撤规则只对 champion/watch 生效；数据不足（<8 周且 <3 批）不下结论 | P6-1 + 周度数据 | ✅ 2026-12-02：`scripts/retire_suggest.py` 与 `GET /api/strategies/retire-suggestions`；首批建议 1 条（a01 深度价值，回撤 -34.1%）；周度任务第 5 步自动列出 | 1 天 |
| P6-4 | **护栏**：多重检验计数、相关性去重（日收益相关 < 0.8）、阈值邻域 ±20% 稳健、滑点 5→20bp 敏感度 | 贯穿 | ◐ 2026-12-01：相关性去重已实现（`strategy/dedupe.py` + `scripts/dedupe.py`，日收益相关 ≥0.8 的族保留一条、其余转 paused）；邻域稳健已有（C）；多重检验计数与滑点敏感度未做 | 1 天 |
| P6-5 | 回测可复现：`ORDER BY` 末尾固定 `symbol ASC`（并列值原先由引擎任意排序） | — | ✅ 2026-11-28：同一预设连跑三次结果完全一致（-51.5798%） | 0.2 天 |
| P6-6a | **周期分类**：`strategies.horizon`（short/mid/long）+ 三组默认参数 + 预设标注 | P6-1 | ✅ 2026-11-28：短线 3 日/5 只、中线 10 日/8 只、长线 20 日/10 只；策略自己 params 优先 | 0.5 天 |
| P6-6b | **引擎补指标**：`avg_holding_days` / `turnover_pct` / `fee_drag_pct` / `win_loss_ratio` / `skipped_buys` | P6-6a | ✅ 2026-11-28：短线圈全用得上（涨停回踩 765 笔、平均持有 3.1 天、年化费用拖累 8.2%） | 1 天 |
| P6-6c | **分组排名 + 分组门槛**：组内排名、不跨组混排；门槛逐项通过/失败 | P6-6b | ✅ 2026-11-28：`horizon.gate_check` 逐项列出；批次里带 horizon/params/gate | 1 天 |
| P6-6d | **12 个预设按周期重新归类并重跑**，给出分组后排名 | P6-6c | ✅ 2026-11-28：短线 4 / 中线 4 / 长线 4；门槛只放行长线两条（低波动、高股息防御） | 0.5 天 |
| P6-7 | **语义纠偏**：12 个示例从 champion 改为 `template`（未验证），新增 `provenance_json`（origin / 依据 / verified），周度回测改跑 champion + template | P6-6 | ✅ 2026-11-28：库里 0 条 champion、12 条 template；provenance 写明"手工示例，未做参数搜索/样本外验证" | 0.5 天 |
| P6-8 | **来源 A：人工假设入口**：`strategies.invalidation` 字段（留空则 400）+ `scripts/seed_manual_batch.py` 批量录入 50 条手写假设（假设 / 条件 / 失效条件三件套） | P6-1 | ✅ 2026-11-28：50 条入库（source=hand），回测后 7 条过门槛转 watch、43 条留 candidate；API 无失效条件返回 400；选股页「存为候选」按钮仍待做 | 0.5 天 |
| P6-8b | **批量淘汰**：`scripts/retire_batch.py`（按周期/状态/id 选，必须带理由，watch/champion 需 --force） | P6-8 | ✅ 2026-11-28：脚本可用；**淘汰功能默认关闭**（`STRATEGY_RETIRE_ENABLED=false`，API 403、脚本需 `--enable`）；恢复（retired → candidate）始终允许 | 0.2 天 |
| P6-9 | **来源 B：因子组合生成**：7 个晋级因子两两组合 × 各两档切点 + 估值/流动性兜底；hash 去重 | P6-2 + 因子库 | ✅ 2026-12-01：`generate.py --source factor_combo`，6 条入库、连跑两次新增 0；4 条过门槛（+15.0%~+15.1%，回撤 −5.0%） | 1 天 |
| P6-10 | **来源 C：参数邻域 + 推荐参数**：网格 rebalance×top_n=15 点取稳健区间中点；阈值 ×0.8/×1.2 邻域生成变体 | P6-9 | ✅ 2026-12-01：扫描/推荐已上线；`--source neighbourhood --strategy <id>` 生成 ±20% 变体（6 条，2 条过门槛） | 1 天 |
| P6-11 | **来源 D：反向构造画像**：最好/最差那一期持仓的市值/PE/换手分位 → 反推条件 | P6-9 + P6-12a | ✅ 2026-12-01：`--source profile --strategy <id> [--best]`；无持仓落库或样本 <5 只时明确拒绝 | 1 天 |
| P6-12 | ~~来源 E：主题驱动~~ **已下线（2026-12-01）**：报告 scope 多为"大盘/情绪"，从正文猜行业等于把话题当信号；代码与 CLI 已移除，唯一产出 `e-4c2d032090` 转 paused | — | 不再实现 | — |
| P6-12a | **D 的前置**：把回测每期持仓（`periods[].holdings`）落库 | P6-0 | ✅ 2026-12-01：`strategy_runs.periods_json`，周度批次与单条重跑都会写 | 0.5 天 |
| P6-10b | **数据指纹**：`fingerprint.window()` 记录扫描/回测的数据版本；指纹不一致标 `stale` 并提示重扫 | P6-10 | ✅ 2026-12-01：同一窗口整数和摘要（浮点 SUM 不稳定，实测两次摘要不同）；低波红利两次回测同一窗口出现 230 vs 100 笔成交，已能检测 | 0.5 天 |
| P6-15 | **自动更新（晋级/降级）**：`strategies.watch_since` 记观察起点；`strategy/lifecycle.py` 每周自动跑——观察满 4 周且仍过门槛 → champion；champion 最近一次不过门槛 → 降回 watch；每次状态变化写 `strategy_events`（actor=auto:lifecycle） | P6-14 | ✅ 2026-12-02：本地实跑 12 条观察（7 条等待中、其余无成绩或未过门槛），0 晋级 0 降级；`GET /api/strategies/{id}/events` 可查 | 0.5 天 |
| P6-14 | **周度自动生成**：`scripts/weekly_cycle.py` = 重跑既有 + 生成 5 条因子组合（跳过已入库）+ 回测 + 过门槛转观察 + 去重；候选池 ≥80 时本周不生成 | P6-9 | ✅ 2026-12-01：本地实跑通过（2 条生成 → 1 条过门槛 → 去重 pause 2 条）；已替换周六 09:00 定时任务 | 0.5 天 |
| P6-13 | **来源 F：AI 自构建**：模型读「策略库 + 记忆 + 技能 + 因子库 + 字段目录」产出严格 JSON，一轮生成统一回测，条件 hash 去重，`origin=ai_composed` 留档 | P6-9 + P7 记忆 + 技能层 | ✅ 2026-12-01：真实模型跑通 3 条（盈利加速确认 / 资金流趋势共振 / 利润率扩张稳健成长）；假字段与无失效条件全部拒收；**模型输出不保证跨次一致**，靠 hash 去重 + 人工复核 | 1.5 天 |

### 2.4 预注册门槛（写进代码常量，不事后改）

```python
CHAMPION_GATE = dict(
    watch_weeks=8,                    # 至少在 watch 观察 4 周
    oos_excess_cagr_pct=0.0,          # 最近 12 个月超额年化 > 0
    max_drawdown_pct=-25.0,
    hit_rate_pct=50.0,
    corr_with_champions=0.8,          # 与任一 champion 日收益相关 < 0.8
    slippage_20bp_positive=True,      # 滑点 5→20bp 仍为正
    neighbourhood_positive=0.8,       # 阈值 ±20% 的 5 个点里 ≥4 个超额为正
)
RETIRE_RULE = dict(
    losing_weeks_in_row=12,           # 连续 12 周跑输基准
    drawdown_breach_pct=-30.0,
    bottom_quartile_weeks=12,         # 连续 12 周排在后 25%
    min_judged_weeks=8,               # 不够 8 周不下淘汰结论
)
```

**展示与决策分离**：每周排名只用于展示；状态变更只能走上面两张表 + 人工确认。否则"每周重排就换人"等于追涨杀跌。

### 2.5 数据模型（草案）

```sql
strategies(
  id TEXT PRIMARY KEY,            -- 如 low-volatility / cand-20261205-3
  name TEXT NOT NULL,
  query_json TEXT NOT NULL,       -- 与预设同格式的 ScreenQuery
  params_json TEXT,               -- rebalance / top_n / slippage_bps
  source TEXT,                    -- preset | factor_combo | neighbourhood | template | manual
  status TEXT NOT NULL,           -- candidate | watch | champion | retired | paused
  created_at TEXT, promoted_at TEXT, retired_at TEXT,
  retire_reason TEXT, notes TEXT
)

strategy_runs(
  id INTEGER PRIMARY KEY,
  strategy_id TEXT NOT NULL,
  batch_id INTEGER,               -- 对应 preset_batches
  start TEXT, end TEXT,
  metrics_json TEXT,              -- periods/超额/回撤/胜率/仓位/换手
  nav_json TEXT,                  -- 日收益序列，用于相关性去重
  rank INTEGER, created_at TEXT
)
```

`preset_batches` 保留为"批次主表"；`strategy_runs` 是"某策略在某批里的成绩"。

### 2.6 API 与 UI 草案

```
GET    /api/strategies?status=           列表（含最近一次指标 + 连续周数）
POST   /api/strategies                   新建（条件 JSON 或自然语言）
POST   /api/strategies/{id}/run          单策略回测
POST   /api/strategies/{id}/status       状态变更（必须带 reason）
POST   /api/strategies/{id}/clone        克隆为候选
GET    /api/strategies/suggestions       本周建议晋级 / 淘汰清单
POST   /api/strategies/rank              触发全量重排（复用 ranking.run_all）
```

UI：策略回测模块新增「策略库」tab（表格 + 状态操作 + 建议清单），选股页预设按钮只显示 champion。

### 2.7 风险与护栏

| 风险 | 表现 | 对策 |
|---|---|---|
| **过拟合**（最大） | 换区间就跑输 | 留出区间（最近 12 个月不参与选参）+ 邻域稳健 + 观察期 |
| **多重检验** | 生成 50 个候选总有几条好看 | 门槛随 N 收紧（|t| / 超额阈值按批次数上调），记录生成总数 |
| **幸存者偏差** | 面板无退市清算，回测高估 | 结论里写明；不据此做"长期有效"的断言 |
| **相关性/拥挤** | 低波动、高股息、破净修复高度重叠 | 日收益相关 < 0.8 才收；重叠时保留超额更高的一条 |
| **追涨杀跌** | 每周重排就换 champion | 展示与决策分离 + 最短观察期 + 人工确认 |
| **时间成本** | 12 个约 1–2 分钟，50 个候选需并行 | `strategy_runs` 缓存 nav，只算新增；必要时并发 4 |

---

## 3. P7 记忆检索（3.1 完整版）

> 本节是 3.1 完整版的执行计划；验收已在 P7-8 回填 [spec.md](spec.md) 3.1。

### 3.1 完成时的样子

**A 可信可查（必须先做）**

1. 检索带 `as_of` 截止：任何一次推演 / 回放只能看到截止日之前已经做出的结论，绝不穿越。
2. 同标的检索有窗口（默认 180 天）与条数上限（3 条）；连续被证伪的结论降权，并在块里显式提示。
3. 全文检索接上 API / CLI / 运维面板：按关键词、代码、日期查历史结论，主题报告也能搜到。
4. 主题研究自动带 2 份同主题历史报告，标「历史报告（不是事实）」。
5. 每次注入的 `memory_id` 落进 `context_json`，事后能回答「这条建议当时看了哪些记忆」。
6. 注入块 ≤900 字符（≈300 tokens）；`stats.judged` 与 `agent_reviews` 一致；索引可重建、可全量补齐。

**B 可证明（等样本）**

7. 配对回放：同一批 ≥30 个上下文 + ≥30 条已判定，memory on/off 各跑一次，比较方向 Brier、仓位加权超额与安全指标，并给出 95% 区间。
8. 旧数字泄漏 0 处：报告里的数字逐条与快照对账。

> 3.1 已改 ◐：A 档已落地；P7-6 的 live 配对要等样本，通过后改回 ✅。

### 3.2 现状与缺口

> 以下是 P7 开工前的缺口，留作对照：P7-0 ~ P7-8 已落地（2026-11-28），现在只剩 P7-6 的 live 配对等样本。

已有的：`memory_index` + FTS5（trigram）；`sync()` 从 `agent_runs` / `topic_reports` 懒建索引；`for_symbol()` 取同标的最近 3 条并 join `agent_reviews`；交易员与风控负责人注入「历史结论（不是事实）」；`memory_eval.py` 做观察性对照。真实库现在索引 32 条（推演 11 / 主题 21），`agent_reviews` 已判定 12 条。

缺的：

- **没有 as-of 截止**：`for_symbol` 不接日期，历史回放会召回"未来"的结论；记忆日期取的还是 `started_at`，不是面板 `as_of`。
- **全文检索没接产品**：`search()` 只有单测，没有 API / UI；主题记忆索引了但不参与任何研究。
- **口径 bug**：`stats.judged` 查 `memory_index.outcome`，该列从未写入，恒为 0。
- **索引截断**：`sync(limit=500)` 只回看最近 500 条，更早的永远不会进索引；没有 `rebuild()`。
- **没有降权**：连续被证伪的结论和刚成立的结论一样权重。
- **评测偏弱**：只有观察性对照，没有 on/off 配对；样本只有 12 条判定。

### 3.3 任务表

| # | 任务 | 依赖 | 验收（能跑/能看） | 预估 |
|---|---|---|---|---|
| P7-0 | **口径与索引维护**：`stats.judged` 改为 join `agent_reviews`；`sync()` 分页补齐、去掉 500 截断；新增 `rebuild()` 与 `scripts/memory.py stats/rebuild` | — | ✅ 2026-11-28：`judged` 与 reviews 一致；`rebuild` 幂等；10k 条 <2 s | 0.5 天 |
| P7-1 | **as-of 截止**：`agent_runs.as_of` 新列（迁移 + 从 `context_json` 回填）；`for_symbol(symbol, as_of, window_days=180, limit=3)`；`build_context` 传面板 `as_of`；回填后 `rebuild()` 一次 | P7-0 | ✅ 2026-11-28：11-30 的结论在 `as_of=11-26` 不可见；180 天窗口过滤旧结论；旧库回填 | 1 天 |
| P7-2 | **全文检索 + 主题记忆**：`search(q, as_of, limit)` 加截止与日期衰减；`for_topic(keyword, as_of, limit=2)`；主题研究 prompt 注入历史报告 | P7-1 | ✅ 2026-11-28：`search 白酒 --as-of 2026-11-27` 只出 ≤11-27；2 字走 LIKE、4 字走 FTS5；主题注入 2 条 | 1.5 天 |
| P7-3 | **注入与预算**：分组渲染（本股历史 / 历史报告），块 ≤900 字符；`context_json.memory_ids`；交易员、风控负责人、主题研究三处注入 | P7-2 | ✅ 2026-11-28：`memory_ids` 与块一致；块 ≤900 字符；正文数字不进 prompt | 1 天 |
| P7-4 | **连续错误降权**：取最近 5 条，最近 3 条同标的判定全为「错误」→ 只注入 1 条并加警告；错误条目最多 2 条 | P7-3 | ✅ 2026-11-28：3 连错 → 1 条 + 警告；2 错 1 对 → 不警告 | 0.5 天 |
| P7-5 | **API / CLI / UI**：`GET /api/memory`、`GET /api/memory/stats`、`POST /api/memory/rebuild`；`scripts/memory.py search/stats/rebuild`；运维面板「记忆」tab | P7-3 | ✅ 2026-11-28：三个端点可用；CLI 可查；运维面板可搜「白酒」 | 1 天 |
| P7-6 | **配对评测**：`memory_eval.py --paired`，只重跑决策层，on/off 各一遍；方向 Brier、仓位加权超额、bootstrap 95% 区间 | ≥30 上下文 + ≥30 已判定 | ◐ 2026-11-28：`replay.py` + 门槛检查已就绪；真实库 12/30 上下文、0/30 判定 → live 未跑 | 2 天 |
| P7-7 | **测试与性能**：as-of、窗口、降权、中文检索、主题注入、rebuild、预算；1000 条索引 p95 | 贯穿 | ✅ test_memory 15 + test_replay 4；1000 条 p95 2.6 ms；全量 301 绿 | 0.5 天 |
| P7-8 | **文档与口径**：DESIGN 记忆节、USAGE 的 CLI/API/配置、spec 3.1、goat 3.1、CHANGELOG | P7-5 | ✅ DESIGN / USAGE / spec / goat / CHANGELOG 已同步 | 0.5 天 |
| P7-9（可选） | **同行业补位**：同标的不足 3 条时，取同行业其他标的的结论补 1–2 条，标「同行业对照，不是本股历史」 | — | ✅ 2026-11-28：默认关（`MEMORY_PEER_ENABLED=false`）；打开后 ≤2 条；单测覆盖 | 1 天 |

### 3.4 检索规则（定稿）

| 场景 | 键 | 截止 | 窗口 | 条数 | 标注 |
|---|---|---|---|---|---|
| 单股推演 | `symbol` 精确 | `as_of <= 面板日` | 180 天 | 3 | 历史结论（不是事实） |
| 主题研究 | `topic` / `title` 子串 | `as_of <= 面板日` | 365 天 | 2 | 历史报告（不是事实） |
| 人工全文检索 | FTS5 trigram + LIKE | 可选 `as_of` | 不限 | 20 | 原始记录 |
| 回放 | `symbol` | `as_of <= 回放日` | 180 天 | 3 | 同上 |

排序：`as_of DESC, id DESC`；同分固定 `id`，保证可复现。主题块按 `as_of DESC`，同主题优先。
预算：整块 ≤900 字符；超了先丢最旧条目，再截标题到 30 字，**日期 / 裁定 / 事后判定永远保留**。

### 3.5 数据模型（增量）

```sql
-- 记忆日期改用面板 as_of，而不是推演开始日
ALTER TABLE agent_runs ADD COLUMN as_of TEXT;

-- 检索索引：只加查询需要的，不引入可变状态
-- stale 由 agent_reviews 派生，rebuild 不会丢状态
CREATE INDEX IF NOT EXISTS idx_memory_kind_asof ON memory_index(kind, as_of DESC);
```

`context_json.memory_ids` 随上下文落库，不改表结构。

### 3.6 风险与护栏

| 风险 | 表现 | 对策 |
|---|---|---|
| 前视 | 回放召回「未来」结论 | `as_of` 截止 + 单测钉住 |
| 锚定 | 模型照抄旧裁定 | 只给日期 / 裁定 / 事后，不给正文数字；P7-6 检查仓位与错误旧结论的相关性 |
| 污染 | 主题 / 同行业被当成本股事实 | 分组标题分开；同行业默认关；≤2 条 |
| 陈旧 | 2024 年结论影响 2026 年 | 180 天窗口；连续错误警告 |
| 成本 | prompt 变长 | 900 字符预算；超了先丢旧条目 |
| 索引漂移 | 源表改了索引没变 | 源表单一真相；`rebuild` + 幂等 `sync` |

### 3.7 顺序与排期

```
P7-0 → P7-1 → P7-2 → P7-3 → P7-4
                      ├→ P7-5 → P7-7 / P7-8（随每步）
                      └→ P7-9（可选，默认关）
P7-6 ← ≥30 上下文 + ≥30 已判定（决策层 replay 已就绪；完整 P2-5 仍待做）
```

A 档（P7-0 ~ P7-5、P7-7、P7-8）约 **6.5 天**，可与 P6 并行（不共享文件）；B 档（P7-6 live）+2 天，等样本。goat 3.1 已改 ◐，P7-6 通过后改回 ✅。

---

## 4. P8 经验记忆（工具已交付，真实评测待样本）

### 4.1 目标与边界

把复盘 / 策略验证 / 因子复核里的教训变成**结构化经验卡**，只在**作出新决策**时召回。3.1 是“这只票的历史”，3.1.1 是“这类情形通常错在哪”；3.0 技能是人写的纪律，经验卡是从结果里长出来的候选规则。P8-0 只做“表 + 抽取 + 影子召回”，**不改任何 prompt**。

### 4.2 任务表

| # | 任务 | 依赖 | 验收（能跑/能看） | 预估 |
|---|---|---|---|---|
| P8-0 | **影子召回**：`experiences` / `experience_recalls` 两张表；从 `agent_reviews` 规则抽取（逆风加仓 / 强市空仓 / 超买追多）；推演开始时只记录 `injected=0` | — | ✅ 2026-11-28：`test_experience.py` 5 条；`scripts/experience.py extract/stats/recalls` 可跑；真实库 0 张（T+20 未到） | 1.5 天 |
| P8-1 | **证据门槛与人工确认**：≥3 条独立证据、`POST /api/experiences/{id}/status`（必须带 reason）、运维「经验」tab、证据明细 | P8-0 | ✅ 2026-11-28：状态机白名单；2 条证据升 active 返回 400；3 条 + reason 才生效；退役后不进召回；8 条测试 | 2 天 |
| P8-2 | **决策注入**：交易员 / 风控负责人 top 2、≤300 字符、与 3.1 分块、`experience_ids` 落库、冲突卡片同时展示 | P8-1 | ✅ 2026-11-28：active 卡独立注入；报告头「经验 N 条」；3 条测试（render/交易员 prompt/报告头） | 1 天 |
| P8-3 | **评测与毕业**：影子精确率报表、experience on/off 配对、经验固化为 skill/guard 后退役 | P8-2 + ≥30 判定 | ◐ 2026-11-28：`evaluation()` / `graduate()` / `paired` 已就绪；3 条召回单测 100%；真实库无 active、0 判定 → live 未跑 | 1.5 天 |

### 4.3 第一版为什么只记录、不注入

- 真实库现在只有 12 条已判定、**0 条 T+20**；这时候抽卡本身就是低统计功效的；
- 影子召回不改任何决策，却能先回答“召回的卡准不准、覆盖多少”；
- candidate 永不进 prompt；P8-1 人工确认后才 active，P8-2 才注入；P8-1 已落地，注入已打开（仅 active）。

---

## 5. P9 策略组合（多子策略，占位待实现）

> **状态：占位。** 策略回测模块已加「组合（占位）」tab，页面写明缺什么；
> 下面 P9-0~P9-3 全部未开始，先不动代码。

### 5.1 想法

单个子策略的收益高度依赖"这段时间恰好适合它"。把多个**弱相关**的子策略组合，理论上能
降低路径依赖、提高夏普。但组合不是免费午餐——先判断可行，再动手。

### 5.2 可行性判断：可行，但有五个前提

| 前提 | 现状 | 缺口 |
|---|---|---|
| ① 要有**日收益序列** | `strategy_runs` 只存 metrics（超额/回撤/胜率） | **没存 nav**，算不了组合曲线与相关性 |
| ② 要有**主日历** | 子策略周期不同（短线 3 日 / 中线 10 日 / 长线 20 日） | 组合层必须先定"多久调一次"，否则现金流打架 |
| ③ 要处理**持仓重叠** | 5 个策略各选 10 只，可能 12 只重复 | 没有重叠率统计；权重规则（加成/去重）未定 |
| ④ 费用会**相加** | 换手 8,000%/年 × 组合 | 组合的换手可能比任一子策略都高 |
| ⑤ 相关性必须**前置去重** | 低波 + 红利 + 破净 高度相关 | 没有相关性矩阵，可能组合出"同一个策略三份" |

结论：**可行，但 P9-0（存收益序列 + 相关性矩阵）必须先行**，否则组合只是拍脑袋加权。

### 5.3 最小可行路径

| # | 任务 | 依赖 | 验收 | 预估 |
|---|---|---|---|---|
| P9-0 | **存收益序列 + 相关性**：回测结果把日收益写进 `strategy_runs.nav_json`；算两两相关与持仓重叠率 | — | 任意两条策略能给出相关系数与"同期持仓交集"；相关 ≥0.8 的标 `duplicate` | 0.5 天 |
| P9-1 | **组合定义 + 离线检验**：`portfolio(id, name, members[{strategy_id, weight}], main_rebalance, max_positions)`；先用已存日收益做"收益加权"近似（等权 / 反波动率），不建新引擎 | P9-0 | 输出「组合 vs 最好单策略 vs 等权全策略」三条曲线 + 夏普/回撤/换手 | 1 天 |
| P9-2 | **组合回测引擎**：主日历上合并子策略信号 → 去重 → 权重分配 → 复用现有撮合与费用 | P9-1 | 组合回测可跑，且与离线加权的差异能解释 | 2 天 |
| P9-3 | **UI**：策略库加「组合」tab（成员权重、曲线对比、成员相关性） | P9-2 | 页面上能建组合、改权重、看对比曲线 | 1 天 |

### 5.4 判定标准（事先写死，不事后改）

- 组合夏普 ≥ **最好单策略夏普 × 1.1**，且最大回撤 ≤ 成员回撤中位数；
- 成员两两相关 **< 0.8** 才有意义（≥0.8 视为同一策略，只留一条）；
- 组合换手 ≤ **成员换手之和的 60%**（否则分散化收益被费用吃掉）；
- 两年窗口超额 > 0 才进观察（单看一年会被峰值骗，见 P6 的教训）。

### 5.5 风险

| 风险 | 表现 | 对策 |
|---|---|---|
| **权重就是参数** | 优化权重 = 又一轮过拟合 | 只用等权或反波动率，不做最优权重搜索 |
| **相关性漂移** | 危机时相关性一起升高 | 每月重算相关性，骤升时降权 |
| **幸存者偏差不变** | 组合层不会自动修正 | 结论里照旧声明 |
| **样本区间不齐** | 子策略起止日不同 | 组合只用成员公共区间，且 ≥1 年 |
| **组合≠分散** | 三个低波策略 ≈ 一个低波策略 | P9-0 的相关性矩阵是准入门槛 |

> 顺序建议：先做 P6-10（周期扫描）再进 P9——**周期都没定对，组合的基准就不成立**。

---

## 5A. P10 整体研究与出手闸门

> **已交付**：扫描、确定性闸门、六角色报告、展示与复盘入口。个股侧硬拦截暂缓；今日推荐独立展示策略信号。下表是验收清单，不是全部待开发。
> 目标与验收见 [goat.md](goat.md) 1.4 / 2.7，详细公式与数据模型见 [spec.md](spec.md) §1.4 / §2.7。
> 关键约束：整体研究只给方向，不推个股；闸门只拦“新开多头”，不拦研究、卖出、止损、回测。

### 5A.1 已拍板的范围

| 项 | 决定 |
|---|---|
| 子主题 | 大盘 1 + 情绪 1 + 风格 6（大盘/小盘/价值/成长代理/红利/低波） |
| 行业 | 只取 5 个：申万一级 31 行业，按当日净流入/流出的绝对值取前 5 |
| 题材 | 不纳入整体研究；题材只在单主题研究中回答 |
| 个股 | **不给具体股票**；主题行只提供下钻入口 |
| 时间 | 1–3 个月为主判断；1–4 周给触发/证伪 |
| 产品 | 主题页内二级 tab：`单主题研究 / 整体研究` |
| 闸门 | 主题侧确定性输出 `open/selective/closed`；只有通过且主题在白名单，个股策略才能新开/加仓 |

### 5A.2 任务表

> 进度：P10-0/1/2/3/4 第一版、P10-6 的复盘 API/UI 已落地；P10-5 个股侧硬拦截暂不启用（`screener` 保留研究标注，今日推荐留存闸门快照）；P10-7 文档收尾待补；P10-8 未做。

| # | 任务 | 依赖 | 验收（能跑/能看） | 预估 |
|---|---|---|---|---|
| P10-0 | **口径与 fixture**：把行业 `flow_shock`、6 类风格、闸门权重/阈值写成常量；在 `data/` 造可手算的小面板 fixture | — | 每个公式有手算样例；口径改动必须单独提交并写原因 | 0.5–1 天 |
| P10-1 | **确定性扫描器**：`overall/scan.py` 输出大盘/情绪/风格/行业 Top5 共 13 行（缺数据可少）；`GET /api/research/overall/context` 不调模型 | P10-0 | context ≤2 s；13 行或缺口明确；连跑三次顺序一致；未来函数用例全绿 | 2 天 |
| P10-2 | **闸门引擎 + 存储 + API**：`overall/gate.py`、`overall/gate_store.py`、`gate_states` / `gate_checks`；`/gate/latest`、`/gate/check`；缺数据/过期 fail-closed | P10-0/P10-1 | `open/selective/closed` 三组 fixture；4 条硬否决各 1 例；`sell` 永远放行；`gate_checks` 有记录 | 1.5 天 |
| P10-3 | **整体报告（有界多智能体）**：4 个领域角色并行（大盘/情绪/行业/风格）+ 风险审查（只能降级）+ 配置经理（只引用 13 个 id）+ 确定性 finalizer；SSE、取消、缓存、快照/指纹、数字审计、结构化 watching；模型不得改闸门 | P10-1/P10-2 | 5–7 万 tokens、3–5 分钟；`themes` 数量/种类正确；`gate` 与数据库一致；无个股代码/名称；角色失败可降级不空壳 | 3–4 天 |
| P10-4 | **UI**：主题页加 `整体研究` tab；闸门横幅、13 行总表、4 个领域角色 + 风险 + 配置经理的角色卡、买入/回避、风格、三情景、缺口、报告历史 | P10-2/P10-3 | 切 tab 不丢状态；`closed` 明确显示“禁止新开仓（可卖出）”；表格可按 kind/rating 过滤 | 2 天 |
| P10-5 | **个股策略接入**：`picks` 生成前过滤；`paper buy/from-run` 新开/加仓过闸门；`screener` 加 `executable`；选股/个股/模拟盘显示同一徽章 | P10-2 + 2.6（若已建） | `closed` 时 picks 空清单+原因、paper buy 409、paper sell 成功；`selective` 白名单外拒绝 | 1.5 天 |
| P10-6 | **复盘**：`gate_reviews` 记录 T+5/T+20；`false_open` / `false_closed`；样本 <20 只展示 | P10-2/P10-3 | fixture 手算一致；`/api/research/gate/history` 可见；不自动改阈值 | 1 天 |
| P10-7 | **文档 + 真实面板验收**：README/USAGE/spec/goat 同步；全量 pytest + 前端 build + 一次真实整体报告 | 全部 | `pytest` 全绿、build 通过、真实报告可打开、闸门能拦截一次模拟买入 | 1 天 |
| P10-8 | **（可选）真成长数据**：补财报增速后把“成长代理”换成真成长；否则保持代理并显式声明 | P10-1 | 有/无财报两套 fixture；报告不把代理写成事实 | 1–2 天 |

### 5A.3 执行顺序

```text
P10-0 口径
  → P10-1 扫描器（先能跑出 13 行）
  → P10-2 闸门（先能拦/放，不依赖模型）
  → P10-3 报告（模型只解释，不改闸门）
  → P10-4 UI
  → P10-5 个股策略接入
  → P10-6 复盘
  → P10-7 文档与真实面板
```

- **P10-2 必须在 P10-3 前**：闸门是硬前置；模型失败不能导致“没有闸门所以放行”。
- **P10-5 不能绕过 P10-2**：任何新开仓入口只调 `gate.check`，不各自复制阈值。
- **P10-8 不阻塞前七项**：第一版明确写“成长代理”，不伪装成真成长。

### 5A.4 数据模型与 API（草案）

```sql
overall_reports(
  id, as_of, model, regime, markdown, report_json,
  snapshot_json, snapshot_digest, number_audit_json,
  prompt_tokens, completion_tokens, gate_id, created_at
)

gate_states(
  id, as_of, status, score, allowed_json, position_cap_pct,
  reasons_json, snapshot_digest, report_id, created_at, expires_at
)

gate_checks(
  id, gate_id, requested_kind, requested_key, action,
  allowed, reason, created_at
)

gate_reviews(
  id, gate_id, as_of, t5_return, t5_drawdown, t20_return,
  false_open, false_closed, created_at
)
```

```text
GET  /api/research/overall/context
POST /api/research/overall
GET  /api/research/overall/stream
GET  /api/research/overall/reports
GET  /api/research/overall/reports/{id}
GET  /api/research/gate/latest?refresh=true
POST /api/research/gate/check
GET  /api/research/gate/history
```

- `overall_reports` 最多保留 50 份；`gate_states` 每交易日一条当前，历史保留。
- `gate_id` 写进买入决策/模拟盘记录，事后能回答“当时闸门是什么状态”。

### 5A.5 预注册门槛（不事后改）

```python
INDUSTRY_TOP_N = 5
GATE_SELECTIVE_SCORE = 45
GATE_OPEN_SCORE = 65
GATE_SELECTIVE_CAP_PCT = 50
GATE_OPEN_CAP_PCT = 80

GATE_WEIGHTS = {
    "trend": 0.30,
    "breadth": 0.20,
    "liquidity": 0.15,
    "sentiment": 0.15,
    "risk": 0.20,
}
```

- 行业：申万一级，`net_flow_yi = sum(当日映射到该 SW1 的个股 moneyflow)/1e4`，`flow_shock=abs(net_flow_yi)`，按 `flow_shock` 取前 5。
- 整体研究不做题材行；题材只在单主题研究中回答。
- 硬否决：沪深300 < MA20 且站上 MA20 比例 <30%；跌停 >50；成交额/20 日均额 <0.65；两融 5 日 < -5%；数据过期。
- 阈值变更必须单独提交，写明原因；不允许“这次先放宽”。

### 5A.6 不做

- 不做全概念/全行业覆盖排名；整体研究不做题材行，题材只在单主题研究中回答。
- 不做个股推荐清单；整体研究里的 `buy/avoid` 只能引用主题 id。
- 不做自动下单；闸门只影响模拟盘/今日推荐/个股策略的新开仓。
- 不让模型修改闸门、阈值、白名单；模型失败时闸门仍由规则生成。
- 不用闸门拦卖出/止损/研究/回测；回测不模拟闸门，报告里注明。

### 5A.7 风险与验收命令

| 风险 | 表现 | 对策 |
|---|---|---|
| 闸门过拟合 | 回测里很准，实盘一开就错 | 阈值预注册；T+5/T+20 复盘；样本 <20 不下结论；先跑纸面 |
| 假 open / 假 closed | 数据滞后或缺失仍放行 | fail-closed；`as_of` 必须等于最新交易日；硬否决优先 |
| 白名单过窄 | 永远不能买 | `open` 也保留白名单；按评分/评级生成；可人工复核但需留痕 |
| 风格代理误导 | 把“成长代理”当成长 | 报告显式写“代理”；P10-8 补真财报后才改口径 |
| 模型绕过闸门 | 报告写“可以买”但闸门 closed | 闸门先算；报告 `gate` 与数据库不一致直接拒收/纠正 |

验收命令：

```powershell
# 后端
..\.venv\Scripts\python.exe -m pytest backend/tests -q
# 前端
node node_modules\vue-tsc\bin\vue-tsc.js --noEmit
node node_modules\vite\bin\vite.js build
# 手工
# 1) /api/research/overall/context 看 13 行
# 2) /api/research/gate/latest 看 open/selective/closed
# 3) 造 closed，调 /api/research/gate/check?action=buy 应拒绝；action=sell 应放行
```

---

## 5B. P11 今日复盘

> **已交付**：研究第三个 tab、六角色生成、缓存、SSE 与盘后任务链。下表保留验收项；昨日对照仍需下一交易日真实数据验证。
> 目标与 schema 见 [spec.md](spec.md) §1.3.1。

### 5B.1 目标

每个交易日收盘后，快速回答：

```text
今日总结
→ 大盘 / 情绪 / 风格 三块状态
→ 板块分析
→ 操作建议
→ 明日观察
→ 昨日观察对照（最后）
```

第一版**不做**：

- 不并入主题页；
- 不照搬整体研究的 13 行总表/三情景；
- 不显示「是否值得出手」；
- 不做个股侧硬拦截。

但**要做**有界多智能体（4 领域 + 风险 + 日报主编）。

> 进度（2026-11-30）：P11-0/1/2/3/4/5/6 已完成——`app/daily/`、`/api/daily/*`、6 角色、快照/审计/SSE、独立 `DailyReviewPanel`、`daily_chain.py` 已切到 P11；旧版大盘复盘卡片已删除；真实日报 #33 已生成，昨日对照完成（0/2），后端 330 passed、前端 build 通过。P11-7 角色/成本调优继续按需。

### 5B.2 任务表

| # | 任务 | 依赖 | 验收 | 预估 |
|---|---|---|---|---|
| P11-0 | **口径与 schema**：固定三状态、板块、action、watching、yesterday_review 字段；准备 fixture | — | schema 文档 + fixture；三状态无评级字段 | 1 天 |
| P11-1 | **日报扫描输入**：复用 `overall/scan.py`，压成日报所需的大盘/情绪/风格/申万一级板块切片 | P11-0 | `/api/daily/context` 或内部 context 稳定；不调模型 | 1.5 天 |
| P11-2 | **有界多智能体日报**：4 个领域角色并行（大盘/情绪/风格/板块）+ 风险审查 + 日报主编；确定性 finalizer；一次修复/规则 fallback/数字审计 | P11-1 | 2–3 万 tokens、2–3 分钟；角色失败可降级；三状态/板块/action 结构正确 | 3 天 |
| P11-3 | **存储/缓存/SSE**：复用 `topic_reports` 固定主题；SSE 角色/阶段/取消；同 as_of 缓存 | P11-2 | 同 as_of 命中缓存；force 才重算；可取消 | 1.5 天 |
| P11-4 | **昨日对照放最后**：只对照上一交易日；prediction/trigger 分开；无下一日待验证 | P11-2 | 报告末尾有 yesterday_review；不混入命中率 | 1 天 |
| P11-5 | **研究第三 tab**：`DailyReviewPanel.vue` 挂到 `TopicSection`；今日总结、三状态、板块、操作、明日观察、昨日对照折叠；大盘页只留入口 | P11-2/3 | 研究 tab；不新增一级导航；不显示闸门授权 | 2.5 天 |
| P11-6 | **兼容 API + 测试 + 文档 + 真实面板** | 全部 | 旧 `/api/topics/today` 可用；全量 pytest/build；真实日报 | 1 天 |
| P11-7 | **角色/成本调优**：角色 prompt、token 上限、失败降级、SSE 进度 | P11-2 | 6 角色稳定；成本/延迟有上限；可复现 | 1.5 天 |

### 5B.3 API 与数据

```text
GET  /api/topics/today            # 兼容旧入口
POST /api/topics/today            # 兼容旧入口
GET  /api/daily/stream            # SSE 生成
GET  /api/daily/reports
GET  /api/daily/reports/{id}
```

- 第一版继续复用 `topic_reports` 固定主题 `今日市场情绪与所处阶段`，不新建表、不迁移历史。
- 新字段 `today_summary / market_state / sentiment_state / style_state / sectors / action / watching / yesterday_review / agents / fallback` 放 payload。
- 复用 `snapshot_json` / `snapshot_digest` / `number_audit_json`。

### 5B.4 验收顺序

```text
P11-0 schema
  → P11-1 context
  → P11-2 多智能体生成
  → P11-3 缓存/SSE
  → P11-4 昨日对照
  → P11-5 前端
  → P11-6 兼容/测试/真实面板
```

验收命令：

```powershell
..\.venv\Scripts\python.exe -m pytest backend/tests -q
node node_modules\vue-tsc\bin\vue-tsc.js --noEmit
node node_modules\vite\bin\vite.js build
```

### 5B.5 风险

| 风险 | 对策 |
|---|---|
| 三状态互相矛盾 | 三块都从同一份确定性扫描出发；角色只解释，不各自造数 |
| 日报变成整体研究全文 | 日报固定五段 + 昨日对照；不复制 13 行全表 |
| 昨日对照抢在开头 | schema/render 都把 `yesterday_review` 放最后 |
| 规则 fallback 冒充正常报告 | 存 `fallback=true`，前端显示 badge |
| 多智能体角色跑偏 | 日报主编只能引用四份角色结论；finalizer 校验三状态/板块/action |
| 模型复述原始统计 | prompt 结论优先；数字审计；正文控制长度 |
| 旧历史混用 | 旧 `/topics/today` 继续可读；新报告带 schema/口径标记 |

---

## 5C. L2-2.6 今日推荐（首版已实现）

口径与验收见 [spec.md](spec.md) §2.6。只展示策略信号与原始历史，不做推荐效果验证、不接入盘后任务链，也不启用 P10 个股硬拦截。

| 编号 | 实现 | 交付检查 |
|---|---|---|
| PICKS-0 | 核对交易日历、策略批次和面板数据；确定 SQLite schema 和测试数据 | 依赖缺失有明确状态 |
| PICKS-1 | 实现资格筛选、当日快照、去重与配额、原子冻结清单；接生成和单日查询 API | 无正式策略也能成功返回有原因的空清单；幂等并保留历史证据 |
| PICKS-2 | 查询近 5 个推荐日的原始清单 | 不重算，保留未生成日与空清单 |
| PICKS-3 | 独立页面，展示当期卡片及可展开的 5 日历史 | 默认可见理由、操作建议和模式；无真实历史时显示实际状态 |
| PICKS-4 | 手动生成，不接入盘后复盘或任务链；同步 README / USAGE / DESIGN | 跑后端测试与前端构建；用真实面板核查手动生成与清单展示 |

## 5D. 进化层 P3/P4（以后再做）

> 状态：P0–P2 已落地（2026-12-01）——类型化 `attribution.codes`、退出后 T+5/T+10 反事实、paper→经验卡（3 账或 3 个不重叠周）、`paper_param.limit_pct` 提案注入自适应候选池。
> 本节只记后续，**不排期**；建议 P2 跑满 4–6 周、有 ≥20 条独立经验证据后再开。

### 5D.1 前置与边界

- 前置：P2 的卡片/提案状态可查、回滚可复现；`experiences` 里 `source='paper'` 的卡有足够独立证据；回测引擎支持 `fill="close"`。
- 不做：自动改写核心 skill 正文；把组合层经验注入个股推演 prompt；无闸门的 LLM 自由改参数。
- 总开关：`EVOLUTION_ENABLED`（未建，EVO-P3-0 一并加），关闭时不生成新提案、不应用新参数，但保留已有审计。

### 5D.2 任务表

| # | 任务 | 依赖 | 验收（能跑/能看） | 预估 |
|---|---|---|---|---|
| EVO-P3-0 | **模块参数注册表**：`module_params(module, key, value_json, version, status, proposal_id, effective_from, expires_at)`；读方抽象 `evolution.params.active(module, key, default)`；先接回测默认值（止损/行业上限/现金缓冲/调仓周期）与 Ops 告警，不接实时信号 | P0–P2 + 回测 `fill=close` | 参数有界、有到期日；5–10 条代表策略两窗口中位数改善才生效；20 个交易日后不达标自动回滚；关闭总开关后行为回到默认 | 2 天 |
| EVO-P3-1 | **paper 参数扩展**：`stop_loss / take_profit / sector_cap / rebalance` 以 policy spec override 形式生效，影子版本保留原 profile，做同策略单变量 A/B | EVO-P3-0 + 现有 `paper_trials` | 同一策略只差一个参数，跑满 20 日给出配对差；不通过不改版本；回滚后卡片/提案状态一致 | 1.5 天 |
| EVO-P3-2 | **策略先验**：`strategy_priors(key, value_json, status, evidence, expires_at)`，只调策略库排序/种子选择，权重有界（如 ±10%），不碰实时选股 | EVO-P3-0 + P6 策略库 | prior 生效前后同一批策略排名可对比；样本外两窗口改善才生效；90 天衰减/过期 | 2 天 |
| EVO-P4-1 | **skill 附注**：`skill_notes(role, text, version, status, evidence, expires_at)`；`skills.prompt_suffix(role)` 合并 active 附注，`skill_calls` 记录带附注版本；只给 `trader / risk_manager / topic / screener` | P2 + EVO-P3 验证器 | 附注有证据、有 60 天过期；`agents/replay.run_paired` ≥30 条样本或影子精确率不降；跑不赢自动退役 | 2 天 |
| EVO-P4-2 | **提案看板与溯源链**：lesson → card → proposal → 模块版本 → 下游指标；展示生效前后对比、回滚按钮、全局预算（每模块每 20 日 ≤1 次、每月提案上限） | EVO-P3-0/EVO-P4-1 | 任一参数/skill 变更可一键回溯到原始 paper 日；越预算时拒绝执行；回滚有记录 | 1–1.5 天 |
| EVO-P4-3 | **（可选）LLM 提议器**：只读卡片/证据/当前参数，输出 strict JSON 提案；必须走 EVO-P3 的验证器，不允许直接写库 | P2 卡片 + EVO-P3 验证器 | 非法 JSON/越界参数直接拒绝；提案与规则生成走同一张表、同一门槛 | 2–3 天 |

### 5D.3 顺序与验收命令

1. EVO-P3-0 → EVO-P3-1（先参数、后 paper 覆盖）→ EVO-P3-2（先排序、后策略库）。
2. EVO-P4-1 必须在 EVO-P3 的验证器跑通之后；EVO-P4-2 随 EVO-P3-0 一起做最小版；EVO-P4-3 最后。
3. 每阶段验收：`pytest backend/tests -q` 全绿；`python scripts/evolve.py list` 能看到提案/回滚；真实面板跑一次「观察→提案→生效→回滚」闭环。
4. 论文级结论暂不追求：5 本账的样本只支撑执行/组合层规则，alpha 类先行只进候选。

## 5E. 交易决策链接入（前两层已接入回测，模拟持仓侧待办）

按依赖推进，复用已有选股、个股推演和模拟执行；不把 P10 闸门已展示算作硬拦截已完成，也不依赖 P9 多子策略组合先上线。完整契约与用例见 [交易决策链](spec.md#交易决策链)。

- [x] **固定基线与截面**：固定 / 动态预算、事后等平均仓位参照、逐期原始名单和数据缺口均已接入；真实面板回放口径与样例见 [DESIGN.md §9](DESIGN.md#9-回测)。
  - **交付边界**：此项及固定/动态预算的基线比较归「策略与回测」，到前两层为止。以下三项归「模拟持仓」：复用前两层快照，补齐后两层并模拟执行；不在回测页面另建 Agent 决策或账户组合功能。
- [ ] **接入个股意向**：同时覆盖候选和已有持仓，留存 Agent 理由、失效条件及决策时可见的证据；允许全部放弃，重放不重新询问模型。
- [ ] **组合构建与模拟执行**：先用确定性规则生成目标权重，再按差额模拟执行；覆盖禁止加仓、同行业集中、允许留现金及无法卖出四种情况，分别记录目标和实际持仓。
- [ ] **分层评估**：运行 spec 的四组对照和等平均仓位参照，分别报告仓控与 Agent 的贡献；未取得对照结果前不宣称有增益。

## 6. 承接旧阶段的未完成项

| # | 任务 | 卡在哪 | 预估 |
|---|---|---|---|
| P2-5 | 离线回放引擎（固定上下文、temperature 0、配对 bootstrap） | 需要 30–50 个历史决策上下文；现在 15 次推演 / 12 条已判定 | 2 天 |
| P4-4 | 技能锦标赛与晋级记录（原 P2-6：1 champion + ≤2 challengers） | 依赖 P2-5 | 1.5 天 |
| P4-1 | 候选生成器（因子组合 → 打分 → 条件 → 回测 spec） | **与 P6-2 是同一件事**，做 P6-2 时一并完成 | 2 天 |
| P4-2 | 留出区间评估 + 晋级/淘汰留档 | 与 P6-3 合并 | 1.5 天 |
| P4-3 | 与模拟盘打通：晋级策略可"按今日信号建仓" | P6-3 + 模拟持仓 | 1 天 |
| P3-3 | 有/无记忆的配对评测（Brier + 仓位加权超额） | **并入 P7-6（§3.3）** | — |
| P5-2 | README 截图/徽章 | 无依赖 | 0.5 天 |

> 说明：P4-1/P4-2 与 P6-2/P6-3 本质是同一套东西，只是当时的阶段划分把"策略自进化"放在 M3 收尾。**现在统一归到 P6**，避免两套候选生成器。

---

## 7. 已知缺陷（明确记录）

- [ ] ECharts 键盘可达性（图表只有鼠标提示，缺 aria 与键盘导航）
- [x] 模拟盘净值跨除权日：手动账户复权估值、卖出结算与净值回放对账；自动与影子组合按因子折算等价份额，不把除权当作亏损或止损。缺因子与历史旧成交仍保留原数据限制。
- [ ] 前端单 chunk 1.34 MB，未做 code-split
- [ ] 模拟盘只有一个标的（600519）：正仓位裁定都来自 11-22 那次推演
- [ ] 复核接口（回测/因子/复盘）目前只有 API + CLI，前端没有按钮

---

## 8. 执行顺序（按依赖推进）

1. P6 先做生成器骨架与来源 B，再做画像所需的持仓落库（P6-12a）和来源 D。来源 C 用于检查参数稳健性；来源 E 先确认主题报告的行业字段。
2. P6-3/4 负责升降级建议与护栏；P4-3 接模拟盘依赖 P6-3。来源 F 等已有成功/失败素材再启动，不设固定日期。
3. P7/P8 配对评测、技能回放与 P9 组合各有样本前置；等待期间可并行推进 P10 个股入口接入设计与 P11 昨日对照验收。

## 9. 需要拍板

1. **谁有权改状态**：只你自己（人工确认后才变，推荐），还是允许"连续 12 周跑输"自动转 retired？
2. **淘汰的策略保留多久**：永久留档（推荐，只标记 retired），还是物理删除？
3. **候选生成频率**：每周自动生成 10 个，还是手动触发（省时间、也省得多重检验）？
4. **失效条件的执行方式**：`invalidation` 写进策略后，触发时是自动转 `paused` 并在周报里提示，还是只提示、由你手动停？
5. **候选扩展时机**：来源顺序见 §2.2a；是否为 C/D/E 另设 champion 样本门槛？

### 已定约束

1. **同行业补位默认开还是关** → **已定（2026-11-28）：默认关**（`MEMORY_PEER_ENABLED=false`），P7-6 证明无害后再开。
2. **记忆窗口 180 天** → **已定：180 天**；超窗只保留全文检索，不进 prompt。
3. **配对评测门槛** → **已定：≥30 条上下文 + ≥30 条已判定**。
