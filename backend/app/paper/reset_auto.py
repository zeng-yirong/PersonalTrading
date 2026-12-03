"""One-time, transactional cutover of the automatic paper ledgers."""
import json

from app.db import connection, now_iso

KEY = "five-to-three-v1"
SLOTS = (1, 3, 5)  # Keep the original IDs of the short, mid and long mandates.
_TABLES = {
    "memory_index": """kind = '组合复盘' AND EXISTS (
        SELECT 1 FROM paper_book_days d WHERE d.id=memory_index.ref_id AND d.slot>0
    )""",
    "paper_books": "slot > 0",
    "paper_book_days": "slot > 0",
    "paper_mandates": "slot > 0",
    "paper_profiles": "slot > 0",
    "paper_policies": "slot > 0",
    "paper_adaptations": "slot > 0",
    "paper_trials": "1",
    "paper_exit_outcomes": "1",
    "paper_intent_days": "slot > 0",
    "paper_intent_trial_days": "1",
    "paper_budget_pilot_days": "1",
    "evolution_proposals": "slot > 0 AND target = 'paper_param'",
}


def migrate(conn):
    """Called after schema upgrades, before any background worker starts."""
    conn.execute("BEGIN IMMEDIATE")
    if conn.execute("SELECT 1 FROM paper_auto_archive WHERE key=?", (KEY,)).fetchone():
        return
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    cutoff = conn.execute("SELECT MAX(day) FROM paper_book_days WHERE slot>0").fetchone()[0]
    counts = {}
    for table, where in _TABLES.items():
        if table not in tables:
            continue
        if table == "memory_index" and any(r[1] == "book_slot" for r in conn.execute("PRAGMA table_info(memory_index)")):
            where = f"kind = '组合复盘' AND (book_slot>0 OR (book_slot IS NULL AND ({where})))"
        rows = conn.execute(f"SELECT * FROM {table} WHERE {where}").fetchall()
        if not rows:
            continue
        counts[table] = len(rows)
        conn.executemany(
            "INSERT INTO paper_auto_archive_rows(key,table_name,payload) VALUES(?,?,?)",
            ((KEY, table, json.dumps(dict(r), ensure_ascii=False)) for r in rows),
        )
        if table == "memory_index" and "memory_fts" in tables:
            conn.executemany("DELETE FROM memory_fts WHERE rowid=?", ((r["id"],) for r in rows))
        conn.execute(f"DELETE FROM {table} WHERE {where}")
    conn.execute("INSERT INTO paper_auto_archive(key,archived_at,last_day,counts_json) VALUES(?,?,?,?)",
                 (KEY, now_iso(), cutoff, json.dumps(counts)))


def summary():
    with connection() as conn:
        row = conn.execute("SELECT * FROM paper_auto_archive WHERE key=?", (KEY,)).fetchone()
    if not row:
        return None
    result = dict(row)
    result["counts"] = json.loads(result.pop("counts_json"))
    return result


def archived_rows(table):
    if table not in _TABLES:
        raise ValueError("未知的归档表")
    with connection() as conn:
        return [json.loads(r[0]) for r in conn.execute(
            "SELECT payload FROM paper_auto_archive_rows WHERE key=? AND table_name=? ORDER BY id",
            (KEY, table),
        )]
