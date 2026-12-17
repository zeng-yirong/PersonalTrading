# CHANGELOG

按阶段记录，不按文件。每条都能对应到 `git log` 里的一次提交。

## 未发布（v0.10.1）
- 策略库界面：移除「淘汰」按钮（淘汰/暂停由系统 ladder / 相关性去重自动决定），去掉「克隆/复制」操作；保留升级、降级、用它选股、用它回测、重跑；表头与单元格对齐、操作列按钮可换行；「用它选股」把策略条件直接带到选股页签并跑当前截面。
- 今日推荐升级为「策略榜前 3 名」共同参评（按近一年中位收益排序）：候选池由 3 条策略各自靠前的候选合并/去重，Agent 一次评判；指纹记录 `strategy_ids` 与 `strategies`，缓存键按策略集合比较；页面脚注展示前 3 名及各自成绩。
- 候选→观察加速：`lifecycle.WATCH_EXCESS_THRESHOLD` 由 10% 降为 0（过门槛且超额>0 即可），ladder 新增每周每组观察名额 `WATCH_SLOTS`（短 30 / 中 40 / 长 30，`watch_slots_full`），超出按组内中位收益取前 N。
- 条件挖掘接入周度自动周期：`weekly_cycle.py` 新增 1c 步（`mine.run(limit=1000, min_t=1.5, seed=日期)`，先入池再做稳定性刷新），参数 `--mining-limit/--mining-min-t/--no-mining`；候选上限检查改为使用当下数量。
- 今日简报摘要取消 44em 限宽、两端对齐；新增条件挖掘操作说明（USAGE 新节）并补测试（条件挖掘默认跑、观察门槛与名额、今日推荐 Top3）。

- 前端工作区重构：新增只读「今日简报」首页，归并为「今日 / 行情 / 研究 / 策略实验室 / 模拟组合 + 数据与运维」；保留旧链接。个股研究和带参回测支持返回原清单、详情或筛选，浏览器前进不会重跑回测。
- 白天主题统一配色、表格、报告与图表风格，保留黑夜主题。今日总结完整显示，行情卡组间距统一；回测页移除独立仓位策略对比卡，保留市场仓位策略选择及原回测逻辑。

- 回测提速（批量路径）：新增 `backtest.service.Batch`，把与策略无关的「特征物化 / 市场预算 / 基准行情」按 (窗口, 调仓周期, 预算模式) 各算一次，批量调用传 `with_comparisons=False` 跳过 13 次对照回放，读取改走只读连接；周度批次第 ① 步从 85 分钟没跑完降到 **6 分钟**，整轮 weekly_cycle 31 分钟。手动回测行为不变。

- 批量成绩纳入周期退出规则（`exits.VERSION = exits-2026-12-05`）：全量回测、周度批次、稳定性相位批次、预设刷新、生成器回测、参数扫描统一按周期套用（短线不设、中线止损 10%、长线移动止损 15%），`strategy_runs.metrics_json` 与相位批次记录 `exits` + `exits_version`，与旧的无退出成绩可区分；策略库成绩已整批重算（批次 #9 / 相位批次 #5）。

- 导航合并与占位清理：「大盘 / 自选 / 全市场」合并为「行情」一个模块三个页签（侧边栏 10 → 8 项，自选数量显示在页签上），全市场 A 股行内新增「＋ 自选」；删除策略研究里永远不会做的「组合（占位）」页签与 `PortfolioPanel.vue`。

- 因子评估 P0（日频口径）：`execution=next_open` 成为默认（T 收盘信号 → T+1 开盘入 → T+1+h 开盘出，停牌/缺 bar 置空）；`HORIZONS` 增加 1/2 日；t 值改用 Newey-West（`lag=max(0,h-r)`）避免重叠前瞻放大显著性；新增 `namechange` 数据集并按其 `start_date/end_date` 做 as-of ST 过滤；结果显式标注 `survivorship_bias`（退市股未入库）。CLI/API 增加 `execution` 参数；全量测试 615 passed。详见 [DAILY_FACTOR_MINING_DESIGN.md](DAILY_FACTOR_MINING_DESIGN.md)

- 因子参数推荐：`library.RECOMMENDED_BY_CATEGORY` / `RECOMMENDED_BY_NAME` 按因子类型给出默认截面间隔/前瞻期（估值/质量/成长/规模 60/60，短反转 5/5，GTJA 5/10，事件 20/60 等）；因子库详情显示推荐参数，因子评估页新增「按类型填参数并筛选」下拉：选中类型后同时填充推荐参数并把评估范围限制在该类型；「全部类型」保持全量评估。全量评估仍使用一组参数，避免把不同频率强行混在一起

- 因子库详情与最新评估：表格支持点击行后**在当前行下方展开**详情；新增「最新IC / ICIR / t值 / 分层价差」列，数据来自新表 `factor_latest`（保存评估时同步写入，避免每次 meta 解析整包 IC 序列）；来源筛选/搜索保留；评估日期与推荐参数只放在详情里，不占表格列；表格改用固定布局与列宽，「说明」列可换行显示

- 挖掘评估参数：自动挖掘不再所有候选固定 20/20，而是按公式类型（估值/质量/成长 60/60，资金/情绪/流动性/动量技术 20/20）分组评估；每组独立构建截面和前瞻，再统一 FDR/晋级；每日 AI 从 1 增至 3；每周晋级上限从 5 增至 10（模板 4 + GP 4 + AI 2）

