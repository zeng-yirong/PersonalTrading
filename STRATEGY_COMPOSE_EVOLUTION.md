# `strategy-compose` 自动进化

这条链路只影响来源 F 的 AI 选股候选生成。正式生成在任务开始时固定版本；策略库晋级、市场风控、模拟持仓不由这个 Skill 管理。`v0.1` 是初始正式版，`v0.2` 和 `SC-001` 不具有发布资格。

## 自动运行与查看

```text
python scripts/evolve_strategy_compose.py preflight
python scripts/evolve_strategy_compose.py status
python scripts/evolve_strategy_compose.py run
python scripts/evolve_strategy_compose.py recompute --id 1
```

`preflight` 不请求模型。配置开启后，正常周度流程末尾会调用 `run`；无需逐案批准。它只评估下一个未使用的合格历史组；同一份证据不会循环重试。没有可信快照、两套评审未通过固定校验集、调用权限或预算不足，都不会切换正式版。可以关闭总开关，已发布指针不变，保护性回滚仍生效。

数据库中的 `skill_versions`、`skill_runs` 和 `skill_releases` 保存冻结正文、评估协议、原始模型输出、逐候选证据、成绩摘要及指针变更。不要对外分享 SQLite 数据库或原始归档。`status` 只显示运行状态及摘要；`recompute` 不调用模型、不回测、不发布。

## 一次性部署配置

在 `.env` 中设置以下内容。**上线前应先准备真实的历史归档并通过 `preflight`，不要拿现有提示词 A/B 报告充当快照。**

```dotenv
PERSONALTRADING_COMPOSE_EVOLUTION_ENABLED=true
PERSONALTRADING_COMPOSE_EVOLUTION_POLICY=<冻结政策 JSON 的本地路径>
PERSONALTRADING_COMPOSE_EVOLUTION_POLICY_SHA256=<政策文件原始字节 SHA-256>
PERSONALTRADING_COMPOSE_EVOLUTION_MONTHLY_CALLS=<可批量发出的最大实际请求数>
```

现有模型配置还必须允许发出实验请求。策略文件中的生成和双评审模型要有三个不同、可以在响应里核验的实际模型 ID（当前适配器走项目已配置的 OpenAI 兼容网关）。评审不接收策略名称、版本、原始库存、记忆、收益或其他评审结果；生成试验只收到匿名 DSL 示例和固定字段目录。请求按最坏情况一次性占用月度额度，没有隐式重试或 JSON 修复调用。额度和快照只由部署配置授予，程序不会自行扩大权限。

政策文件字段：

| 字段 | 值或格式 |
|---|---|
| `schema` / `external_data_scope` | `compose-evolution-v1` / `anonymized_rules_only` |
| `generator_model` / `review_models` | 一个模型 ID / 两个不同的模型 ID 数组；与生成模型也不同 |
| `quota` / `window_days` | 每组请求名额 2–10 / 自 `as_of` 次日起算、180–730 个日历日 |
| `risk` | `short` / `mid` / `long` 各有 `worst_return_pct`、`max_drawdown_pct`，都是负的百分数 |
| `simple_gain` | `excess_pp`、`drawdown_pp`，均为正的百分点门槛 |
| `threshold_basis` | 开发集定标的可追溯报告编号或摘要。阈值在验收前写入并冻结，提案器不能改 |
| `market_provenance` / `market_file` / `market_sha256` | `certified_point_in_time` / 同目录下只读 DuckDB 相对路径 / 完整文件 SHA-256 |
| `inventory_file` / `inventory_sha256` | 封存清单相对路径及完整文件 SHA-256；也可用 `cohorts` 数组配置多个 `{inventory_file, inventory_sha256}`，按顺序自动选择未使用且不重叠的组 |

清单是 `{"file":"example.json","sha256":"…","partition":"development"}` 形式的对象数组。分区为 `development`、`holdout`、`confirmation`：分别至少 3 个开发上下文（3 个独立块）、30 个主验收上下文（6 个块）、6 个隔离复核上下文（3 个块）。两个验收分区合计不超过 50 个上下文。同来源依赖或收益窗口重叠的上下文合并为块；分区之间不共享块。多个批次也不能重复使用已经用于正式验收的行情窗口。

每个快照包含以下字段：

```json
{
  "schema": "compose-pit-v1",
  "context_id": "archive-record-id",
  "as_of": "2018-07-02",
  "captured_at": "2018-07-02T19:00:00+08:00",
  "max_input_date": "2018-07-02",
  "source_type": "contemporaneous",
  "source_ref": "受控档案中的可查来源编号",
  "lineage": "同一生成输入依赖链的标识",
  "context": {
    "field_names": ["fd_pead"],
    "field_catalogue_sha256": "按实际可见字段计算的目录摘要",
    "library": [
      {"horizon":"mid","query":{"filters":[{"field":"fd_pead","op":">","value":0}],"sort":[{"field":"fd_pead","desc":true}]}}
    ]
  }
}
```

`python scripts/evolve_strategy_compose.py catalogue --fields fd_pead` 可计算兼容性摘要，**不能证明该字段当时确实可用**。`archived_as_of` 允许从可核查的原始历史档案重建，`source_ref` 必须指向该档案；不能把今天的策略名单、记忆、字段说明直接回填到旧日期。`market_provenance` 也是对归档来源的受信声明，不是程序对历史供应商数据无前视偏差的证明；应使用保留历史成分、退市标的和披露时点的行情。隔离库须有交易日历、完成 checkpoint、不是运营行情库，且通过文件哈希检查。

## 发布条件

同一个问题须在至少 3 个独立开发块上复现，才为重复族、字段语义或不可证伪条件生成一项受限替换提案。只有主验收和另一份隔离历史复核都满足稳定性主指标、统计区间与风险护栏，才能在仍为同一正式基线、策略文件仍受授权且未触达发布冷却期时原子发布。评估不入策略库。发布后的前三次正常生成中，连续两次可归因的格式失败或零合格候选会自动回滚；供应商宕机和已有策略重复不会直接触发回滚。正文校验失败会立即尝试回滚到最近健康的版本。
