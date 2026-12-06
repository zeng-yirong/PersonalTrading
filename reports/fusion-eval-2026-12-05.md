# 融合评估（B-2）

- 日期：2026-12-05
- 口径：两条 champion/watch 父策略；10 组 `select_sort` + 3 组 `and`；先 1y，再 2y；不写库、不改状态
- 评估器：`strategy/fusion_eval.py`；完整判定见 [DESIGN 10.2e](../DESIGN.md#102e-策略融合-b-v1只读构建--评估)

## 结果

| 父策略（选股 × 排序 / AND） | 算子 | 周期 | 1y 超额% | 2y 超额% | 较好父 2y 超额% | 差 | 结论 |
|---|---|---|---:|---:|---:|---:|---|
| `a25-north-flow` × `f-fb7a94229c` | select_sort | mid | 22.20 | 35.78 | 33.92 | **+1.87** | fail：差 0.13pp 未到 2pp |
| `a23-main-inflow` × `c-ff67365ccc` | select_sort | mid | 31.80 | 29.13 | 27.56 | **+1.57** | fail：差 0.43pp 未到 2pp |
| `a23-main-inflow` × `a28-macd-cross` | select_sort | mid | 31.29 | 18.31 | 27.56 | −9.25 | fail：2y 落后 |
| `a16-high-margin` × `a28-macd-cross` | select_sort | mid | 19.80 | 14.79 | 25.33 | −10.54 | fail：2y 落后 |
| `a28-macd-cross` × `c-ff67365ccc` | select_sort | mid | 18.78 | 3.97 | 16.23 | −12.26 | fail：2y 落后 |
| `a38-hot-rank` × `c-ff67365ccc` | select_sort | mid | 23.43 | −8.41 | 5.87 | −14.28 | fail：2y 落后 |
| `a40-dividend-flow` × `a23-main-inflow` | select_sort | mid | 12.18 | 5.97 | 27.56 | −21.59 | fail：2y 落后 |
| `f-e2d555e7a6` × `c-ff67365ccc` | select_sort | short | 13.55 | 1.70 | 34.03 | −32.33 | fail：门槛、2y 落后 |
| `a41-first-limit-up` × `c-ff67365ccc` | select_sort | short | −0.97 | −17.88 | 15.48 | −33.36 | fail：门槛、1y、2y 均不过 |
| `a07-large-bluechip` × `a28-macd-cross` | select_sort | long | 6.06 | 8.79 | 17.57 | −8.78 | fail：2y 落后 |
| `a28-macd-cross` AND `c-ff67365ccc` | and | mid | 10.32 | −5.95 | 16.23 | −22.18 | fail：2y 落后 |
| `a23-main-inflow` AND `c-ff67365ccc` | and | mid | 28.92 | −7.41 | 27.56 | −34.97 | fail：门槛、空仓、2y、回撤 |
| `a25-north-flow` AND `f-fb7a94229c` | and | mid | 33.54 | 112.43 | 33.92 | **+78.51** | fail：1y 交易数 42 < 60，未过周期门槛 |

**0/13 通过。**

## 读法

- 10 组 `select_sort` 里两条最接近：`a25 × f-fb` 差 **0.13pp**，`a23 × c-ff` 差 **0.43pp**；门槛要 2pp，不能因为它们接近就调低。
- 其余 8 组 `select_sort` 的 2y 全部落后父策略，差 8.78–33.36pp；`a38`、`a40` 的 1y 还行，2y 直接转负。
- **`a25 AND f-fb` 是最值得警惕的一条**：2y 超额 112.43%，远超父策略，但 1y 只有 42 笔交易，未过中线的「交易 ≥60」门槛；这是典型的稀疏信号 + 短窗口偶然，不是可以直接采用的融合。不能因为 2y 数字大就放宽门槛。
- `a28`、`a23`、`c-ff` 被反复组合，说明父策略池本身集中在少数风格；条件级融合主要在换条件，不在产生新信息。

## 结论

条件级融合（`and` / `select_sort`）在现有策略库上 **13 组手动对 0 通过**。按计划：

- **B-3 Agent prompt 暂停**，不把条件级融合包装成自动生成；
- **B-4 周度接入暂停**；
- 不写 candidate、不进策略库。

## 限制

- 这是 13 组手动对，不是全量 3,486 对；覆盖了短/中/长、强/弱父策略和两种算子，但仍是样本。
- 1y 是 2y 的最后 12 个月，**不是独立留出**；2y 是主要判决，不能用 1y 单独晋级。
- 父策略相关性准入由 `fuse_strategies.py` 在构建时检查；本表直接调用评估器，未重复列出。