- 因子治理（方案 A，已合并进因子库）：新增独立 `factor_governance` 表与 API；因子库直接覆盖 168 个因子（148 因子库 + 20 生产因子），状态收敛为合格/观察/停用；每周自动治理评估：生产因子和 zoo 因子跑组合回测，其他来源按最近评估指标判定；只有合格因子可用于组合回测；保留负责人、备注、最新评估和生产落库标记

- zoo 观察周期分类：5/10 日因子 28 天、20 日 42 天、60 日 84 天；champion 还要求至少 2 次 review 且 watch 后新增超额 >0；退役短周期 120 天/其他 180 天；blocker 显示对应进度

- 因子动物园 P1/P2：champion 增加 Sharpe/最大回撤/年化换手门槛；OOS 指标 45 天新鲜度检查；与 champion 相关性 >0.9 阻止晋级；新增 paused 状态、人工备注和暂停/恢复；市场状态（牛/熊/震荡）分层指标；候选池自动补位；champion 生产列监控（最新日期/覆盖率）

- 因子动物园 P0：`watch` 按因子最近评估参数/类别推荐参数运行组合，不再固定 20/30；`review` 自动对 validated 跑组合观察；zoo API/表格新增 OOS ICIR、组合超额、年龄、最近事件、blocker；历史 `自动挖掘` 类别按公式重新归类；每周每类别晋级上限 3

- 合格候选池：`mining_candidates.status=qualified` 现在汇总到因子动物园「合格候选池」，展示公式、IS/OOS ICIR、全样本 IC、来源和任务；支持 `POST /api/factors/qualified/{hash}/promote` 手动晋级为 validated；晋级后写 `factor_zoo/factor_metrics/factor_events` 并标记候选 promoted

- 自动挖掘 worker 修复：此前队列任务的 `source/budget/batch/seed` 没有传给 `mining.run_batch`，导致 AI 任务实际跑模板、且忽略任务预算；现在以 `mining_jobs` 行为准；通过门槛但因每日 `promote=0`/周上限/相关性被挡下的候选标记为 `qualified`，不再误记为 `rejected`

- 行情库并发修复：新增 `app/data/snapshot.py` 与 `scripts/market_snapshot.py`，worker 挖掘改用 checkpoint 后的 `market_research.duckdb` 快照，避免长时间占用 `market.duckdb` 导致后端「市场数据库被其他进程占用」；每日因子面板更新后自动刷新快照

- 自动因子挖掘：新增 `factor_auto_mine.py` 独立调度器与 `auto_mine` 服务；交易日 18:30 模板 50 + AI 3，周六 09:00 模板 300 + GP 50 + AI 3 + review；`mining_jobs` 增加 `trigger/schedule_key` 幂等键，新增 worker 心跳表，worker 支持 `review` 任务；前端「自动挖掘」增加状态卡、暂停/启用、立即运行、AI tokens、失败告警；晋级增加跨任务每周 ≤10、类别 ≤3、相关性 >0.9 去重；不做 Windows 登录自启（见 todo.md）

- 因子评估历史瘦身：`factor_runs` 只保留最近 5 次，保存/读取时都会裁剪；前端历史列表和 API 默认/上限都按 5 条，旧记录已清理

- 因子页合并与因子库：侧边栏「因子」合并为「因子库 / 单因子评估 / 自动挖掘 / 因子动物园 / 组合回测」五个同级子页；新增 `FactorLibraryPanel.vue` 展示全部因子（搜索、类别、来源），`FactorMinePanel/FactorZooPanel/FactorPortfolioPanel` 拆分原实验室；`library.panel_factors()` 自动纳入 zoo 的 `validated/watch/champion` 因子，单因子评估无需手动注册；zoo 因子按存储的 DSL 公式直接求值；新增 `MetricHelp.vue`，用非金融语言解释 IC/ICIR/t/分层价差/组合指标，默认收起

- 日频因子挖掘 P1–P4：新增 `factor/dsl.py`（受约束 AST/NumPy 求值）、`panel.py`、`production.py`（20 个生产因子）、`daily.py`（`factor_daily`/`screen_full`）、`metrics.py`、`mining.py`（模板 + GP + FDR）、`zoo.py`、`portfolio.py`（直接走 `backtest.engine`）、`lifecycle.py`（自动 validated→watch→champion→retired）；新增 `factor_daily/factor_mine/factor_zoo/factor_backtest/factor_weekly` CLI 与 `/api/factors/zoo|mine|portfolio|monitor|watch|review` 接口；`/mine` 改为 SQLite 持久队列 + `scripts/factor_worker.py`（claim/心跳/超时 requeue）；`daily_chain.py` 收盘后自动刷新因子面板。全量测试 631 passed。方案见 [DAILY_FACTOR_MINING_DESIGN.md](DAILY_FACTOR_MINING_DESIGN.md)

- 每日样本采集（只读计划 / 显式 `--run`）：新增 `scripts/collect_evolution_samples.py` 与 `agents/collection.py`；默认只打印 `equity-desk` 上下文/T+20 与 `manual-advisor` 建议日/已判定进度，`--run` 才每天选 3 个不同 symbol 跑 2 轮深度模式、生成一次手动建议，并刷新 T+5/T+20；同一天已跑的 symbol/建议会跳过。默认不调用模型、不写库

