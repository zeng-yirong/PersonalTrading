"""业务库快照：把 SQLite 业务库导出为可跟踪、可恢复的 SQL 文本。

行情库 ``data/market.duckdb`` 体积太大且可重新同步，继续留在 git 之外；
业务库 ``data/personaltrading.db`` 里的推演、建议、评审、技能版本等
**不可再生**，因此每天导出为 ``business-db/personaltrading.sql`` 并提交。

设计取舍：
* 导出的是 SQL 文本而不是 33 MB 的二进制 ``.db``：可 diff、可 review、
  git 压缩率高，也不会把 WAL/SHM 或半写状态带进版本库；
* 用只读连接 + 单个读事务取一致快照，服务在跑也能安全导出；
* FTS5 的 shadow 表不导出，改为导出虚拟表本身的行，恢复时由 SQLite
  重建索引；
* 导出结果对同一份数据是确定性的（按 rowid 排序、固定转义），便于判断
  “今天到底有没有变化”。

CLI 见 ``scripts/sync_business_db.py``。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

FORMAT = 1
DEFAULT_DB = Path("data") / "personaltrading.db"
DEFAULT_OUT = Path("business-db")
SQL_NAME = "personaltrading.sql"
MANIFEST_NAME = "manifest.json"

_FTS_SHADOW_SUFFIXES = ("data", "idx", "content", "docsize", "config")


def _quote(value: object) -> str:
    """把 Python 值转成 SQLite 字面量。"""
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "NULL"
        if math.isinf(value):
            return "9e999" if value > 0 else "-9e999"
        return repr(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "X'" + bytes(value).hex() + "'"
    text = str(value).replace("'", "''")
    return "'" + text + "'"


def _connect_readonly(path: Path) -> sqlite3.Connection:
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _is_virtual(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "select sql from sqlite_master where type='table' and name=?", (table,)
    ).fetchone()
    return bool(row and row[0] and row[0].lstrip().upper().startswith("CREATE VIRTUAL TABLE"))


def _shadow_tables(conn: sqlite3.Connection) -> set[str]:
    shadows: set[str] = set()
    rows = conn.execute(
        "select name from sqlite_master where type='table' and sql like 'CREATE VIRTUAL TABLE%'"
    ).fetchall()
    for (name,) in rows:
        shadows.update(f"{name}_{suffix}" for suffix in _FTS_SHADOW_SUFFIXES)
    return shadows


def _without_rowid(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "select sql from sqlite_master where type='table' and name=?", (table,)
    ).fetchone()
    return bool(row and row[0] and "WITHOUT ROWID" in row[0].upper())


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    """可见列；跳过 generated 列（hidden 2/3）。"""
    return [
        row[1]
        for row in conn.execute(f'pragma table_xinfo("{table}")')
        if row[6] == 0
    ]


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    names = [
        row[0]
        for row in conn.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%' "
            "and sql not like 'CREATE VIRTUAL TABLE%' order by name"
        )
    ]
    counts = {}
    for name in names:
        if name in _shadow_tables(conn):
            continue
        counts[name] = conn.execute(f'select count(*) from "{name}"').fetchone()[0]
    # FTS 虚拟表也算一张业务表
    for (name,) in conn.execute(
        "select name from sqlite_master where type='table' and sql like 'CREATE VIRTUAL TABLE%'"
    ):
        counts[name] = conn.execute(f'select count(*) from "{name}"').fetchone()[0]
    return counts


def _objects(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    shadows = _shadow_tables(conn)
    rows = conn.execute(
        "select type, name, sql from sqlite_master "
        "where sql is not null and name not like 'sqlite_%' "
        "order by case type when 'table' then 0 when 'index' then 1 "
        "when 'trigger' then 2 else 3 end, name"
    ).fetchall()
    return [(t, n, s) for (t, n, s) in rows if n not in shadows]


def _row_blocks(
    conn: sqlite3.Connection, table: str, batch: int = 50
) -> Iterator[str]:
    cols = _columns(conn, table)
    virtual = _is_virtual(conn, table)
    col_sql = ", ".join(f'"{c}"' for c in cols)
    if virtual:
        # FTS5 表：显式带 rowid 插入普通列，SQLite 会重建索引
        select_sql = f'select rowid, {col_sql} from "{table}"'
        prefix = f'INSERT INTO "{table}"(rowid, {col_sql}) VALUES '
    else:
        select_sql = f'select {col_sql} from "{table}"'
        if not _without_rowid(conn, table):
            select_sql += " order by rowid"
        prefix = f'INSERT INTO "{table}"({col_sql}) VALUES '

    values: list[str] = []
    for row in conn.execute(select_sql):
        values.append("(" + ", ".join(_quote(v) for v in row) + ")")
        if len(values) >= batch:
            yield prefix + ", ".join(values) + ";\n"
            values = []
    if values:
        yield prefix + ", ".join(values) + ";\n"


def _sequence_lines(conn: sqlite3.Connection) -> Iterator[str]:
    exists = conn.execute(
        "select 1 from sqlite_master where type='table' and name='sqlite_sequence'"
    ).fetchone()
    if not exists:
        return
    rows = conn.execute("select name, seq from sqlite_sequence order by name").fetchall()
    if not rows:
        return
    yield "DELETE FROM sqlite_sequence;\n"
    for name, seq in rows:
        yield f"INSERT INTO sqlite_sequence(name, seq) VALUES ({_quote(name)}, {_quote(seq)});\n"


def iter_dump(conn: sqlite3.Connection) -> Iterator[str]:
    """生成完整、可恢复的 SQL 文本。"""
    objects = _objects(conn)
    tables = [(n, s) for (t, n, s) in objects if t == "table"]
    indexes = [(n, s) for (t, n, s) in objects if t == "index"]
    triggers = [(n, s) for (t, n, s) in objects if t == "trigger"]
    views = [(n, s) for (t, n, s) in objects if t == "view"]

    yield "PRAGMA foreign_keys=OFF;\n"
    yield "BEGIN TRANSACTION;\n"
    for _, sql in tables:
        yield sql.rstrip(";") + ";\n"
    for name, _ in tables:
        yield from _row_blocks(conn, name)
    yield from _sequence_lines(conn)
    for _, sql in indexes:
        yield sql.rstrip(";") + ";\n"
    for _, sql in triggers:
        yield sql.rstrip(";") + ";\n"
    for _, sql in views:
        yield sql.rstrip(";") + ";\n"
    yield "COMMIT;\n"


def _schema_hash(conn: sqlite3.Connection) -> str:
    digest = hashlib.sha256()
    for kind, name, sql in _objects(conn):
        digest.update(f"{kind}\0{name}\0{sql}\0".encode("utf-8"))
    return digest.hexdigest()


def export(
    db_path: Path | str = DEFAULT_DB,
    out_dir: Path | str = DEFAULT_OUT,
    *,
    exported_at: str | None = None,
) -> dict:
    """导出业务库并写 manifest。返回 manifest 内容。"""
    db_path = Path(db_path)
    out_dir = Path(out_dir)
    if not db_path.exists():
        raise FileNotFoundError(f"业务库不存在：{db_path}")
    out_dir.mkdir(parents=True, exist_ok=True)
    sql_path = out_dir / SQL_NAME
    tmp_path = out_dir / (SQL_NAME + ".tmp")

    digest = hashlib.sha256()
    conn = _connect_readonly(db_path)
    try:
        conn.execute("BEGIN")
        counts = table_counts(conn)
        schema_hash = _schema_hash(conn)
        with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
            for chunk in iter_dump(conn):
                fh.write(chunk)
                digest.update(chunk.encode("utf-8"))
        conn.execute("COMMIT")
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()

    os.replace(tmp_path, sql_path)
    manifest = {
        "format": FORMAT,
        "database": db_path.name,
        "sql": SQL_NAME,
        "sha256": digest.hexdigest(),
        "schema_sha256": schema_hash,
        "bytes": sql_path.stat().st_size,
        "tables": len(counts),
        "rows": sum(counts.values()),
        "table_rows": counts,
        "exported_at": exported_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (out_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return manifest


def restore(
    sql_path: Path | str,
    target: Path | str,
    *,
    force: bool = False,
    expect: dict | None = None,
) -> dict:
    """把快照恢复成一个新的 SQLite 文件；默认拒绝覆盖已有文件。"""
    sql_path = Path(sql_path)
    target = Path(target)
    if target.exists() and not force:
        raise FileExistsError(f"目标已存在：{target}（要覆盖请加 --force）")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(target.name + ".tmp")
    tmp_path.unlink(missing_ok=True)
    text = sql_path.read_text(encoding="utf-8")
    conn = sqlite3.connect(tmp_path)
    try:
        conn.executescript(text)
        conn.commit()
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = table_counts(conn)
    finally:
        conn.close()
    if integrity != "ok":
        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"恢复后 integrity_check={integrity}")
    if expect:
        for name, expected in expect.items():
            actual = counts.get(name)
            if actual != expected:
                tmp_path.unlink(missing_ok=True)
                raise RuntimeError(f"表 {name} 行数不一致：期望 {expected}，实际 {actual}")
    os.replace(tmp_path, target)
    return {"target": str(target), "integrity": integrity, "tables": len(counts), "rows": sum(counts.values())}


def verify(
    sql_path: Path | str,
    manifest: dict,
    workdir: Path | str,
) -> dict:
    """恢复到一个临时文件并逐表核对行数。"""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / "restore-check.db"
    target.unlink(missing_ok=True)
    result = restore(sql_path, target, expect=manifest.get("table_rows"))
    target.unlink(missing_ok=True)
    return result


def read_manifest(out_dir: Path | str = DEFAULT_OUT) -> dict:
    path = Path(out_dir) / MANIFEST_NAME
    if not path.exists():
        raise FileNotFoundError(f"没有快照清单：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def digest_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
