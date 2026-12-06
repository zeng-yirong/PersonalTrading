"""把业务库导出成可提交的 SQL 快照，并可选地 commit / push。

    python scripts/sync_business_db.py                 # 导出到 business-db/
    python scripts/sync_business_db.py --commit        # 导出 + 提交 business-db/
    python scripts/sync_business_db.py --push          # 导出 + 提交 + 推送
    python scripts/sync_business_db.py status          # 看本地快照与数据库是否一致
    python scripts/sync_business_db.py verify          # 恢复到临时库并逐表核对行数
    python scripts/sync_business_db.py restore --to data/restored.db

行情库 ``data/market.duckdb`` 不进 git；业务库 ``data/personaltrading.db``
以 ``business-db/personaltrading.sql`` 的形式跟踪，恢复命令见 README。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.data import business_snapshot as snap  # noqa: E402

DEFAULT_DB = ROOT / snap.DEFAULT_DB
DEFAULT_OUT = ROOT / snap.DEFAULT_OUT


def _mb(size: int) -> str:
    return f"{size / 1024 / 1024:.2f} MB"


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=ROOT, text=True, capture_output=True, encoding="utf-8", errors="replace"
    )


def _commit_and_push(manifest: dict, push: bool) -> int:
    add = _git("add", "--", "business-db")
    if add.returncode != 0:
        print(f"[失败] git add：{add.stderr.strip()}", file=sys.stderr)
        return 1
    staged = _git("diff", "--cached", "--quiet", "--", "business-db")
    if staged.returncode == 0:
        print("business-db 没有变化，跳过提交")
        return 0
    day = manifest["exported_at"][:10]
    message = f"chore(data): sync business DB snapshot {day}"
    commit = _git("commit", "-m", message, "--", "business-db")
    if commit.returncode != 0:
        print(f"[失败] git commit：{commit.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"已提交：{message}")
    if not push:
        return 0
    pushed = _git("push", "origin", "HEAD")
    if pushed.returncode != 0:
        print(f"[失败] git push：{pushed.stderr.strip()}", file=sys.stderr)
        return 1
    print("已推送到 origin")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    manifest = snap.export(args.db, args.out)
    print(f"快照：{Path(args.out) / snap.SQL_NAME}")
    print(
        f"  {manifest['tables']} 张表｜{manifest['rows']:,} 行｜"
        f"{_mb(manifest['bytes'])}｜sha256 {manifest['sha256'][:12]}"
    )
    if args.commit or args.push:
        return _commit_and_push(manifest, push=args.push)
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    out = Path(args.out)
    manifest = snap.read_manifest(out)
    sql_path = out / manifest["sql"]
    print(f"导出时间：{manifest['exported_at']}")
    print(f"快照文件：{sql_path}")
    print(
        f"  {manifest['tables']} 张表｜{manifest['rows']:,} 行｜"
        f"{_mb(manifest['bytes'])}｜sha256 {manifest['sha256'][:12]}"
    )
    if not sql_path.exists():
        print("[缺失] 快照文件不存在，请先运行 export")
        return 1
    actual = snap.digest_file(sql_path)
    ok = actual == manifest["sha256"]
    print(f"校验：{'一致' if ok else '不一致'}")
    return 0 if ok else 1


def _cmd_restore(args: argparse.Namespace) -> int:
    manifest = None
    try:
        manifest = snap.read_manifest(Path(args.sql).parent)
    except FileNotFoundError:
        pass
    result = snap.restore(
        args.sql, args.to, force=args.force, expect=(manifest or {}).get("table_rows")
    )
    print(f"已恢复：{result['target']}")
    print(f"  integrity {result['integrity']}｜{result['tables']} 张表｜{result['rows']:,} 行")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    out = Path(args.out)
    manifest = snap.read_manifest(out)
    sql_path = out / manifest["sql"]
    with tempfile.TemporaryDirectory(prefix="pt-restore-") as tmp:
        result = snap.verify(sql_path, manifest, tmp)
    print(
        f"恢复校验通过：{result['tables']} 张表｜{result['rows']:,} 行｜"
        f"integrity {result['integrity']}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PersonalTrading 业务库快照")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="业务库路径")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="快照目录")
    parser.add_argument("--commit", action="store_true", help="导出后提交 business-db/")
    parser.add_argument("--push", action="store_true", help="导出后提交并推送（隐含 --commit）")
    sub = parser.add_subparsers(dest="command")

    status = sub.add_parser("status", help="检查快照与清单是否一致")
    status.add_argument("--out", default=str(DEFAULT_OUT))
    status.set_defaults(func=_cmd_status)

    restore = sub.add_parser("restore", help="恢复快照到新库")
    restore.add_argument("--sql", default=str(DEFAULT_OUT / snap.SQL_NAME))
    restore.add_argument("--to", required=True)
    restore.add_argument("--force", action="store_true", help="允许覆盖已存在的目标")
    restore.set_defaults(func=_cmd_restore)

    verify = sub.add_parser("verify", help="恢复到临时库并核对行数")
    verify.add_argument("--out", default=str(DEFAULT_OUT))
    verify.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    if args.command is None:
        return _cmd_export(args)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
