"""Refresh the read-only research copy of the market database."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.data import snapshot  # noqa: E402


def main() -> int:
    try:
        target = snapshot.refresh()
    except Exception as exc:  # noqa: BLE001
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"研究快照：{target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