- 深度模式判断诊断（只读）：新增 `agents/diagnose.py` 与 `scripts/agent_diagnose.py`，按 `symbol + as_of` 去重，分开统计研究主管方向、最终动作、最终仓位、T+5/T+20，并标出「批准但代表仓 0」「同一上下文仓位不一致」「方向/执行冲突」。2026-12-05 首次运行：26 run → 15 上下文、11 个有评审、8 个 T+5、0 个 T+20；代表仓位正仓 0、全部 run 正仓 5，`600519 / 2026-11-20` 七次运行给出 0–35% 不同仓位。结论：样本不足以判断 `equity-desk` 是否该进化，不写 skill、不调用模型

- 技能留出评估审计与晋级留档（P4-2，只读）：新增 `skills/holdout.py` 与 `scripts/skills.py`，对已完成 `skill_runs` 校验开发/留出/复核分区与 block 互斥、报告配对与冻结协议逐条一致、`skill_eval_windows` 未复用、报告/协议摘要与发布记录自洽；`archive --run` 把审计、Δ/95% CI、护栏与发布记录写到 `reports/skill-releases/*.json|md`。不调用模型、不写数据库、不改正式指针；具体评估仍由模块（首个 `strategy-compose`）执行
- 晋级技能接入模拟盘（P4-3）：`skills._runtime` 对 portfolio / strategy-compose 走 registry 指针，`paper.skill_evolution.baseline()` 改用 `skills.for_role("portfolio")`；模拟盘前瞻门槛通过时 `registry.publish_manual()` 原子写发布记录并切指针，回滚同步 `registry.rollback_skill()`；`status()` 增加 `registry` 版本。桥接失败只记日志，不阻断结算
- 技能锦标赛视图（P4-4）：`registry.reserve()` 允许同一 Skill 最多 2 个 running 挑战者；新增 `skills/tournament.py` 与 `scripts/skills.py tournament`，展示 1 champion + 最近 2 个挑战者及其最近裁决、Δ/95% CI，第三个起进 `overflow` 审计；晋级/回滚仍只走 registry

- 策略相关性审计（原 P9-0，只读）：新增 `strategy/correlation.py` 与 `scripts/correlation.py`，按 `start/end/budget_mode` 对齐每个策略最新一条已落 `nav_json` 的 run，算两两日收益相关（≥60 个共同交易日）与调仓期持仓重叠；输出 `duplicates/summary/coverage/excluded`。2y nav 回填后，1y/2y 各有 84 条 active、3486 对；相关 ≥0.8 的重复对 1y 36 对、2y 32 对，配对并不完全重合。报告 [1y](reports/portfolio-matrix-latest.md) / [2y](reports/portfolio-matrix-2y.md)。只做父策略筛选与去重，不做权重
- 组合加权（P9-1/2/3）放弃并删除：1y 全样本 Sharpe 2.59/2.60 看似过线，但留出段组合与基准均为负；2y 组合 Sharpe 只有最好单策略的 0.97/0.96，留出段 −0.92%/−0.86% 而最好单策略 +11.66%。删除 `strategy/combine.py`、`scripts/portfolio_combine.py`、测试与 `reports/portfolio-combine-*`，P9-2 引擎、P9-3 UI 不再排期
- 策略融合 B v1（只读构建）：新增 `strategy/fusion.py` 与 `scripts/fuse_strategies.py`，把两条 champion/watch 父策略按 `and`（合并条件、排序继承一条）或 `select_sort`（选股来自一条、排序来自另一条）拼成新 `ScreenQuery`；父策略 1y/2y 相关必须都 <0.8，query 快照写入 `provenance.origin=ai_fused`。v1 只 dry-run：不写库、不回测、不改状态
- 策略融合评估 Step 2（只读）：新增 `strategy/fusion_eval.py` 与 CLI `--evaluate`，先 1y（空仓比例相对父策略 +10pp、交易数 <10 拒绝），再 2y；要求 2y 超额领先较好父策略 ≥2pp、回撤不差于较差父策略 5pp、换手 ≤父策略较高者 1.5 倍、与父策略相关 <0.95、与库内其他策略 1y/2y 都 <0.8。首轮手动 13 组父策略对（10 组 select_sort + 3 组 and）**0 条通过**（[报告](reports/fusion-eval-2026-12-05.md)）：最接近的 `a25-north-flow × f-fb7a94229c` 2y 超额 35.78% vs 父策略 33.92%（+1.87pp，未到 2pp），`a23 × c-ff` 次之（+1.57pp）；`a25 AND f-fb` 的 2y 112% 但 1y 仅 42 笔交易、未过中线门槛。B-3/B-4 暂停，不写库
- 2y 回测净值和持仓落库（P9 前置）：`ranking._persist_runs()` 现在给 2y run 也传 `periods/nav`，`run_all()` 保留 2y 结果序列；`refresh_strategy_library.py` 通过 `run_window(series_keys=...)` 一次回填全库 1y/2y 净值，`preset_batches.rows_json` 不再写入 `_nav/_periods` 私有字段（避免批次 JSON 重复存净值；当前库 33 MB）。回填批次 batch 10：95 条策略 × 2 窗口，2y 净值覆盖 95 条；相关性审计与融合父策略筛选的 2y 数据因此可用
- 跨窗口重复审计（只读）：新增 `correlation.compare()/cross_window()` 与 `scripts/dedupe_crosswindow.py`，只取 1y、2y 都 ρ≥0.8 的配对，按连通分量成族，族内按状态 → 1y 超额保留；区分「与保留者两窗口都直接重复」的建议暂停与「只通过链相连」的间接同族。首份清单 25 对 / 4 族、直接可暂停 10 条、间接同族 3 条（低波红利 8 条、量价相关 4 条、破净 3 条、小盘价值 1 对）。报告 [reports/duplicate-crosswindow-2026-12-05.md](reports/duplicate-crosswindow-2026-12-05.md)；不写库、不改状态
- 经验记忆 P8-5（早筛与来源）：`extract(horizon=5)` 先出 T+5 候选（置信度封顶 55、不能晋级），T+20 原地升级且不重复计数；`extract_strategy()` / `extract_factors()` 把 2 年验证失败策略、样本外 IC 翻转因子写成 candidate 归档卡，触发条件刻意不匹配决策特征、不自动注入；`extract_all()` 串联四条写路径
- 经验记忆 P8-6（闭环加固）：策略/因子卡用稳定 fingerprint key，指标滚动只合并证据；T+20 判对时清理 T+5 证据；`evaluation()` 分开 shadow / injected；`memory.index_run/index_topic` 写完即索引，策略 `refresh` / 因子 `run` 各自触发归档抽取
- 记忆模块接入：主题研究增加 1 条同行业经验与 `topic_reviews`（沪深300 T+5/T+20，`for_topic` 带事后判定，`ops.review` 自动刷新）；策略生成读取失败归档；模块预算/窗口落到 settings，`recall` 按 role→decision→industry→market 排序，`memory_ids/experience_ids` 去重，组合账本默认只看 90 天
- 经验记忆 P8-4（反馈回写）：`experience.feedback()` 把影子召回与复盘结果 join，写 `hits/misses`、重算置信度；active 卡 ≥2 次误报且误报 ≥ 命中时自动退役并写理由；`judged` 标记保证重复调用不重复计数；复盘刷新自动执行，API/CLI 可手动重跑
- 闸门接入个股执行：今日推荐在 `closed` 时直接返回空清单+原因（不调用模型）、`open/selective` 按行业白名单过滤；模拟盘手动买入 `closed` 或行业不在白名单返回 409，自动组合仍禁加仓；选股器每行带 `executable/gate_reason` 并提示“只研究，不可执行”；新增 `GET /api/research/gate/history` 与整体研究「闸门复盘」折叠表（T+5/T+20、误开/误关）。闸门不再输出仓位，总仓位只由市场预算决定
- 置信度收缩为基础版：报告「结论」显示最终置信度与来源（风控负责人 → 交易员 → 未给出），决策体检新增「信心 <50 却 >20% 仓位」；移除 `/api/agents/calibration`、角色分档/Brier 与前端分档表，**校准统计不做**（T+20 样本 0/30，口径也不成立）
- 手动账户持仓顾问（只读）：三档固定风险预设（保守/均衡/积极），结合当前市场 regime 与持仓给出逐票买卖建议；硬约束（止损/单票/行业/现金/T+1/涨跌停）与加仓亏损票条件由规则层锁定，模型只做归纳；同一快照缓存，模型不可用时降级为规则输出，不产生订单；P3 增加 T+1/T+5 事后打分、命中率与按动作统计，页面可刷新
- 退出参数按量化结论落地：模拟盘三本账（1 短线 / 3 中线 / 5 长线）的档案改成「短线不设、中线止损 10%、长线移动止损 15%、止盈与最长持有全关」（`paper_profiles.trailing_stop_pct` 新增列；迁移只覆盖仍是旧默认值的行，手工改过的不动）；回测新增 `meta.exits_presets` 与 CLI `--exits none|short|mid|long`（回测默认仍全关）。依据：[reports/exits-verify-2026-12-03](reports/exits-verify-2026-12-03/report.md)——候选规则经不起相位检验，只有中线止损 10% 站得住

