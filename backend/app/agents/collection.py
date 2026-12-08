"""每日样本采集的纯逻辑：选标的、看进度、刷新复盘。

只做确定性计算；模型调用在 `scripts/collect_evolution_samples.py`，这样默认
dry-run 不会误花钱。
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Optional

from app.agents import diagnose
from app.db import connection

DEFAULT_POOL = (
    "600519", "000001", "600036", "601318", "600276", "600030", "600887",
    "601166", "000333", "000651", "600900", "601088", "600028", "601857",
    "600585", "000858", "002415", "300750", "600309", "601012",
    "510300", "510500", "588000", "512880", "512690", "159915", "512480",
    "515790", "516160", "159949",
)
TARGET_CONTEXTS = 30
TARGET_D20 = 30
TARGET_ADVICE_DAYS = 30
TARGET_JUDGED = 30


def _today() -> str:
    from app.data import store

    latest = store.latest_trade_date()
    return str(latest or date.today())


def existing_today(day: Optional[str] = None) -> set[str]:
    day = day or _today()
    with connection() as db:
        return {
            str(row["symbol"])
            for row in db.execute(
                "SELECT DISTINCT symbol FROM agent_runs WHERE as_of=?", (day,),
            )
        }


def run_counts() -> dict[str, int]:
    with connection() as db:
        return {
            str(row["symbol"]): int(row["n"])
            for row in db.execute(
                "SELECT symbol, COUNT(*) AS n FROM agent_runs GROUP BY symbol"
            )
        }


def choose_symbols(
    pool: Iterable[str] = DEFAULT_POOL,
    *,
    per_day: int = 3,
    day: Optional[str] = None,
) -> list[str]:
    """按历史运行次数从少到多挑，跳过当天已跑的；确定性。"""
    ordered = list(dict.fromkeys(str(item) for item in pool))
    done = existing_today(day)
    counts = run_counts()
    candidates = [item for item in ordered if item not in done]
    candidates.sort(key=lambda item: (counts.get(item, 0), ordered.index(item)))
    return candidates[:max(0, per_day)]


def agent_progress() -> dict[str, Any]:
    result = diagnose.summarize(diagnose.load_records())
    readiness = result["readiness"]
    return {
        "contexts": readiness["unique_contexts"],
        "reviewed": readiness["unique_reviewed"],
        "d5": readiness["with_d5"],
        "d20": readiness["with_d20"],
        "blocks": readiness["blocks"],
        "target_contexts": TARGET_CONTEXTS,
        "target_d20": TARGET_D20,
        "ready": readiness["enough_for_promotion"],
    }


def manual_progress() -> dict[str, Any]:
    with connection() as db:
        days = db.execute("SELECT COUNT(DISTINCT day) FROM manual_advice").fetchone()[0]
        judged = db.execute(
            "SELECT COUNT(*) FROM manual_advice_outcomes WHERE verdict IN ('正确','错误')"
        ).fetchone()[0]
        latest = db.execute("SELECT MAX(day) FROM manual_advice").fetchone()[0]
    return {
        "days": int(days or 0),
        "judged": int(judged or 0),
        "latest": latest,
        "target_days": TARGET_ADVICE_DAYS,
        "target_judged": TARGET_JUDGED,
        "ready": int(days or 0) >= TARGET_ADVICE_DAYS and int(judged or 0) >= TARGET_JUDGED,
    }


def today_advice_exists(day: Optional[str] = None) -> bool:
    day = day or _today()
    with connection() as db:
        return bool(db.execute("SELECT 1 FROM manual_advice WHERE day=?", (day,)).fetchone())


def refresh() -> dict[str, Any]:
    """独立刷新两条反馈链，保留实际写入数及可见的失败信息。"""
    from app.paper import review as review_module
    from app.paper.advice import outcomes

    written_reviews = 0
    written_advice = 0
    errors = {}
    try:
        result = review_module.refresh(limit=500)
        written_reviews = result["written"]
        experience_error = (result.get("experiences") or {}).get("error")
        if experience_error:
            errors["experiences"] = experience_error
    except Exception as exc:  # noqa: BLE001 - 另一条反馈链仍应运行
        errors["reviews"] = f"{type(exc).__name__}: {exc}"
    try:
        written_advice = outcomes.refresh(limit=100, strict=True)
    except Exception as exc:  # noqa: BLE001
        errors["advice"] = f"{type(exc).__name__}: {exc}"
    return {"reviews": written_reviews, "advice": written_advice, "errors": errors}
