"""业务库快照的导出 / 恢复 / 校验。"""

from __future__ import annotations

import sqlite3

import pytest

from app.data import business_snapshot as snap


def _seed(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE account (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            cash REAL,
            payload BLOB
        );
        INSERT INTO account(name, cash, payload) VALUES
            ('manual', 100000.5, X'00ff10'),
            ('paper', NULL, NULL);
        CREATE TABLE note (id INTEGER PRIMARY KEY, body TEXT);
        INSERT INTO note(body) VALUES ('贵州茅台 研究笔记');
        CREATE VIRTUAL TABLE note_fts USING fts5(body, tokenize='trigram');
        INSERT INTO note_fts(rowid, body) VALUES (1, '贵州茅台 研究笔记');
        CREATE INDEX idx_note_body ON note(body);
        """
    )
    conn.commit()
    conn.close()


def test_export_and_restore_roundtrip(tmp_path):
    db = tmp_path / "business.db"
    _seed(db)
    out = tmp_path / "snap"

    manifest = snap.export(db, out)
    assert manifest["tables"] == 3
    assert manifest["rows"] == 4
    assert manifest["table_rows"]["account"] == 2
    assert manifest["sha256"] == snap.digest_file(out / snap.SQL_NAME)

    text = (out / snap.SQL_NAME).read_text(encoding="utf-8")
    assert "CREATE VIRTUAL TABLE note_fts" in text
    assert "note_fts_data" not in text
    assert "INSERT INTO \"note_fts\"" in text

    target = tmp_path / "restored.db"
    result = snap.restore(out / snap.SQL_NAME, target, expect=manifest["table_rows"])
    assert result["integrity"] == "ok"

    conn = sqlite3.connect(target)
    assert conn.execute("select count(*) from account").fetchone()[0] == 2
    assert conn.execute("select payload from account where name='manual'").fetchone()[0] == b"\x00\xff\x10"
    assert conn.execute("select count(*) from note_fts where note_fts match '贵州茅台'").fetchone()[0] == 1
    # AUTOINCREMENT 序列随恢复保留，不会复用已删除的 id
    conn.execute("insert into account(name) values ('new')")
    assert conn.execute("select max(id) from account").fetchone()[0] == 3
    conn.close()


def test_export_is_deterministic(tmp_path):
    db = tmp_path / "business.db"
    _seed(db)
    first = snap.export(db, tmp_path / "a")
    second = snap.export(db, tmp_path / "b")
    assert first["sha256"] == second["sha256"]
    assert first["table_rows"] == second["table_rows"]


def test_restore_refuses_existing_target(tmp_path):
    db = tmp_path / "business.db"
    _seed(db)
    out = tmp_path / "snap"
    snap.export(db, out)
    target = tmp_path / "restored.db"
    target.write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError):
        snap.restore(out / snap.SQL_NAME, target)
    assert target.read_text(encoding="utf-8") == "keep"

    snap.restore(out / snap.SQL_NAME, target, force=True)
    conn = sqlite3.connect(target)
    assert conn.execute("select count(*) from account").fetchone()[0] == 2
    conn.close()


def test_verify_reports_row_mismatch(tmp_path):
    db = tmp_path / "business.db"
    _seed(db)
    out = tmp_path / "snap"
    manifest = snap.export(db, out)
    manifest["table_rows"]["account"] = 99

    with pytest.raises(RuntimeError, match="account"):
        snap.verify(out / snap.SQL_NAME, manifest, tmp_path / "work")
