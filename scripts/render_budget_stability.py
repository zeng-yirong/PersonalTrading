"""Render the frozen tournament and distinguish phase dispersion from lag sensitivity."""
import json
from statistics import median

from research_budget_stability import CANDIDATES, OUT, ROOT, WINDOWS, aggregate


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def render():
    selection = load(OUT/"selection.json")
    champ = selection["champ"]
    train = selection["training"]
    docs = [load(OUT/f"{end}.json") for _,end in WINDOWS]
    rows = docs[-1]["strategies"]
    keys = list(dict.fromkeys([champ,"v4","fix50","fix100","matched","lag"]))
    lines = ["# 市场仓位控制：稳定性优先的小规模参数检验", "",
             f"行情截至 2026-12-01。按前三年规则选中 **{champ}**；只做研究，未改默认配置。",
             "", "## 如何选，而不是看哪一条曲线最好", "",
             "- 同一批当前活跃选股策略，固定每条策略的规则、标的排序、持有数和调仓频率；各年度独立从空仓开始，遍历 3 / 10 / 20 日周期的全部起点。沿用项目成交、费用和滑点。",
             "- 五维顺序是趋势/宽度/流动性/情绪/风险。v4=40/15/30/5/10，v5=25/15/40/10/10，mix=32.5/15/35/7.5/10。保留 45/65 分界与硬否决、行业资格，三档 0/50/100%。",
             "- `_2d` 表示取当日与上一交易日两个**有效预算的较低值**，在每个选股调仓信号日应用，次交易日成交；不是每天交易。没有后缀则直接用当日预算。",
             "- 对一条策略的一年，R=起点收益中位数、P20=起点收益的第20百分位（线性插值），D=各起点最大回撤的中位数（负值）；评分=(R+P20+D)/2。配对减去 v4 的同策略分，再按短/中/长组内中位、三组等权，防止长周期因起点数多而主导。以三个选拔年度评分差的中位数排名，并列看最差年度，再并列优先原顺序。评分是研究偏好，不是年化收益或显著性检验。",
             "- 晋级后只检查固定候选、不因检验结果重选。若检验年相较 v4 的评分没有提高、P20 或回撤变差，就不认为有替代证据；与相同实仓恒定上限、一天延迟亦做压力测试。",
             "", "## 选拔（各年度对 v4 的评分差）", "",
             "|参数|截至 2023-11-30|截至 2024-11-30|截至 2025-11-30|三年中位|",
             "|---|---:|---:|---:|---:|"]
    for k in sorted(CANDIDATES,key=lambda k:median(t[k] for t in train),reverse=True):
        scores = [t[k] for t in train]
        lines.append("|"+k+"|"+"|".join(f"{a:+.2f}" for a in [*scores,median(scores)])+"|")
    def table(group, fields):
        for k,m in group:
            lines.append("|"+k+"|"+"|".join(f"{m[f]:+.2f}" for f in fields)+"|")
    fields = ["ret","p20","dd","spread","exp","score"]
    header = ["|方案|收益中位 %|起点 P20 %|最大回撤 %|起点极差 pp|实际仓位 %|评分|",
              "|---|---:|---:|---:|---:|---:|---:|"]
    lines += ["", "### 入选方案在各训练年度的绝对结果","",*header]
    table([(d["window"]["end"],aggregate(d["strategies"],champ)) for d in docs[:3]],fields)
    lines += ["","## 后验检验：2025-12-01 至 2026-12-01", "",
              "绝对值也按策略先汇总起点，再按三周期组内中位、三组等权。不是把整个策略库合成一个组合。", "",*header]
    table([(k,aggregate(rows,k)) for k in keys],fields)
    lines += ["","### 同策略配对改善（候选减对照，百分点）","",
              "收益/P20/回撤/评分越正越好，极差越负越好；先同策略相减再聚合，不一定等于上表两行之差。","",
              "|对照|收益差|P20差|回撤改善|极差变化|仓位变化|评分差|",header[1]]
    table([(k,aggregate(rows,champ,k)) for k in keys if k!=champ],fields)
    delta = aggregate(rows,champ,"v4")
    passed = champ != "v4" and delta["score"] > 0 and min(delta["p20"],delta["dd"]) >= 0
    lines += ["",f"按事先的替代门槛，**{'通过历史检验，优先进入模拟对照，不自动发布' if passed else '未证明应替换 v4'}**。"
              "若相位极差或延迟测试仍大，即便通过也不能称为不挑起点的最优方案。"]
    lines += ["","### 仓位相匹配时：按调仓周期检验","","|周期与比较|收益差|P20差|回撤改善|极差变化|仓位变化|评分差|",header[1]]
    table([(f"{n} 日 vs matched",aggregate(rows,champ,"matched",n)) for n in (3,10,20)],fields)
    phases = [p for s in rows for p in s["phases"]]
    error = [abs(p[champ]["exp"]-p["matched"]["exp"]) for p in phases]
    flips = sum(p[champ]["ret"]*p["lag"]["ret"]<0 for p in phases)
    lagdiff = median(median(abs(p[champ]["ret"]-p["lag"]["ret"]) for p in s["phases"]) for s in rows)
    lines += ["",f"matched 是事后逐路径匹配日均实际仓位的诊断，不能交易；匹配误差中位 {median(error):.3f} pp，最大 {max(error):.3f} pp。fix50/100 则是可预先设置的固定上限，并非保证实际持仓。",
              f"lag 仅将入选预算滞后一个交易日，股票名单和成交日不变。年度收益绝对变化（策略内、策略间两级中位）{lagdiff:.2f} pp，盈亏翻转 {flips}/{len(phases)} 条路径。", "",
              "## 不选股也会敏感吗？v4 在沪深300上的独立对照", "",
              "下表直接取自既有 v4 择时审计的逐起点结果。只持指数、次日开盘、无费用，按同一窗口的不同调仓起点比较；matched 仍为事后同平均暴露。这里不将指数当成可成交 ETF。","",
              "|年度截至|周期|v4最差收益 %|v4最好收益 %|v4极差 pp|matched极差 pp|固定100%极差 pp|",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for _,end in WINDOWS[-2:]:
        index = load(ROOT/"reports"/"v4-timing"/f"{end}.json")["index"]
        for n in (3,10,20):
            g = index[str(n)]
            def bounds(k):
                a = [p[k]["ret"] for p in g]
                return min(a),max(a),max(a)-min(a)
            stats = *bounds("v4"),bounds("matched")[2],bounds("full")[2]
            lines.append(f"|{end}|{n}|"+"|".join(f"{x:+.2f}" for x in stats)+"|")
    audit = load(ROOT/"reports"/"v4-timing"/"2026-12-01.json")
    cci = next(s for s in audit["strategies"] if s["id"]=="t11-cci-breakout")
    a,b = [p["v4"]["ret"] for p in cci["phases"][:2]]
    lines += ["", f"个股例子：同一最新年度，CCI 突破的默认起点收益 {a:+.2f}%，"
              f"首个调仓信号推迟一交易日后 {b:+.2f}%，相差 {abs(a-b):.2f} pp。"
              "这同时改变选股日和仓位读取日，不能把全部差距归于仓位层。"
              "同一天的历史评分不因起点改变；变的是被调仓日抽中的分数及其作用的持有期。"]
    lines += ["","## 数据和边界","",
              "|区间|交易日数|策略数|起点路径数|窗口指纹|","|---|---:|---:|---:|---|"]
    for d in docs:
        w = d["window"]
        lines.append(f"|{w['start']} 至 {w['end']}|{d['days']}|{len(d['strategies'])}|"
                     f"{sum(len(s['phases']) for s in d['strategies'])}|`{w['digest']}`|")
    for d in docs[-2:]:
        old = load(ROOT/"reports"/"v4-timing"/f"{d['window']['end']}.json")
        lookup = {s['id']:s['phases'] for s in old['strategies']}
        same = sum(all(p['v4'][k]==lookup[s['id']][i]['v4'][k] for k in ('ret','dd','exp'))
                   for s in d['strategies'] for i,p in enumerate(s['phases']))
        count = sum(len(s['phases']) for s in d['strategies'])
        lines += ["",f"{d['window']['end']}：独立复核原 v4 的收益、回撤、仓位三项，"
                  f"与既有审计完全一致 {same}/{count} 条。"]
    lines += ["", "仅使用这四个历史行情年度、当前存续策略（可能有选择偏差）。共享行情的策略和调仓起点不独立。近期年份已在此前研究中看过，不是真正的前瞻样本。"
              "不优化选股规则、买卖成本、阈值或仓位档位，也未验证独立逐日调仓。预算每日含预热检查，缺数则研究停止；不把缺失数据当空仓收益。"]
    (OUT/"report.md").write_text("\n".join(lines)+"\n",encoding="utf8")


if __name__=="__main__":
    render()