- 退出规则的跨策略量化对照（`scripts/exit_study.py` + [reports/exits-2026-12-03](reports/exits-2026-12-03/report.md)）：每周期 3–4 个策略 × 16 组规则，直接回测、不经模拟盘。长线 4 个策略基线中位年化 +13.81%，全部退出都降收益（止损 15% -0.21pp、移动止损 15% -0.18pp、止盈 10% -3.41pp），回撤改善 +0.4~+2.6pp，仅 1/4 策略变好；中线窗口止盈 10% 表面 +20.4pp，拆开看是「3 个负收益策略靠空仓救成正收益」，方向不可推广；短线止损 12% 中性偏正（+0.56pp）、8% 为负（-1.05pp），组合回撤几乎不动；时间出场 = 调仓周期触发数百次但 Δ 全为 0（冗余），半个周期 -7.6~-11pp
- 退出规则的两窗口 + 起点相位复核（[reports/exits-verify-2026-12-03](reports/exits-verify-2026-12-03/report.md)）：每周期 8 个策略（短线 3 个）× 2 窗口 × 3 相位。结论比第一轮更冷：**加一天数据、换个起点，符号就翻转**——中线「移动止损 15%」从两窗同号变成 +6.08/-0.90，短线「止损 12%」从 +1.42/+0.56 变成 -0.14/+0.04。相位平均后长线中位 Δ ±0.01pp（31–50% 改善）、短线 +0.00~+0.42pp（58%），只有中线止损 10% 有 +4.11pp 中位 / 78% 改善，尚待扩样本。**`exits` 默认仍全关**；`exit_study.py` 支持 `--windows` 与 `--offsets`，同周期同调仓的策略共享一次特征物化（三周期 10 分钟 vs 改前 40 分钟+）

