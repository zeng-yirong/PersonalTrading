"""Five deployed budget versions, equal-weight and full-exposure controls."""
import argparse
from datetime import date, timedelta
import json
from pathlib import Path
from statistics import median, mean

from calibrate_market_budget import budget, fingerprint, panel, run_window, store, summary


def rank_two(windows):
    eligible = ("v2", "v3", "v4", "v5")  # v1 does not satisfy the 100% open cap
    def key(k):
        scores = [w["scores"][k]["utility"] for w in windows]
        return -median(scores), -min(scores), -mean(scores), k
    return sorted(eligible, key=key)[:2]


def render(report):
    ws, pair = report["windows"], report["selected"]
    latest = ws[-1]
    lines = [
        "# 市场风险预算：五版对照，保留两组",
        "",
        f"入选：**{'、'.join(pair)}**。面板截止 {report['panel']['as_of']}，"
        f"指纹 `{report['panel']['digest']}`，覆盖当前库全部 {len(report['library'])} 条。",
        "",
        "## 选择方法",
        "",
        "每个年度独立从 100 万元开始，各策略沿用自己的选股规则、周期、Top N、"
        "次交易日成交、5bp 滑点及费用。共五个版本，另跑等权与固定 100% 参照。"
        "v1 的开放档为 80%，不符合当前 100% 约束，仅供对照，不把它与 v2 的差异归因于权重。",
        "",
        "相对 v2 的年度评分（单位：百分点）：每条策略计算「收益差 + 0.5 × 回撤改善」，"
        "短中长线组内各取中位数，三组等权。固定 100% 基线无成交的规则保留在明细、不参加当年评分。"
        "从 v2–v5 中按前三年评分的中位数取前二；并列依次比较最差年、平均值、版本。"
        "最新一年不参与本次排名，不因验证表现改选。它在上一轮 v3 研究中已被看过，不能视为全新样本外。",
        "",
        "|版本|趋势/宽度/流动性/情绪/风险 %|开放上限|选拔年1|选拔年2|选拔年3|三年中位数|验证年|",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    keys = ["v1","v2","v3","v4","v5","equal"]
    for k in keys:
        values = [w["scores"][k]["utility"] for w in ws]
        weights = "/".join(str(round(report["profiles"][k][key]*100)) for key in
                           ("trend","breadth","liquidity","sentiment","risk"))
        name = k + ("（入选）" if k in pair else "（参照）" if k in ("equal","v1") else "")
        lines.append(f"|{name}|{weights}|{80 if k=='v1' else 100}%|" +
                     "|".join(f"{v:+.2f}" for v in [*values[:3],median(values[:3]),values[3]])+"|")
    lines.extend(["", "## 覆盖与留出期（最新一年）", "",
                  "|交易区间|已回放策略数|基线有成交|v2 预算缺口 / 信号日|",
                  "|---|---:|---:|---:|"])
    for w in ws:
        c = w["coverage"]["v2"]
        lines.append(f"|{w['start']} 至 {w['end']}|{len(w['rows'])}|"
                     f"{sum(r['metrics']['fixed100']['trades']>0 for r in w['rows'])}|"
                     f"{c.get('unavailable',0)}/{sum(c.values())}|")
    lines.extend(["", "以下为配对差，不是绝对收益。回撤改善为正表示回撤收窄；"
                  "没有统一实际仓位，不能把改善全归因于择时。",
                  "", "|版本|验证期相对收益 pp|回撤改善 pp|平均仓位差 pp|短/中/长评分 pp|开放/审慎/关闭/缺数 日期|",
                  "|---|---:|---:|---:|---|---|"])
    for k in keys:
        s, c = latest["scores"][k], latest["coverage"][k]
        groups = "/".join(f"{s['groups'][h]['utility']:+.2f}" for h in ("short","mid","long"))
        tiers = "/".join(str(c.get(x,0)) for x in ("open","selective","closed","unavailable"))
        lines.append(f"|{k}|{s['return_delta']:+.2f}|{s['dd_delta']:+.2f}|{s['exposure_delta']:+.2f}|{groups}|{tiers}|")
    lines.extend(["", "## 入选两组的绝对表现", "",
                  "下表为最新年度、有成交基线的策略简单中位数；不等于把策略合成账户的净值。"
                  "固定基线只作参照，不参与版本排名。", "",
                  "|方案|策略收益中位数|最大回撤中位数|平均实际仓位中位数|盈利策略数/有效数|",
                  "|---|---:|---:|---:|---:|"])
    tradable = [r["metrics"] for r in latest["rows"] if r["metrics"]["fixed100"]["trades"]]
    for k in dict.fromkeys([*pair,"v2","fixed100"]):
        values = [median(m[k][key] for m in tradable) for key in ("total_return_pct","max_drawdown_pct","exposure_pct")]
        lines.append(f"|{k}|"+"|".join(f"{v:.2f}%" for v in values)
                     +f"|{sum(m[k]['total_return_pct']>0 for m in tradable)}/{len(tradable)}|")
    lines.extend(["", "## 最新年度逐策略含费收益（%）", "",
                  "|策略|周期|候选期/总期|固定100%|v1|v2|v3|v4|v5|等权|","|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"])
    for row in latest["rows"]:
        returns = "|".join(f"{row['metrics'][k]['total_return_pct']:.2f}" for k in ["fixed100",*keys])
        lines.append(f"|{row['name']}|{row['horizon']}|{row['candidate_periods']}/{row['periods']}|{returns}|")
    lines.extend(["", "这些策略是当前策略库的回溯，不是当时已部署的组合；不同策略可能持有相同股票。"
                  "各年行情、现用行业映射、历史数据修订也会影响结论。完整逐策略指标及配置在同目录 `results.json`。"])
    return "\n".join(lines)+"\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    end = args.end
    profiles = {f"v{i}": budget.VERSION_WEIGHTS[f"market_v{i}"] for i in (2,3,4,5)}
    profiles["equal"] = dict.fromkeys(profiles["v2"], .2)
    lib = store.list_strategies()
    report = {"profiles": {"v1": profiles["v2"], **profiles}, "library": lib, "windows": [],
              "panel": fingerprint.current(through=end),
              "selection": "v2–v5 only (100% open); top two by median of three annual paired "
              "utilities, ties by worst year, mean then version. Lock before latest year. "
              "Equal-weight and fixed100 are controls. Holdout was seen in the previous v3 study."}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    def save():
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    with panel.session(read_only=True) as conn:
        conn.execute("SET threads=4")
        conn.execute("SET enable_progress_bar=false")
        for i in (3,2,1,0):
            if i == 0:
                report["selected"] = rank_two(report["windows"])
                print("locked pair:", report["selected"], flush=True)
                save()
            w = run_window(conn, lib, end.replace(year=end.year-i-1)+timedelta(days=1),
                           end.replace(year=end.year-i), profiles, legacy_v1=True)
            w["scores"] = {k: summary(w,k) for k in report["profiles"]}
            report["windows"].append(w)
            save()
    print("completed", report["selected"], flush=True)
    args.output.with_name("report.md").write_text(render(report), encoding="utf-8")


if __name__ == "__main__":
    main()
