"""诊断个股推演深度模式：判断差，还是执行差。

    python scripts/agent_diagnose.py
    python scripts/agent_diagnose.py --markdown reports/agent-desk-diagnosis-2026-12-05.md
    python scripts/agent_diagnose.py --json

只读：不调用模型、不改 skill、不写库。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.agents import diagnose  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="深度模式判断诊断")
    parser.add_argument("--markdown", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    records = diagnose.load_records()
    result = diagnose.summarize(records)

    if args.markdown:
        path = Path(args.markdown)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(diagnose.render_markdown(result), encoding="utf-8")
        if not args.json:
            print(f"已写入 {path}")

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        readiness = result["readiness"]
        print(
            "{} 条 run → {} 个上下文；有评审 {}，T+5 {}，T+20 {}".format(
                result["runs"], readiness["unique_contexts"],
                readiness["unique_reviewed"], readiness["with_d5"], readiness["with_d20"],
            )
        )
        print(f"样本：{readiness['reason']}")
        print(f"动作：{result['actions']}；仓位：{result['positions']}")
        print(f"方向命中：{result['directional']}")
        print(f"批准但 0 仓：{len(result['approved_zero'])} 条")
        print(f"方向/执行冲突：{len(result['direction_execution_conflict'])} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