- 回测支持退出规则（止损 / 止盈 / 移动止损 / 最长持有）：新增 `app/exits.py`，**收盘判定、次日成交**（T+1、不用日线高低点猜盘中触价），回测与模拟盘共用同一份判定；`spec.exits` 进参数回显，`metrics.exits` 记四类触发次数，持仓带 `exit_reason` 与 `mae_pct`/`mfe_pct`；默认 0 = 关闭，既有基线与历史结果不变。新增 `scripts/exit_ab.py` 做五组对照 + 极值分布 + 止损后 5/10 日走势。首个实测（破净待修复，2 年）：无退出年化 +1.32% / 回撤 -8.18%；止损 8% 触发 9 次、年化 +1.35%；止盈 15% 触发 2 次、年化 +1.05%；移动止损 5% 触发 55 次、年化 +0.47%——该策略下退出不 binding，移动止损明显是负贡献。顺带修复 `paper/adapt.py` 调用已移除的 `persist=False` 导致自适应评分恒为「无法评分」

- 今日推荐扩容：候选池 12 → 24，配额改为可配置——`PERSONALTRADING_PICKS_MAX_TOTAL`（12）、`PICKS_MAX_PER_STRATEGY`（8）、`PICKS_MAX_PER_INDUSTRY`（4），原为写死的 10 / 4 / 3。单策略清单上限因此从 4 只提到 8 只；参考仓位仍是 `min(10%, 100%/实际数量)`，票越多每只越轻。清单页同时去掉「数据与策略来源」整块，观察/放弃/未评估只留一行计数，不再列具体股票

- 自动升降级成体系（`strategy/ladder.py`，`ladder-v1`）：新增 `strategy_decisions` 台账（每策略每批次一行，`reason_code` + 证据 + 规则版本，同批次幂等）。候选「门槛 + 中位超额 >10%」单期进观察；观察满 4 周 + 门槛 + 组内名额（短 6 / 中 6 / 长 4）升正式，名额满时领先现任最弱正式 ≥2pp 的挑战者顶替；观察/正式「门槛连续两期不过」才降级，正式另有「排名连续两期掉出名额×2」。缺成绩 / 成绩过期（>2 周）只记 `no_score` / `stale`，不改状态
- 单一写入方：`stability.rebuild()` 不再顺手晋级（只算成绩），改状态只由 ladder 做；`refresh.full()`（全量回测按钮）与周度任务第 4 步都走 ladder；手动回测的即时晋升保留为例外，理由里标明「即时晋升例外」。`store.set_status` 支持写指标快照，`list_events` 回传 `metrics`，升降级不再产生重复事件
- CLI / API：`scripts/ladder.py --dry-run / --explain <id> / --history`、`GET /api/strategies/decisions?batch_end=&limit=`

- 长线门槛改看 2 年窗口：1 年 20 日调仓只有 12 期，胜率只能是 5/12、6/12、7/12 三个值（实测 8 条策略全卡在 5/12），`gate_check` 增加 `secondary`（2 年指标）并在长线胜率上优先采用，`checks[].window` 标明用的哪个窗口；全量回测用同批 2 年成绩，其余入口用最近一次已有 2 年成绩，缺失时退回 1 年。按新口径 5 条长线策略可过门槛
- 候选→观察只剩一条规则：`lifecycle.watch_if_excess` 统一「门槛 + 超额 >10%」，周度生成、`generate.py --promote`、`seed_manual_batch` 不再直接 `set_status('watch')`；`actor` 可区分 auto:cycle / auto:backtest
- 观察不过门槛自动回候选：`lifecycle.run()` 新增 watch→candidate（最近一次 1 年门槛不过即降，写 `strategy_events`，actor=auto:lifecycle），首次运行清理 10 条带病观察；`watch_since` 改为离开观察即清零，避免"降级再升级"继承旧日期跳过 4 周观察期

