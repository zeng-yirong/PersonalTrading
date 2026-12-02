"""Offline cold-start sensitivity audit; neither strategy archive nor presets are updated."""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.strategy import stability


def run(start, end, out):
    report = stability.calculate(start, end, stability.population(include_templates=False))
    results, days = report["strategies"], report["days"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [f"# 活跃策略调仓起点敏感性：{start} 至 {end}", "",
             f"{len(results)} 条，{days} 个交易日。market_v4，各相位同日空仓起步，"
             "首次信号前持现金。保留引擎的短尾处理；不等于跨年继承持仓的实盘路径。",
             "收益为扣费区间收益（%），极差单位为百分点；按极差降序排列。", "",
             "|策略|ID|调仓间隔|默认收益|最差|中位|最好|极差|盈利起点|",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in sorted(results, key=lambda r: -r["spread"]):
        n = len(r["phases"])
        lines.append(f"|{r['name']}|{r['id']}|{n}|{r['default']:.2f}|{r['low']:.2f}|"
                     f"{r['median']:.2f}|{r['high']:.2f}|{r['spread']:.2f}|{r['profitable']}/{n}|")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run(args.start, args.end, args.out)
