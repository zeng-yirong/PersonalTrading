# 策略库同步

`snapshot.json` 是可提交到 Git 的策略库快照：包含策略定义、参数、状态、失效条件、每种预算模式最新的一批评级，以及已经保存的当前和历史推荐批次（含逐股证据和 Agent 判断）。不包含行情数据库、真实或模拟持仓、策略私人备注、令牌或 SQLite 文件。共享前应审阅推荐内容。

在项目根目录执行：

```powershell
# 源机器：从本地数据库导出，审阅后提交 snapshot.json
python scripts/sync_strategy_library.py export

# 目标机器：拉取后先预览，再应用
python scripts/sync_strategy_library.py import
python scripts/sync_strategy_library.py import --apply
```

导入不会删除目标机独有的策略；遇到同 ID、内容不同的策略，默认拒绝写入。确认覆盖范围后才使用 `import --apply --overwrite`。已有更新评级的预算模式不会被旧批次覆盖。评级批次是整批证据，不会拆开拼接；不在导入批次中的本地策略可能需要重新评级。拉取或启动项目不会自动覆盖本地库。

推荐批次按信号日同步，保留目标交易日，不重新选股或调用 Agent。同一信号日有不同的本地清单时也会报告冲突，不默认覆盖。只同步已保存的数据；未生成的历史占位由目标机交易日历计算。什么显示为「当前推荐」仍按目标机的交易日历和当前时间确定。