- 模块更名：「策略回测」→「策略研究」（导航、页内标题、提示语与文档同步；内部 `SectionKey` 仍为 `strategy`，接口路径不变）。回测 tab 的页内标题改为「回测」，避免与模块名重复
- 回测不留历史：去掉 `backtest_runs` 写入与「保留最近 5 条」触发器，删除历史数据与 `/api/backtest/runs` 接口，前端「历史回测」列表与「刷新历史」按钮一并移除；每次回测按当前面板与参数重算
- F 的账终于能对上了：`log_ai_usage` 一直抛 `NameError`（`now_iso` 没导入）又被 `except: pass` 吞掉，所以 `ai_generations` 永远是空的、`provenance.model` 永远是 `injected`——现在导入补齐、失败记 ERROR 日志并返回 `False`（CLI 打印警告），composer 把真实模型名写回 payload，未报模型的存 `unspecified`
- 升级观察必须先过门槛：`watch_if_excess` 增加 `gate_passed` 前置条件（缺失即拒绝），`stability.rebuild()` 与「手动回测候选策略」两条路径都传 1 年门槛结果；选股页预设只保留过门槛的策略（`top_presets.top(gate_required=True)`），重跑候选仍不过滤，失败过的还能再回来。据此把中位 49.0% 但盈亏比 1.28 未过门槛的 `盈余惊喜动量` 降回候选并移出预设
- ③④ 接入全部五本账：`review_all` 改为三阶段（冻结输入 → 五本账并发评估且不持事务 → `allocate()` 分配落库），每本账保存 `decision_input` / `intents` / `orders` / `intent{version,model,late,assessed,error}`，`trace(day, slot)` 用 `allocate` 重放核对（`replay_ok`）；`simulate(intents=...)` 让目标权重走确定性分配，原排名路径只留给回测基线、四组对照的 `*_rank` 臂与建账时的永久静态对照。模型不可用 / 超时 / 已过次日 09:15 记「未评估」＝维持现仓、不开新仓，写进 `review_all()['warnings']`，不退排名兜底（兜底会污染对照）。`/api/paper/intent-pilot/{day}` 增加 `slot`，前端每本账的每日复盘都能看“意向 → 目标 → 次日成交”
- 今日推荐接入 Agent 逐股甄别（决策链 ③→④）：榜首策略取前 12 只候选，模型按批判「买入／观察／放弃」，每条附优先级、理由、**实际引用的字段名**与可验证失效条件；引用字段不在材料里、同一只出现两次以上的整条作废，未评估不当同意。买入按优先级重排后仍套原配额（每策略 4 只／每行业 3 只／≤10 只／参考仓位），被配额挡下的买入进「观察」并注明原因。观察／放弃／未评估分桶存 `pick_batches.agent_json`，`daily_picks` 每条带 `intent`，重放不再调模型。无 key、开关关闭或调用失败时退回按名次出清单并逐只标「未评估」，降级批次可再生成重问。实测 2026-12-02：12 只候选 → 买入 4 · 观察 6 · 放弃 2 · 未评估 0（3 次调用 / 19 009 tokens）
- 修 Agent 01 逐股意向「全部未评估」：一是 3 000 token 预算装不下推理内容，`finish_reason=length` 的截断回复被 `json.loads` 当解析失败（改用 `complete_json`：围栏/前言提取、截断翻倍重试、一轮修复；预算按批内股数给到 4 000–12 000）；二是模型按嵌套字段名给证据（`quote.close`、`position.avg_cost`），校验只认顶层键，把每条合法答复都判成伪造——`_has_evidence` 改为按点号逐层解析（仍拒绝 `symbol`/`name`/`held`/`rank` 与过深路径）。实盘复核：2026-12-02 冻结输入 3 只旧仓由 0/3 评估变为 3/3（持有 2、退出 1），目标随之出现 `600346` 清仓
- 进化层 P0–P2：paper 归因改为类型化 `codes` 并记录退出后 T+5/T+10 反事实；经验卡按 scope 抽取（3 本账或 3 个不重叠周才算独立）；`evolution_proposals` 只支持 paper_param（仓位上限），注入现有自适应候选池，生效/回滚随策略版本走，面板可见提案状态
- 退出与组合约束：每本账按收盘价执行止损 / 止盈 / 最长持有退出（次日收盘成交，非调仓日也生效）；调仓时执行单票上限、行业上限（按目标权重）与成交额下限，被上限挡住的标的不超配、留现金；profile 新增退出与约束五项参数
- Agent profile：五本账各有风格 / 假设 / 失效条件 / 单票上限 / 调仓错峰 / 风险预算 / 评估重点，建账与轮换都沿用 profile，现金下限与单票上限在 `simulate` 生效；教训按本账独立检索（`memory_index.book_slot`），lesson 改为归因式（执行偏差 / 成本 / 持仓偏离）
- 模拟盘自运行补强：启动/打开页面自动补跑最近收盘（失败重试、并发互斥），面板新增健康条与「补跑」按钮；每本账从建账版本起永久保留静态对照影子；反复现金不足自动收紧仓位上限 5pp，删除「待人工评审」
- 模拟持仓改为 5 个全自动自适应 Agent（2 短线 / 2 中线 / 1 长线）：章程固定（周期 / 风险预算），策略按版本演进；walk-forward 双窗口 +2pp 晋级门、被替换版本转影子账、落后自动回滚、回撤熔断降仓；新增 `scripts/paper_adapt.py` 与「Agent 统计差异」面板（配当日收益差 + bootstrap 区间）
- 今日推荐：空清单不再冻结当日（策略升正式或回测批次更新后可重算）；未命中原因区分「无 champion / 批次缺完整窗口 / 成绩不合格」
- 示例数据：`scripts/export_sample.py` 按窗口导出小面板（默认 30 天）；`data-sample` 分支发布 30 天 / 63 MB 样本（41 表 / 126 万行），换机开发免十年回填
- 经验记忆演示工具：`python scripts/experience.py demo` 写入 4 张带「【演示】」标记的经验卡（2 候选 + 2 生效，证据标记 `kind=demo`，不伪装成真实复盘），`demo --clear` 清除；用于在真实 UI 上验证注入与状态操作
- 经验记忆 P8-3：影子召回精确率 / 覆盖率报表；`paired` 固定 3.1 记忆、只切 active 经验做 on/off 配对（门槛 ≥30 判定 + ≥30 可配对 + ≥1 active）；`graduate()` 固化到 skill / guard / manual 后退役；Ops 显示精确率并可固化
- 经验记忆 P8-2：active 经验卡注入交易员 / 风控负责人（≤300 字符，独立于 3.1 历史结论），报告头显示「经验 N 条」，`context.experience_ids` 可审计；candidate / retired 不注入，冲突卡同时展示
- 经验记忆 P8-1：证据门槛 ≥3 + 人工确认/退役（reason 必填）；状态机白名单（candidate/active/retired）；Ops「经验」tab 可看证据并操作；candidate / retired 都不进召回
- 经验记忆 P8-0（影子召回）：`experiences` / `experience_recalls` 两张表；从复盘规则抽取候选（逆风加仓 / 强市空仓 / 超买追多）；推演开始时只记录“会召回哪些卡”，`injected=0`，不改 prompt；复盘刷新自动抽取；API / CLI 可查。真实库 T+20 未到，暂 0 张卡
- 记忆检索完整版（P7）：as_of 截止 + 180 天窗口、主题记忆注入、全文检索 API / CLI / 运维「记忆」tab、连续错误降权、900 字符预算、`memory_ids` 审计；`memory_eval --paired` 提供决策层 on/off 配对（门槛 ≥30 上下文 + ≥30 判定，等样本）
- 自选表新增现价、今日涨跌幅、近 5 日涨跌幅与添加后涨跌幅：加入时冻结基准价（实时价优先、面板兜底），旧自选按 `created_at` 回填；批量行情一次请求，取不到退回面板复权收盘
- 复盘生成前做面板前置检查（指数/申万写到最新日、当日行数不低于前一日 90%），没写完自动等
- 收盘后三段式合并为一个 18:20 任务（`scripts/daily_chain.py`）：复盘刷新 → 生成复盘 → 自动推演
- 大盘首页指数扩到 8 个（科创综指第 3、上证50 第 5）
- 选股与回测合并为「策略回测」模块（两个 tab 共用条件）；模拟持仓拆成独立模块（导航 9 项）
- 回测默认区间改为近一年（730 天 → 365 天）
- 预设策略结构化落库（`presets.json`），每周六全量回测并按超额年化重排（`preset_batches`）
- 策略库（P6-0/P6-1）：`strategies` + `strategy_runs` 两张表、状态机（候选/观察/正式/淘汰）、策略库面板（近一年 / 近二年 / 4 周趋势 / 复核日 / 升降级·淘汰·克隆）；周度任务改跑 1 年 + 2 年两个窗口
- 修复回测不可复现：ORDER BY 末尾补 `symbol ASC`（并列值原先由 DuckDB 任意排序，同一面板两次跑出 -53.21% / -53.48%）
- 策略来源路线图写入 goat 3.5 / spec §3.5 / todo §2.2a：A 已落地，B→D→C→E→F 顺序与前置（D 需先把每期持仓落库），F 明确「以后再实现」
- 新增策略来源 F「AI 自构建」：模型读策略库 / 记忆 / 技能 / 因子库 / 字段目录，产出 strict JSON 假设与条件，一轮生成统一回测（禁止看分数再改），origin=ai_composed 留档 model/prompt/temperature/inputs
- 修 DuckDB 配置冲突：进程内一旦有写连接，后续只读连接自动跟随写模式（原来后台全量回测与前端请求并发时报 “Can't open a connection with a different configuration”）
- 预设排名表从选股页移除，改为策略库 tab 的「全量回测」按钮（`POST /api/strategies/full-backtest`：周度批次 + 刷新前 10）
- 选股页预设改为「策略库近一年收益前 10」：`top_presets.py` + `refresh_presets.py`（先重跑再排序），周度任务自动刷新；芯片显示收益、未过门槛带 ⚠
- 策略来源补齐并自动化：B 改用快照实时分位、C 增加双阈值与周期变体、D 改多期聚合、F 注入记忆/技能并记 token；周度任务一次生成 B3/C2/D1/F2（≤8 条），F 允许不可复现；选股页新增「存为候选策略」
- 淘汰建议（只建议不执行）：`retire_rules.py` 三条规则 + `scripts/retire_suggest.py` + `/api/strategies/retire-suggestions`，周度任务第 5 步自动列出；淘汰开关仍关闭\n- 观察期从 8 周改为 4 周（`MIN_WATCH_DAYS = 28`）：自动晋级门槛同步收紧；文档与前端提示一并更新
- 自动更新（晋级/降级）：`watch_since` 观察计时 + `lifecycle.run()` 每周自动晋级（满 8 周且过门槛）与降级（champion 不过门槛降回 watch）；新增 `strategy_events` 审计表与 `/events` 接口，前端观察中显示「已观察 N 周」
- 周度自动生成：`scripts/weekly_cycle.py` 把「重跑既有 + 生成 5 条因子组合 + 回测 + 过门槛转观察 + 相关性去重」串成一轮；只挑库里没有的组合、候选池 ≥80 时跳过生成；周六 09:00 定时任务已改为跑这个脚本
- 下线来源 E「事件/主题驱动」：报告 scope 多为"大盘/情绪"，从正文猜行业等于把话题当信号；`generator.from_topic`、CLI 的 `--source theme` 与对应测试已移除，唯一产出 `e-4c2d032090` 转 paused；来源统一为 A/B/C/D/F 五个
- 相关性去重：`strategy_runs.nav_json` 落日净值，`strategy/dedupe.py` 按日收益相关 ≥0.8 分族，每族保留一条、其余转 paused；首批把 4 条「量价相关」重复策略 pause（相关 0.969–1.0）。生成物统一写 `provenance.batch`
- 策略来源 B–F 落地：`strategy/generator.py` + `scripts/generate.py`（因子组合 / 阈值邻域 / 反向画像 / 主题驱动 / AI 自构建）；`strategy_runs.periods_json` 落每期持仓供画像；首批生成 14 条候选、8 条过门槛转观察
- 数据指纹校验：`fingerprint.window()`（整数和摘要，避免 DuckDB 浮点求和不稳定）+ `strategy_scans.fingerprint` / `backtest_runs.fingerprint`；扫描与当前指纹不一致时返回 `stale=true` 并在面板提示「数据已变，建议重扫」
- 策略自带推荐回测参数（A+B）：`strategy_scans` 15 点网格 + 稳健区间中点推荐；`POST /api/strategies/{id}/scan`；回测请求带 `strategy_id` 时按「显式参数 > 扫描 > 周期默认」解析并回显 `params_source`；前端策略下拉 + 推荐徽标 + 一键恢复/扫描，策略库每行加「用它回测」
- 策略淘汰默认关闭（`STRATEGY_RETIRE_ENABLED=false`）：API 403、`retire_batch.py` 需 `--enable`，恢复不受影响；策略组合先占位（「组合（占位）」tab + todo P9）
- 批量淘汰：`scripts/retire_batch.py`（按周期/状态/id，必须带理由，watch/champion 需 --force）；首轮下架 12 条（短线 10 条全亏 + 2 条无有效结果）
- P6-8 来源 A 落地：`strategies.invalidation`（留空 400）+ `scripts/seed_manual_batch.py` 首批 50 条手写假设（假设 / 条件 / 失效条件），`--backtest` 一次跑完并自动晋级；长线门槛「期数 ≥12」在 1 年窗口下不可能满足（最多 12 期），改为 ≥10（按 2 年窗口 24 期校准），并加 `--recheck` 只重算门槛不重跑
- 文档：spec.md 新增 §3.5「策略来源 A–E」（人工假设 / 因子组合 / 参数邻域 / 反向构造 / 主题驱动，统一要求失效条件与 provenance），todo 新增 P6-8~P6-12 与「失效条件」决策点
- 策略库语义纠偏：12 个示例从 `champion` 改为 `template`，新增 `provenance_json`（origin/依据/verified=false），旧库一次性回填；周度回测改为跑 champion + template
- 策略按周期分组（P6-6）：`horizon` = short / mid / long，各自默认参数（3日/5只、10日/8只、20日/10只）与晋级门槛；回测引擎补 5 个指标（平均持有天数、年化换手、费用拖累、盈亏比、涨停买不进）；排名改为组内排名、不跨组混排
- 推演只记录实际加载的技能版本（此前写成全部 5 个）
- 选股 `/ask` 与 `/run` 返回解析后的 `query`，「用这些条件回测」按钮恢复可用（此前缺这个字段，按钮永远是灰的）
- 选股元信息的 `sources` 落库，命中缓存时不再返回 null

