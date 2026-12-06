"""按周期退出规则重算整个策略库的成绩（带心跳，便于观察进度）。

顺序与「全量回测」一致：周度批次（1y + 2y）→ 稳定性批次（多起点）→ 预设前 10 重跑 → ladder 裁判。
单次回测约 16–30 秒，160 次批次 + 稳定性重算，整体预计 60–100 分钟。
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import connection, init_db  # noqa: E402
from app.strategy import refresh  # noqa: E402

STOP = threading.Event()
STARTED = time.time()


def heartbeat() -> None:
    while not STOP.wait(120):
        elapsed = int(time.time() - STARTED)
        try:
            with connection() as conn:
                batches = dict(conn.execute(
                    "SELECT batch_id, COUNT(*) FROM strategy_runs GROUP BY batch_id").fetchall())
                latest = conn.execute(
                    "SELECT MAX(created_at) FROM strategy_runs").fetchone()[0]
        except Exception as exc:  # noqa: BLE001
            batches, latest = {"error": str(exc)[:60]}, None
        print(f"[{elapsed // 60} 分 {elapsed % 60} 秒] 运行中，strategy_runs={batches}，最近写入 {latest}",
              flush=True)


def main() -> int:
    init_db()
    thread = threading.Thread(target=heartbeat, daemon=True)
    thread.start()
    try:
        outcome = refresh.full(limit=10)
    finally:
        STOP.set()
    print(json.dumps({
        "elapsed_s": int(time.time() - STARTED),
        "batch_id": outcome.get("batch_id"),
        "rows": outcome.get("rows"),
        "graded": outcome.get("graded"),
        "refreshed": outcome.get("refreshed"),
        "failed": outcome.get("failed"),
        "ladder": outcome.get("ladder"),
        "presets": [{"id": item["id"], "label": item["label"],
                     "median": item.get("median_return_pct")}
                    for item in (outcome.get("presets") or [])],
    }, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
