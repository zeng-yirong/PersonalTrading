"""Render paired timing audits; summaries give each strategy one vote."""
import json
import sys
from pathlib import Path
from statistics import median


def mid(s, fn):
    return median(fn(p) for p in s["phases"])


def diff(s, other, key="ret"):
    return mid(s, lambda p: p["v4"][key]-p[other][key])


def spread(s, variant):
    v = [p[variant]["ret"] for p in s["phases"]]
    return max(v)-min(v)


def render(folder):
    reports = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(folder.glob("????-??-??.json"))]
    lines = ["# v4：仓位控制与择时的配对检验", "",
             "每个窗口独立空仓启动；同一策略/起点只换仓位规则。股票回放沿用项目撮合、费用和滑点。"
             "matched 为每条路径事后匹配 v4 日均实际仓位的恒定上限（不是可部署策略）；"
             "lag 仅把预算信号滞后一个交易日，选股信号与成交日均不动。"
             "收益及回撤均以百分数计，差值为百分点；回撤差为正表示收窄。", ""]
    for r in reports:
        lib = r["strategies"]
        phases = [p for s in lib for p in s["phases"]]
        lines.extend([f"## {r['window']['start']} 至 {r['window']['end']}", "",
                      f"{len(lib)} 条活跃策略、{len(phases)} 条路径，{r['days']} 个交易日。预算档位的信号日数：{r['caps']}。"
                      f"实际暴露匹配绝对误差（中位 / 最大）："
                      f"{median(abs(p['v4']['exp']-p['matched']['exp']) for p in phases):.3f} / "
                      f"{max(abs(p['v4']['exp']-p['matched']['exp']) for p in phases):.3f} 个百分点。", "",
                      "### 绝对成绩（各策略先取起点中位数，再取策略中位数）", "",
                      "|方案|收益|最大回撤|日均实际仓位|起点收益极差中位数|起点盈亏跨零策略数|",
                      "|---|---:|---:|---:|---:|---:|"])
        for k in ("full","matched","v4","lag"):
            mets = [median(mid(s,lambda p:p[k][m]) for s in lib) for m in ("ret","dd","exp")]
            lines.append(f"|{k}|{mets[0]:+.2f}|{mets[1]:+.2f}|{mets[2]:.2f}|"
                         f"{median(spread(s,k) for s in lib):.2f}|"
                         f"{sum(min(p[k]['ret'] for p in s['phases'])<0<max(p[k]['ret'] for p in s['phases']) for s in lib)}|")
        lines.extend(["", "### 同股、同日配对差（v4 减对照，先各起点配对再两级中位）", "",
                      "|对照|收益差|回撤改善|收益差为正策略数|回撤改善策略数|所有起点收益都胜的策略数|",
                      "|---|---:|---:|---:|---:|---:|"])
        for k in ("full","matched","lag"):
            ret = [diff(s,k) for s in lib]
            dd = [diff(s,k,"dd") for s in lib]
            lines.append(f"|{k}|{median(ret):+.2f}|{median(dd):+.2f}|{sum(v>0 for v in ret)}|"
                         f"{sum(v>0 for v in dd)}|{sum(all(p['v4']['ret']>p[k]['ret'] for p in s['phases']) for s in lib)}|")
        lines.extend(["", "### 分调仓周期：v4 对 matched；以及只错开一天的影响", "",
                      "|交易日|策略数|收益差|回撤改善|v4 比 lag 收益差|v4 与 lag 收益差绝对值¹|"
                      "一日预算延迟发生盈亏翻转的路径|","|---|---:|---:|---:|---:|---:|---:|"])
        for n in (3,10,20):
            sub = [s for s in lib if s["n"]==n]
            if not sub:
                continue
            ps = [p for s in sub for p in s["phases"]]
            lines.append(f"|{n}|{len(sub)}|{median(diff(s,'matched') for s in sub):+.2f}|"
                         f"{median(diff(s,'matched','dd') for s in sub):+.2f}|"
                         f"{median(diff(s,'lag') for s in sub):+.2f}|"
                         f"{median(mid(s,lambda p:abs(p['v4']['ret']-p['lag']['ret'])) for s in sub):.2f}|"
                         f"{sum(p['v4']['ret']*p['lag']['ret']<0 for p in ps)}/{len(ps)}|")
        lines.extend(["","¹先对每条配对路径求绝对值，不让正负相抵，再取两级中位数。", "",
                      "### 只持沪深300的纯市场参照（指数价格；次日开盘，现金不计息，无交易摩擦）","",
                      "|周期|v4收益中位|matched收益中位|v4 − matched 配对中位|胜出起点|",
                      "|---|---:|---:|---:|---:|"])
        for n,ps in r["index"].items():
            ds = [p['v4']['ret']-p['matched']['ret'] for p in ps]
            lines.append(f"|{n}|{median(p['v4']['ret'] for p in ps):+.2f}|"
                         f"{median(p['matched']['ret'] for p in ps):+.2f}|{median(ds):+.2f}|"
                         f"{sum(v>0 for v in ds)}/{len(ds)}|")
        lines.extend(["", "### 策略明细（收益为相位中位；右两列为配对差中位）","",
                      "|策略|ID|v4|full|matched|lag|v4 − matched|v4 − lag|","|---|---|---:|---:|---:|---:|---:|---:|"])
        for s in sorted(lib,key=lambda s:-diff(s,"matched")):
            vals = [mid(s,lambda p:p[k]["ret"]) for k in ("v4","full","matched","lag")]
            lines.append(f"|{s['name']}|{s['id']}|"+"|".join(f"{v:+.2f}" for v in (*vals,diff(s,"matched"),diff(s,"lag")))+"|")
        lines.append("")
    lines.extend(["## 如何解读", "",
                  "- full 是每次调仓允许 100% 仓位，不保证每天满仓。matched 只配平实际仓位的时间平均值，"
                  "不配平行业、波动率、交易笔数或费用，因此相对它的收益不是纯市场 alpha。",
                  "- lag 是昨天收盘的 v4 预算用于今天的信号，并非把选股或成交延迟一天；"
                  "所有起点的极差则同时含有选股日历和预算日历改变的影响。",
                  "- 指数参照不选股、无费用，不是 ETF 实盘；配对差的中位数不等于两个中位数之差。"
                  "同一年度各策略及相位共享市场数据，不当作独立样本；当前活跃策略回溯亦有选择偏差。"
                  "部分年份已用于选 v4，两个年度不是前瞻验证。"])
    (folder/"report.md").write_text("\n".join(lines)+"\n",encoding="utf-8")


if __name__ == "__main__":
    render(Path(sys.argv[1]))
