"""Persistent factor-mining worker.

The API only enqueues jobs into SQLite. This process claims them atomically and
runs the batch; jobs survive an API restart, and a crashed worker's lease is
reclaimed by ``requeue_stale``.

    python scripts/factor_worker.py --once
    python scripts/factor_worker.py --interval 5
    python scripts/factor_worker.py --stale-minutes 360
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.config import settings  # noqa: E402
from app.data import snapshot  # noqa: E402
from app.factor import governance, lifecycle, mining, zoo  # noqa: E402


def _payload(job: dict) -> dict:
    payload = dict(job.get("payload") or {})
    # The queue row, not the JSON payload, is the source of truth for these
    # fields. Without this, an AI job silently ran the default template batch
    # with budget=300, and the job's own budget/source were ignored.
    payload.setdefault("source", str(job.get("source") or "templates"))
    payload.setdefault("budget", int(job.get("budget") or 300))
    payload.setdefault("batch", job.get("batch"))
    if job.get("seed") is not None:
        payload.setdefault("seed", int(job["seed"]))
    for key in ("start", "end"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            payload[key] = date.fromisoformat(value)
    return payload


def _run(job: dict, worker: str) -> None:
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(30):
            try:
                zoo.heartbeat_job(job["id"], worker)
                zoo.touch_worker(worker, f"job {job['id']}")
            except Exception:  # noqa: BLE001 - heartbeat must not kill the run
                return

    thread = threading.Thread(target=beat, name=f"heartbeat-{job['id']}", daemon=True)
    thread.start()
    try:
        if job.get("source") == "review":
            result = lifecycle.review()
            zoo.finish_job(int(job["id"]), "ok", {"review": result})
        elif job.get("source") == "governance":
            result = governance.review()
            zoo.finish_job(int(job["id"]), "ok", {"governance": result})
        else:
            # Mining is long-running. Use a checkpointed copy so API market
            # reads do not collide with this process's DuckDB write lock.
            research = snapshot.ensure()
            original = settings.market_db_path
            settings.market_db_path = str(research)
            try:
                mining.run_batch(job_id=int(job["id"]), **_payload(job))
            finally:
                settings.market_db_path = original
    except Exception as exc:  # noqa: BLE001 - persist the failure for the API
        zoo.finish_job(
            int(job["id"]), "error", {"error": f"{type(exc).__name__}: {exc}"},
            error=f"{type(exc).__name__}: {exc}",
        )
        print(f"[{worker}] job {job['id']} failed: {exc}", file=sys.stderr)
    finally:
        stop.set()
        thread.join(timeout=2)


def main() -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 因子挖掘持久 worker")
    parser.add_argument("--once", action="store_true", help="只处理一个任务后退出")
    parser.add_argument("--interval", type=float, default=5.0, help="空闲轮询秒数")
    parser.add_argument("--worker-id", default="")
    parser.add_argument("--stale-minutes", type=int, default=360,
                        help="运行超过该时长且无心跳的任务重新入队")
    args = parser.parse_args()

    zoo.init_schema()
    worker = args.worker_id or f"{socket.gethostname()}:{os.getpid()}"
    reclaimed = zoo.requeue_stale(max_age_seconds=max(60, args.stale_minutes * 60))
    if reclaimed:
        print(f"[{worker}] reclaimed {reclaimed} stale job(s)")

    while True:
        zoo.touch_worker(worker, "idle")
        job = zoo.claim_job(worker)
        if job is None:
            if args.once:
                print("queue empty")
                return 0
            time.sleep(max(0.5, float(args.interval)))
            continue
        print(f"[{worker}] claimed job {job['id']} ({job['source']}, budget={job['budget']})")
        _run(job, worker)
        if args.once:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
