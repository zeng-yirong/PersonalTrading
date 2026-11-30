"""Weekly self-adaptation for the five autonomous paper agents.

    python scripts/paper_adapt.py --dry-run     # 只看会怎么改，不落库
    python scripts/paper_adapt.py               # 全自动执行
    python scripts/paper_adapt.py --slot 3      # 只处理一本账
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.data import store  # noqa: E402
from app.paper import adapt, service  # noqa: E402


def _line(result: dict) -> str:
    slot = result.get("slot", "?")
    decision = result.get("decision", "?")
    reason = result.get("reason", "")
    return f"组合 {slot}：{decision}｜{reason}"


def main() -> int:
    parser = argparse.ArgumentParser(description="模拟持仓自适应（全自动）")
    parser.add_argument("--day", help="评估日 YYYY-MM-DD，默认面板最新交易日")
    parser.add_argument("--slot", type=int, help="只处理一本账（1-5）")
    parser.add_argument("--dry-run", action="store_true", help="只评估，不写库")
    args = parser.parse_args()

    day = date.fromisoformat(args.day) if args.day else store.latest_trade_date()
    if day is None:
        print("面板里还没有交易日，先同步行情", file=sys.stderr)
        return 1
    try:
        if args.slot:
            result = adapt.adapt_slot(args.slot, day, dry_run=args.dry_run)
            print(_line(result))
            return 0
        report = adapt.run_all(day, dry_run=args.dry_run)
        for item in report["results"]:
            print(_line(item))
    except service.PaperError as exc:
        print(f"[失败] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
