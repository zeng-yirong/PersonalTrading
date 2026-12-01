"""后台任务：全量回测要 12–15 分钟，HTTP 同步等待必然超时。

做法很小：一个进程内字典 + 线程。没有持久化——进程重启就丢，重跑即可。
状态：``running`` / ``done`` / ``failed``，附带 ``result`` 或 ``error``。
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime
from typing import Any, Callable, Optional

_JOBS: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
KEEP = 10


def _prune() -> None:
    if len(_JOBS) <= KEEP:
        return
    finished = [key for key, job in _JOBS.items() if job["status"] != "running"]
    for key in finished[: max(0, len(_JOBS) - KEEP)]:
        _JOBS.pop(key, None)


def start(kind: str, func: Callable[[], Any]) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _LOCK:
        _JOBS[job_id] = {
            "id": job_id,
            "kind": kind,
            "status": "running",
            "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "finished_at": None,
            "result": None,
            "error": "",
        }
        _prune()

    def worker() -> None:
        try:
            result = func()
        except Exception as exc:  # noqa: BLE001 - 任务失败要能查
            with _LOCK:
                _JOBS[job_id].update(
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                    finished_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                )
            return
        with _LOCK:
            _JOBS[job_id].update(
                status="done",
                result=result,
                finished_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            )

    threading.Thread(target=worker, name=f"job-{kind}-{job_id}", daemon=True).start()
    return job_id


def get(job_id: str) -> Optional[dict[str, Any]]:
    with _LOCK:
        job = _JOBS.get(job_id)
        return dict(job) if job else None