## v0.10.0 — 2026-11-26

**口径与数据完整性**

- 复盘观察拆 `prediction` / `trigger` / `legacy`，命中率只统计预测型，旧记录不进分母
  （此前把"入场条件没实现"记成"判断错误"，36.4% 没有信息量）
- prediction 阈值新增最小步长校验：锚在当日值上的阈值被判无效并重写
- 六张静默停更的表（龙虎榜 / 机构席位 / 沪深股通十大 / 大宗交易 / 东财热榜 / 涨停概念）
  并入日更；`health` 体检表 13 → 17；日更数据集 14 → 20
- `DatasetSpec.retry_days`：当日为空时回补前 N 个交易日（两融 2 天、热榜 1 天）
- 空分段不再立刻"封口"：近 3 天内的空日期保留待重试，历史日期才记完成
- 分红等公告类数据集改按自然日分段，周末公告不再漏抓
- 交易日历到期告警 + 日更自愈；已同步到 2027-12-31

**新能力**

- 数据健康一键补数（`POST /api/data/repair`，面板每张异常表后有「补 5 日」）
- 每日自动推演（`scripts/daily_run.py --if-due`，18:30 定时，确定性轮转）
- 技能层：`app/skills` + manifest + `agent_runs.skill_version`，`equity-desk@v0.1`
  注入交易员与风控负责人，报告头显示版本
