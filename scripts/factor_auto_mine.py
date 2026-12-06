"""Automatic factor-mining scheduler.

    python scripts/factor_auto_mine.py --daily
    python scripts/factor_auto_mine.py --weekly
    python scripts/factor_auto_mine.py --daemon
    python scripts/factor_auto_mine.py --status

The scheduler is intentionally separate from FastAPI and from the worker. It
only enqueues idempotent jobs; ``factor_worker.py`` executes them.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.data import store  # noqa: E402
from app.factor import auto_mine, zoo  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 自动因子挖掘调度器")
    parser.add_argument("--daily", action="store_true")
    parser.add_argument("--weekly", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--interval", type=float, default=30.0)
    args = parser.parse_args()

    store.init_schema()
    zoo.init_schema()

    if args.status:
        print(json.dumps(auto_mine.status(), ensure_ascii=False, indent=2, default=str))
        return 0

    if args.daily:
        print(json.dumps(auto_mine.run_daily(force=args.force),
                         ensure_ascii=False, indent=2, default=str))
        return 0

    if args.weekly:
        print(json.dumps(auto_mine.run_weekly(force=args.force),
                         ensure_ascii=False, indent=2, default=str))
        return 0

    if args.daemon:
        print(f"[auto-mine] daemon started, interval={args.interval}s", flush=True)
        last_status = ""
        while True:
            try:
                for mode in auto_mine.due():
                    result = auto_mine.run(mode, force=args.force)
                    print(
                        f"[auto-mine] {mode}: enqueued={len(result['enqueued'])} "
                        f"skipped={result['skipped']} reason={result['reason']}",
                        flush=True,
                    )
                current = json.dumps(auto_mine.status(), ensure_ascii=False, default=str)
                if current != last_status:
                    print(current, flush=True)
                    last_status = current
            except Exception as exc:  # noqa: BLE001 - daemon must survive a bad cycle
                print(f"[auto-mine] error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            time.sleep(max(5.0, float(args.interval)))

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
