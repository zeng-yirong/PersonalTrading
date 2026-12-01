"""Render the completed local calibration JSON, without querying the panel."""
import json
from pathlib import Path
from statistics import mean, median
import sys

NAMES = {"v2": "现行 v2", "balanced": "五维等权", "trend_breadth": "趋势与宽度",
         "defensive": "风险优先", "participation": "市场参与度", "fixed100": "固定 100%"}
LABELS = {"short": "短线", "mid": "中线", "long": "长线"}


def render(r):
    ws = r["windows"]
    last = ws[-1]
    winner = r["train_winner"]
    accepted = r["accepted"]
    score = last["scores"][winner]
    lines = [
        "# 市场仓位权重：全策略库回放",
        "",
        f"训练阶段锁定 **{NAMES[winner]}**；按预先写定的留出期门槛，结论为 **{NAMES[accepted]}**。",
        f"面板截止 {r['panel']['as_of']}，指纹 `{r['panel']['digest']}`。策略库共 {len(r['library'])} 条，"
        "不按当前存续状态删样本，不更改策略状态或线上研究闸门。",
        "",
        "## 实验口径",
        "",
        "- 三个连续且不重叠的年度窗口，各自重新初始化 100 万元；前两段选权重，第三段只比较锁定方案与 v2，同时报固定 100% 参照。",
        "- 短/中/长默认分别每 3/10/20 个交易日调仓，取 5/8/10 只；策略显式参数优先。"
        "固定候选、交易成本、成交规则、硬关闭、行业确认与 0/50/100% 档位，只有五个权重变化。",
        "- 收益为含费区间总收益，最大回撤为负值。配对效用差 = 收益差 + 0.5 × 回撤差（百分点）。"
        "每组取策略配对差中位数，然后短/中/长三组等权。固定满仓基线零交易的策略照样列出，但不作为该窗口投票。",
        "- 训练要求两个窗口效用均为正，取平均最大的方案；否则保留 v2。验证要求效用至少 +0.5pp、收益差为正、"
        "回撤差不低于 −0.5pp、至少两类周期效用为正，且各窗口有效预算日覆盖 ≥90%。失败不改选验证期第二名。",
        "- `pe_pct_3y` 只在需要的长线信号日按过去 1,095 个日历日的非空 PE 计算百分位；没有用今天的数代替历史。",
        "",
        "## 训练：只比较预先指定的组合",
        "",
        "|方案|趋势/宽度/流动性/情绪/风险（%）|训练 1 效用差 pp|训练 2 效用差 pp|",
        "|---|---|---:|---:|",
    ]
    for k, weights in r["profiles"].items():
        w = "/".join(str(round(weights[m]*100)) for m in ("trend","breadth","liquidity","sentiment","risk"))
        lines.append(f"|{NAMES[k]}|{w}|{ws[0]['scores'][k]['utility']:+.2f}|{ws[1]['scores'][k]['utility']:+.2f}|")
    lines.extend(["", "## 历史覆盖与留出期验证", "",
                  "|窗口（交易日）|策略数|有成交基线|v2 数据不足 / 信号日|",
                  "|---|---:|---:|---:|"])
    for w in ws:
        states = w["coverage"]["v2"]
        lines.append(f"|{w['start']} – {w['end']}|{len(w['rows'])}|"
                     f"{sum(x['metrics']['fixed100']['trades']>0 for x in w['rows'])}|"
                     f"{states.get('unavailable',0)} / {sum(states.values())}|")
    lines.extend(["", "锁定方案相对 v2：以下均为同策略配对差（百分点）；回撤差为正表示回撤收窄。",
                  "", "|周期|有效策略|收益差|回撤差|平均仓位差|效用差|","|---|---:|---:|---:|---:|---:|"])
    for h, g in score["groups"].items():
        lines.append(f"|{LABELS[h]}|{g['n']}|{g['return_delta']:+.2f}|{g['dd_delta']:+.2f}|"
                     f"{g['exposure_delta']:+.2f}|{g['utility']:+.2f}|")
    lines.append("|三组等权|—|"+"|".join(f"{score[m]:+.2f}" for m in
                 ("return_delta","dd_delta","exposure_delta","utility"))+"|")
    if "matched_v2" in last["rows"][0]["metrics"]:
        lines.extend(["", "## 事后诊断：是不是仅仅少持仓？", "",
                      "保持 v2 的关闭日期和调仓节奏，按策略把其非零仓位上限统一缩小，"
                      "直到平均实际仓位接近锁定方案；不放大敞口。只统计实际平均仓位差 ≤0.25pp 且基线有成交的配对。"
                      "缩放系数使用整段留出期信息，只用于归因，不是可以提前交易的规则。",
                      "", "|周期|匹配/有效|相对等仓位 v2 收益差 pp|回撤差 pp|",
                      "|---|---:|---:|---:|"])
        matched = []
        for h, label in LABELS.items():
            ms = [row["metrics"] for row in last["rows"] if row["horizon"] == h and row["metrics"]["fixed100"]["trades"]]
            pairs = [(m[winner], m["matched_v2"]) for m in ms if abs(m[winner]["exposure_pct"]-m["matched_v2"]["exposure_pct"]) <= .25]
            if pairs:
                diffs = [median(a[key]-b[key] for a,b in pairs) for key in ("total_return_pct","max_drawdown_pct")]
                matched.append(diffs)
                lines.append(f"|{label}|{len(pairs)}/{len(ms)}|{diffs[0]:+.2f}|{diffs[1]:+.2f}|")
        if len(matched) == 3:
            lines.append(f"|三组等权|—|{mean(x[0] for x in matched):+.2f}|{mean(x[1] for x in matched):+.2f}|")
    lines.extend(["", "## 留出期逐策略结果（含零成交策略）", "",
                  "|周期|策略|状态|有候选期/期数|固定 100% 收益|v2 收益|锁定方案收益|锁定方案最大回撤|",
                  "|---|---|---|---:|---:|---:|---:|---:|"])
    for row in sorted(last["rows"], key=lambda x:(x["horizon"],x["id"])):
        m = row["metrics"]
        lines.append(f"|{LABELS[row['horizon']]}|{row['name']}|{row['status']}|{row['candidate_periods']}/{row['periods']}|"
                     f"{m['fixed100']['total_return_pct']:.2f}%|{m['v2']['total_return_pct']:.2f}%|"
                     f"{m[winner]['total_return_pct']:.2f}%|{m[winner]['max_drawdown_pct']:.2f}%|")
    lines.extend(["", "**解释限制**：这是用当前策略库重建的回顾性时间留出，不是前向实盘。"
                  "策略之间共享行情和持仓，并非独立试验。收益变化也可能来自平均仓位变化，不证明择时具有因果增益。"
                  "三年未覆盖所有行情；当前证券属性及面板历史修订仍可能引入偏差。完整参数、各窗口逐策略结果和状态分布见同目录 `results.json`。"])
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    src = Path(sys.argv[1])
    src.with_name("report.md").write_text(render(json.loads(src.read_text(encoding="utf-8"))), encoding="utf-8")
