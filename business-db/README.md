# business-db

`data/personaltrading.db` 的**可跟踪快照**。行情库 `data/market.duckdb` 不进 git；
业务库里的推演、建议、评审、技能版本不可再生，所以以 SQL 文本入库。

## 文件

| 文件 | 说明 |
|---|---|
| `personaltrading.sql` | 完整业务库：建表、索引、触发器、视图与全部数据行 |
| `manifest.json` | 导出行数、表数、SHA-256、导出时间；用于校验与恢复核对 |

不包含：行情缓存（`kline` 等仍在库里的表会导出，但主行情在 DuckDB）、
FTS5 的 shadow 表（恢复时由 SQLite 重建索引）、`sqlite_sequence` 以外的内部表。

## 用法

```powershell
# 导出（默认，不提交）
python scripts/sync_business_db.py

# 导出并提交、推送
python scripts/sync_business_db.py --push

# 查看本地快照是否与清单一致
python scripts/sync_business_db.py status

# 恢复到临时库并逐表核对行数
python scripts/sync_business_db.py verify

# 恢复（先停后端，避免覆盖正在写入的库）
python scripts/sync_business_db.py restore --to data/personaltrading.db --force
```

每日收盘后建议放在 `scripts/collect_evolution_samples.py --run` 之后执行
一次 `--push`，让 GitHub 上的业务快照保持最新。

## 设计说明

- 导出用只读连接 + 单个读事务，后端运行时也能拿到一致快照；
- 同一份数据重复导出得到相同 SHA-256，`git diff` 只反映真实数据变化；
- 单文件约 30 MB（主要来自 `strategy_runs.periods_json`），低于 GitHub
  单文件 100 MB 限制；不要改成提交 `.db` 二进制，否则每次提交都会新增
  一份 33 MB 历史；
- `business-db/*.tmp` 是导出中间文件，已在 `.gitignore` 中排除。

## 注意

快照包含 `agent_messages`、`manual_advice`、`topic_reports` 等业务文本。
当前库中没有 API Key / 密码字段，但如果仓库是公开的，这些交易与研究内容
也会公开。需要私有备份时改用私有仓库或外部存储。