- 决策体检：目标价低于现价、止损高于现价、仓位越界、否决却给仓位等 20 条陷阱回归
- 记忆检索：FTS5（trigram）索引推演与主题结论，决策层注入「历史结论（不是事实）」
- 面板备份 `scripts/backup_panel.py`：拷完回读校验（表数 / 行数 / 日期 + integrity_check）

**工程**

- 171 → 214 条测试；GitHub Actions CI（pytest + 前端 build）；LICENSE；本 CHANGELOG
- 模拟盘按 3 条正仓位裁定建仓（500 股茅台），估值改用复权口径，拆股不再假摔
- ECharts 在 KeepAlive 下失活释放、返回重画；港股 tab 明确标注"只有指数，没有个股"

## v0.9.0 — 2026-11-25

- 大盘模块：六大指数、涨跌分布、主力/北向同卡、行业一二级切换、涨停梯队与封板率
- 一键今日复盘（十段结构、操作建议、数字自检、昨日对照、结构化观察 + 次日对账）
- 全市场浏览（A股 / ETF / 指数 / 港股）；指数可点开详情（日/周/月 K）
- 推演 P1：7 分析师 → 多空辩论 → 交易员 → 三方风控 → 负责人裁定

## v0.8.0 — 2026-11-24

- 运维三件套：统一决策账本 / token 成本台账 / 数据健康与面板指纹
- 决策链（推演 → 复盘 → 回测 → 主题 → 成交）；复盘自动刷新挂 18:15
- 代码审查修复：复权价、`margin_chg_20d`、as-of 财报、SSE 断开、锁与竞态等 25 项

## v0.7.0 — 2026-11-23 及以前

- 数据底座：DuckDB 面板（1300 万根日线 / 43 张表）、Tushare 网关、断点续传回填
- 因子：49 面板 + 93 外部（Alpha158 / 学术 / GTJA191 / 基本面），三道门晋级 12 个
- 选股器（53 字段）、策略回测（次日开盘成交 + 费用 + 涨跌停）、模拟盘与 T+5/T+20 复盘
- 主题研究（市场快照 + 可证伪备忘）
