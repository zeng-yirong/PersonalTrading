"""Reclassify legacy ``自动挖掘`` zoo rows by their formula family."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.factor import lifecycle, zoo  # noqa: E402


def main() -> int:
    zoo.init_schema()
    changed = lifecycle.reclassify_categories()
    print(f"reclassified={changed}")
    for row in zoo.list_factors():
        print(f"{row['name']}\t{row['status']}\t{row['category']}\t{row['formula_text']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
