"""SQLite persistence layer.

The project deliberately uses the standard library ``sqlite3`` module so a
local install has no database server dependency.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from app.config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_auto_archive (
    key TEXT PRIMARY KEY, archived_at TEXT NOT NULL, last_day TEXT, counts_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_auto_archive_rows (
    id INTEGER PRIMARY KEY, key TEXT NOT NULL, table_name TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_auto_archive_rows ON paper_auto_archive_rows(key, table_name);
CREATE TABLE IF NOT EXISTS paper_intent_days (
    slot INTEGER NOT NULL, day TEXT NOT NULL, frozen TEXT NOT NULL,
    report TEXT, created_at TEXT NOT NULL, PRIMARY KEY(slot, day)
);
CREATE TABLE IF NOT EXISTS paper_intent_trial_days (
    day TEXT PRIMARY KEY, frozen TEXT NOT NULL, report TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_skill_proposals (
    id INTEGER PRIMARY KEY, parent TEXT NOT NULL, version TEXT NOT NULL UNIQUE,
    day TEXT NOT NULL, body TEXT NOT NULL, evidence TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'testing', UNIQUE(parent)
);
CREATE TABLE IF NOT EXISTS paper_skill_trials (
    proposal_id INTEGER NOT NULL, day TEXT NOT NULL, slot INTEGER NOT NULL,
    frozen TEXT NOT NULL, result TEXT, PRIMARY KEY(proposal_id, day)
);
CREATE TABLE IF NOT EXISTS paper_skill_releases (
    id INTEGER PRIMARY KEY, proposal_id INTEGER NOT NULL, action TEXT NOT NULL,
    at TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist (
    symbol TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    asset_type TEXT NOT NULL DEFAULT 'stock',
    created_at TEXT NOT NULL,
    added_trade_date TEXT,
    added_close REAL,
    added_adj REAL,
    added_source TEXT
);

CREATE TABLE IF NOT EXISTS intraday_cache (
    symbol TEXT PRIMARY KEY,
    trade_date TEXT,
    fetched_at TEXT NOT NULL,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kline (
    symbol TEXT NOT NULL,
    period TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL,
    high REAL,
    low REAL,
    close REAL,
    volume REAL,
    amount REAL,
    source TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (symbol, period, trade_date)
);

CREATE INDEX IF NOT EXISTS idx_kline_symbol_period
    ON kline(symbol, period, trade_date);

CREATE TABLE IF NOT EXISTS fundamentals (
    symbol TEXT PRIMARY KEY,
    name TEXT,
    asset_type TEXT,
    report_date TEXT,
    revenue REAL,
    net_profit REAL,
    roe REAL,
    gross_margin REAL,
    debt_ratio REAL,
    eps REAL,
    bps REAL,
    pe REAL,
    pb REAL,
    total_mv REAL,
    source TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS research_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    model TEXT,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_notes_symbol
    ON research_notes(symbol, created_at DESC);

CREATE TABLE IF NOT EXISTS agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    name TEXT,
    status TEXT NOT NULL,
    model TEXT,
    rounds INTEGER,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    calls INTEGER DEFAULT 0,
    verdict TEXT,
    report TEXT,
    context_json TEXT,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_agent_runs_symbol
    ON agent_runs(symbol, started_at DESC);

CREATE TABLE IF NOT EXISTS agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    node TEXT NOT NULL,
    label TEXT,
    role TEXT,
    round INTEGER,
    status TEXT,
    payload_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_agent_messages_run
    ON agent_messages(run_id, id);

-- ---------------------------------------------------------------- paper account
CREATE TABLE IF NOT EXISTS paper_account (
    id INTEGER PRIMARY KEY,
    name TEXT,
    initial_cash REAL NOT NULL,
    cash REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    name TEXT,
    shares REAL NOT NULL,
    avg_cost REAL NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    run_id INTEGER,
    note TEXT,
    entry_adj REAL              -- 建仓时的累计复权因子，用于拆股/分红后的估值
);

CREATE INDEX IF NOT EXISTS idx_paper_positions_status
    ON paper_positions(status, symbol);

-- 每次技能被加载时留一行：哪个模块、哪个技能、哪一版。推演另有 skill_version
-- 列，这张表覆盖主题 / 选股 / 回测 / 复盘这些没有 run 表的地方。
CREATE TABLE IF NOT EXISTS skill_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    module TEXT NOT NULL,
    ref_id INTEGER,
    skill_id TEXT NOT NULL,
    version TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_skill_calls_module ON skill_calls(module, created_at);

-- 每周把全部预设策略跑一遍近一年回测，结果按超额排序留档。
CREATE TABLE IF NOT EXISTS preset_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    as_of TEXT,
    start TEXT,
    end TEXT,
    rebalance INTEGER,
    top_n INTEGER,
    rows_json TEXT NOT NULL
);

-- 策略库：策略是实体，有状态、有来源、有留档理由。
CREATE TABLE IF NOT EXISTS strategies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    query_json TEXT NOT NULL,
    params_json TEXT,
    source TEXT,                 -- preset | factor_combo | neighbourhood | template | manual
    horizon TEXT NOT NULL DEFAULT 'long',   -- short | mid | long（决定参数与门槛）
    status TEXT NOT NULL,        -- candidate | watch | champion | retired | paused
    created_at TEXT NOT NULL,
    promoted_at TEXT,
    retired_at TEXT,
    retire_reason TEXT,
    notes TEXT,
    invalidation TEXT,           -- 失效条件：什么情况下停用（人工假设必填）
    watch_since TEXT,            -- 进入观察的时间（自动晋级的计时起点）
    provenance_json TEXT         -- 来源：origin / 依据 / 建立时的面板日期
);

CREATE INDEX IF NOT EXISTS idx_strategies_status ON strategies(status);

-- 某条策略在某一批里的成绩（1 年 / 2 年两个窗口分别一行）。
-- An entire comparable one-year cohort is published in one insert. Single-start
-- replays and historical weekly rankings remain independent.
CREATE TABLE IF NOT EXISTS strategy_phase_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    end TEXT NOT NULL,
    budget_mode TEXT NOT NULL,
    created_at TEXT NOT NULL,
    results_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    batch_id INTEGER,
    window TEXT NOT NULL,        -- 1y | 2y
    start TEXT,
    end TEXT,
    metrics_json TEXT NOT NULL,
    periods_json TEXT,          -- 每期持仓（D 来源的画像要用）
    nav_json TEXT,              -- 日净值序列（相关性去重要用）
    rank INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_strategy_runs ON strategy_runs(strategy_id, window, id);

-- 参数扫描：15 个网格点的证据 + 稳健区间推荐（推荐不是"最优"）。
CREATE TABLE IF NOT EXISTS strategy_scans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    params_json TEXT,
    best_rebalance INTEGER,
    best_top_n INTEGER,
    steady INTEGER NOT NULL DEFAULT 0,
    evidence_json TEXT NOT NULL,
    fingerprint TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_strategy_scans ON strategy_scans(strategy_id, id);

-- 策略状态变更审计：自动更新的前提是每一步都能查。
CREATE TABLE IF NOT EXISTS strategy_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    reason TEXT,
    metrics_json TEXT,
    actor TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_strategy_events ON strategy_events(strategy_id, id);

-- 自动升降级台账：每周每策略一行，回答"它为什么没升/没降"。
CREATE TABLE IF NOT EXISTS strategy_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id TEXT NOT NULL,
    batch_end TEXT NOT NULL,
    action TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    reason_code TEXT NOT NULL,
    evidence_json TEXT,
    rule_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(strategy_id, batch_end)
);

CREATE INDEX IF NOT EXISTS idx_strategy_decisions_batch
    ON strategy_decisions(batch_end, strategy_id);

-- 批量挖掘的一次运行：记录"尝试了多少、过了多少"。没有这个分母，多重检验校正无从谈起。
CREATE TABLE IF NOT EXISTS strategy_mining_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    config_json TEXT,
    attempted INTEGER NOT NULL DEFAULT 0,
    prefiltered INTEGER NOT NULL DEFAULT 0,
    backtested INTEGER NOT NULL DEFAULT 0,
    gate_passed INTEGER NOT NULL DEFAULT 0,
    holdout_passed INTEGER NOT NULL DEFAULT 0,
    inserted INTEGER NOT NULL DEFAULT 0,
    elapsed_s REAL,
    note TEXT
);

-- F（AI 自构建）的 token 记账。
CREATE TABLE IF NOT EXISTS ai_generations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    candidates INTEGER,
    batch TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pick_batches (
    id INTEGER PRIMARY KEY,
    trade_date TEXT NOT NULL UNIQUE,
    for_date TEXT,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    fingerprint_json TEXT,
    ranking_batch_id INTEGER,
    rule_version TEXT NOT NULL,
    gate_json TEXT,
    agent_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_picks (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES pick_batches(id),
    symbol TEXT NOT NULL,
    rank INTEGER NOT NULL,
    evidence_json TEXT NOT NULL,
    UNIQUE(batch_id, symbol),
    UNIQUE(batch_id, rank)
);

CREATE TABLE IF NOT EXISTS paper_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id INTEGER,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    shares REAL NOT NULL,
    price REAL NOT NULL,
    fee REAL NOT NULL,
    amount REAL NOT NULL,
    trade_date TEXT NOT NULL,
    run_id INTEGER,
    note TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_books (
    slot INTEGER PRIMARY KEY CHECK(slot BETWEEN 1 AND 5),
    strategy_id TEXT NOT NULL UNIQUE,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS paper_book_days (
    id INTEGER PRIMARY KEY,
    slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 5),
    day TEXT NOT NULL,
    title TEXT NOT NULL,
    lesson TEXT NOT NULL,
    report TEXT NOT NULL,
    UNIQUE(slot, day)
);

CREATE TABLE IF NOT EXISTS paper_nav (
    trade_date TEXT PRIMARY KEY,
    cash REAL NOT NULL,
    market_value REAL NOT NULL,
    total REAL NOT NULL,
    benchmark REAL,
    updated_at TEXT NOT NULL
);

-- 每个模拟盘的章程：周期固定，杠杆与风险预算有上限。改策略可以，改章程不行。
CREATE TABLE IF NOT EXISTS paper_mandates (
    slot INTEGER PRIMARY KEY CHECK(slot BETWEEN 1 AND 5),
    horizon TEXT NOT NULL,
    benchmark TEXT NOT NULL DEFAULT '000300.SH',
    max_positions INTEGER NOT NULL,
    cash_floor_pct REAL NOT NULL DEFAULT 5.0,
    levers_json TEXT,
    created_at TEXT NOT NULL
);

-- 策略是可版本化的实体：active 在跑，shadow 是刚被替换/挑战中的对照，retired 只留档。
CREATE TABLE IF NOT EXISTS paper_policies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slot INTEGER NOT NULL CHECK(slot BETWEEN 1 AND 5),
    version INTEGER NOT NULL,
    parent_id INTEGER,
    strategy_id TEXT,
    name TEXT NOT NULL,
    status TEXT NOT NULL,               -- active | shadow | retired
    spec_json TEXT NOT NULL,
    rationale TEXT,
    evidence_json TEXT,
    effective_from TEXT,
    retired_at TEXT,
    retire_reason TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(slot, version)
);
CREATE INDEX IF NOT EXISTS idx_paper_policies_slot
    ON paper_policies(slot, status, version);

-- 每次自适应裁决：keep / tune / rotate / derisk / revert / reject，全自动也要留理由。
CREATE TABLE IF NOT EXISTS paper_adaptations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slot INTEGER NOT NULL,
    day TEXT NOT NULL,
    trigger TEXT NOT NULL,
    from_policy INTEGER,
    to_policy INTEGER,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    metrics_json TEXT,
    gate_json TEXT,
    decided_by TEXT NOT NULL DEFAULT 'auto',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_paper_adaptations_slot
    ON paper_adaptations(slot, day);

-- 影子账：被替换的旧版本继续按同一成交规则跑一个窗口，用于回答“换策略有没有用”。
CREATE TABLE IF NOT EXISTS paper_trials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    report TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(policy_id, day)
);

-- 进化提案：paper 的经验卡 → 对某个模块的具体改动；候选、验证、生效、回滚都留档。
CREATE TABLE IF NOT EXISTS evolution_proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    scope TEXT NOT NULL,
    target TEXT NOT NULL,
    target_key TEXT,
    slot INTEGER,
    payload_json TEXT NOT NULL,
    rationale TEXT,
    status TEXT NOT NULL,               -- candidate | validated | promoted | rejected | rolled_back
    evidence_json TEXT,
    metrics_json TEXT,
    policy_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    promoted_at TEXT,
    rolled_back_at TEXT,
    rollback_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_evolution_status ON evolution_proposals(status, slot);

-- 退出反事实：卖出后 5/10 个交易日的走势，用来判断这条退出规则是否帮了忙。
CREATE TABLE IF NOT EXISTS paper_exit_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_id INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    exit_day TEXT NOT NULL,
    reason TEXT NOT NULL,
    exit_price REAL,
    fwd5_pct REAL,
    fwd10_pct REAL,
    bench_fwd5_pct REAL,
    bench_fwd10_pct REAL,
    updated_at TEXT NOT NULL,
    UNIQUE(policy_id, symbol, exit_day, reason)
);

-- 每个 Agent 的性格与约束：风格、假设、失效条件、单票上限、调仓错峰、风险预算。
-- 与 mandate 分开：mandate 是周期与总风险，profile 是“这个 Agent 怎么做”。
CREATE TABLE IF NOT EXISTS paper_profiles (
    slot INTEGER PRIMARY KEY CHECK(slot BETWEEN 1 AND 5),
    style TEXT NOT NULL,
    thesis TEXT NOT NULL,
    invalidation TEXT NOT NULL,
    evaluation_focus TEXT NOT NULL,
    risk_budget_pct REAL NOT NULL,
    max_weight_pct REAL NOT NULL,
    rebalance_offset INTEGER NOT NULL DEFAULT 0,
    top_n INTEGER NOT NULL,
    limit_pct REAL NOT NULL,
    stop_loss_pct REAL NOT NULL DEFAULT 0,
    take_profit_pct REAL NOT NULL DEFAULT 0,
    trailing_stop_pct REAL NOT NULL DEFAULT 0,
    max_holding_days INTEGER NOT NULL DEFAULT 0,
    sector_cap_pct REAL NOT NULL DEFAULT 0,
    min_amount REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- 手动账户的持仓顾问：固定三档，只允许选档；建议只读，不产生订单。
CREATE TABLE IF NOT EXISTS manual_profile (
    id INTEGER PRIMARY KEY CHECK(id = 1),
    risk_level TEXT NOT NULL DEFAULT 'balanced',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS manual_advice (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    day TEXT NOT NULL,
    as_of TEXT,
    snapshot_hash TEXT NOT NULL UNIQUE,
    profile_version TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    market_json TEXT NOT NULL,
    context_json TEXT NOT NULL,
    advice_json TEXT NOT NULL,
    model TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    degraded INTEGER NOT NULL DEFAULT 0,
    skill TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_manual_advice_day ON manual_advice(day, id DESC);

-- 只读建议的事后打分：T+1/T+5 走势与判定；不涉及成交。
CREATE TABLE IF NOT EXISTS manual_advice_outcomes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    advice_id INTEGER NOT NULL,
    symbol TEXT NOT NULL,
    action TEXT NOT NULL,
    entry_price REAL,
    d1_return REAL,
    d5_return REAL,
    bench_d1 REAL,
    bench_d5 REAL,
    verdict TEXT NOT NULL DEFAULT '待验证',
    updated_at TEXT NOT NULL,
    UNIQUE(advice_id, symbol)
);
CREATE INDEX IF NOT EXISTS idx_manual_outcomes_advice ON manual_advice_outcomes(advice_id);

CREATE TABLE IF NOT EXISTS agent_reviews (
    run_id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    name TEXT,
    action TEXT,
    position_pct REAL,
    conviction REAL,
    entry_date TEXT,
    entry_price REAL,
    d5_date TEXT,
    d5_return REAL,
    d5_excess REAL,
    d20_date TEXT,
    d20_return REAL,
    d20_excess REAL,
    outcome TEXT,
    updated_at TEXT NOT NULL
);

-- ------------------------------------------------------------------- backtest
CREATE TABLE IF NOT EXISTS backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT,
    spec_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    nav_json TEXT NOT NULL,
    periods_json TEXT NOT NULL,
    trades_json TEXT,
    warnings_json TEXT,
    source_run_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_backtest_runs_created
    ON backtest_runs(created_at DESC);

-- --------------------------------------------------------------- topic reports
CREATE TABLE IF NOT EXISTS topic_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    title TEXT,
    scope TEXT,
    verdict TEXT,
    confidence INTEGER,
    model TEXT,
    as_of TEXT,
    payload_json TEXT,
    markdown TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    source_run_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_topic_reports_created
    ON topic_reports(created_at DESC);

-- ------------------------------------------------------- topic reviews (T+5/20)
CREATE TABLE IF NOT EXISTS topic_reviews (
    report_id INTEGER PRIMARY KEY,
    entry_date TEXT NOT NULL,
    d5_date TEXT,
    d5_return REAL,
    d20_date TEXT,
    d20_return REAL,
    outcome TEXT,
    updated_at TEXT NOT NULL
);

-- ------------------------------------------------------------ overall research
CREATE TABLE IF NOT EXISTS overall_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of TEXT NOT NULL,
    model TEXT,
    regime TEXT,
    markdown TEXT,
    report_json TEXT NOT NULL,
    snapshot_json TEXT,
    snapshot_digest TEXT,
    number_audit_json TEXT,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    gate_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_overall_reports_created
    ON overall_reports(created_at DESC);

CREATE TABLE IF NOT EXISTS gate_states (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of TEXT NOT NULL,
    status TEXT NOT NULL,
    score INTEGER NOT NULL,
    allowed_json TEXT NOT NULL,
    position_cap_pct INTEGER NOT NULL,
    reasons_json TEXT NOT NULL,
    snapshot_digest TEXT,
    report_id INTEGER,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gate_states_as_of
    ON gate_states(as_of DESC, id DESC);

CREATE TABLE IF NOT EXISTS gate_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gate_id INTEGER NOT NULL,
    requested_kind TEXT NOT NULL,
    requested_key TEXT NOT NULL,
    action TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gate_checks_gate
    ON gate_checks(gate_id, id DESC);

CREATE TABLE IF NOT EXISTS gate_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    gate_id INTEGER NOT NULL,
    as_of TEXT NOT NULL,
    t5_return REAL,
    t5_drawdown REAL,
    t20_return REAL,
    false_open INTEGER,
    false_closed INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gate_reviews_gate
    ON gate_reviews(gate_id, id DESC);

-- ---------------------------------------------------------------- factor runs
CREATE TABLE IF NOT EXISTS factor_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    summary_json TEXT NOT NULL
);

-- --------------------------------------------------------------- quick mode
-- One diagnosis produces two rows (T+5 / T+20) so each horizon can be scored
-- independently.  The unique key makes re-running the same symbol on the same
-- panel date idempotent instead of piling up duplicate forecasts.
CREATE TABLE IF NOT EXISTS quick_forecasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    name TEXT,
    as_of TEXT NOT NULL,
    close REAL,
    stage TEXT,
    stage_label TEXT,
    stage_confidence INTEGER,
    horizon TEXT NOT NULL,
    prob_up INTEGER,
    prob_flat INTEGER,
    prob_down INTEGER,
    bias REAL,
    engine_version TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(symbol, as_of, horizon, engine_version)
);

CREATE INDEX IF NOT EXISTS idx_quick_forecasts_symbol
    ON quick_forecasts(symbol, as_of DESC);

CREATE TABLE IF NOT EXISTS quick_reviews (
    forecast_id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    horizon TEXT,
    as_of TEXT,
    entry_price REAL,
    eval_date TEXT,
    eval_price REAL,
    ret_pct REAL,
    outcome TEXT,
    hit INTEGER,
    brier REAL,
    updated_at TEXT NOT NULL
);
"""


def _db_path() -> Path:
    path = Path(settings.database_path)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[2] / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def connection():
    conn = sqlite3.connect(str(_db_path()), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def remove_strategy_templates(conn: sqlite3.Connection) -> int:
    """Remove legacy example rows without touching upgraded strategies or history."""
    return conn.execute("DELETE FROM strategies WHERE status = 'template'").rowcount


def init_db() -> None:
    from app.paper.reset_auto import migrate

    with connection() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        remove_strategy_templates(conn)
        conn.commit()
        migrate(conn)


def _migrate(conn) -> None:
    """Add columns that older databases predate.

    ``CREATE TABLE IF NOT EXISTS`` never alters an existing table, so every
    column introduced after a workspace was first created needs an explicit
    ``ALTER TABLE`` here. Each one is guarded by ``PRAGMA table_info`` so the
    migration is idempotent.
    """
    migrations = (
        ("backtest_runs", "source_run_id", "INTEGER"),
        ("backtest_runs", "comparisons_json", "TEXT"),
        ("topic_reports", "source_run_id", "INTEGER"),
        ("topic_reports", "snapshot_json", "TEXT"),
        ("topic_reports", "snapshot_digest", "TEXT"),
        ("topic_reports", "number_audit_json", "TEXT"),
        ("agent_runs", "skill_version", "TEXT"),
        ("agent_runs", "as_of", "TEXT"),
        ("paper_positions", "entry_adj", "REAL"),
        ("paper_trades", "post_buy_adj", "REAL"),
        ("paper_book_days", "policy_id", "INTEGER"),
        ("paper_books", "policy_id", "INTEGER"),
        ("strategies", "horizon", "TEXT DEFAULT 'long'"),
        ("strategies", "provenance_json", "TEXT"),
        ("strategies", "invalidation", "TEXT"),
        ("strategies", "watch_since", "TEXT"),
        ("strategy_scans", "fingerprint", "TEXT"),
        ("strategy_runs", "periods_json", "TEXT"),
        ("strategy_runs", "nav_json", "TEXT"),
        ("backtest_runs", "fingerprint", "TEXT"),
        ("watchlist", "added_trade_date", "TEXT"),
        ("watchlist", "added_close", "REAL"),
        ("watchlist", "added_adj", "REAL"),
        ("watchlist", "added_source", "TEXT"),
        ("pick_batches", "agent_json", "TEXT"),
        ("skill_calls", "body_sha256", "TEXT"),
        ("paper_profiles", "trailing_stop_pct", "REAL NOT NULL DEFAULT 0"),
    )
    for table, column, kind in migrations:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
    _backfill_run_as_of(conn)


def _backfill_run_as_of(conn) -> None:
    """Old runs predate ``agent_runs.as_of``; recover it from the stored context."""
    rows = conn.execute(
        "SELECT id, context_json FROM agent_runs WHERE as_of IS NULL"
    ).fetchall()
    for row in rows:
        try:
            ctx = json.loads(row["context_json"] or "{}")
        except (TypeError, ValueError):
            continue
        value = ctx.get("as_of") if isinstance(ctx, dict) else None
        if value:
            conn.execute(
                "UPDATE agent_runs SET as_of=? WHERE id=?", (str(value)[:10], row["id"])
            )


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------- watchlist
def list_watchlist() -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT symbol, name, asset_type, created_at, added_trade_date, "
            "added_close, added_adj, added_source FROM watchlist "
            "ORDER BY created_at ASC"
        ).fetchall()
        return [dict(row) for row in rows]


def add_watchlist(
    symbol: str,
    name: str,
    asset_type: str,
    added_trade_date: Optional[str] = None,
    added_close: Optional[float] = None,
    added_adj: Optional[float] = None,
    added_source: Optional[str] = None,
) -> dict[str, Any]:
    with connection() as conn:
        conn.execute(
            "INSERT INTO watchlist(symbol, name, asset_type, created_at, "
            "added_trade_date, added_close, added_adj, added_source) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, "
            "asset_type=excluded.asset_type, "
            "added_trade_date=COALESCE(added_trade_date, excluded.added_trade_date), "
            "added_close=COALESCE(added_close, excluded.added_close), "
            "added_adj=COALESCE(added_adj, excluded.added_adj), "
            "added_source=COALESCE(added_source, excluded.added_source)",
            (
                symbol,
                name,
                asset_type,
                now_iso(),
                added_trade_date,
                added_close,
                added_adj,
                added_source,
            ),
        )
    item = {
        "symbol": symbol,
        "name": name,
        "asset_type": asset_type,
        "added_trade_date": added_trade_date,
        "added_close": added_close,
        "added_adj": added_adj,
        "added_source": added_source,
    }
    return item


def set_watchlist_baseline(
    symbol: str,
    trade_date: Optional[str],
    close: Optional[float],
    adj: Optional[float],
    source: Optional[str],
) -> None:
    """回填旧自选（本功能上线前加入）的添加时基准价。"""
    with connection() as conn:
        conn.execute(
            "UPDATE watchlist SET added_trade_date=?, added_close=?, added_adj=?, "
            "added_source=? WHERE symbol=? AND added_close IS NULL",
            (trade_date, close, adj, source, symbol),
        )


def remove_watchlist(symbol: str) -> bool:
    with connection() as conn:
        cur = conn.execute("DELETE FROM watchlist WHERE symbol = ?", (symbol,))
        return cur.rowcount > 0


# -------------------------------------------------------------------- kline
def load_kline(symbol: str, period: str, ttl_seconds: int) -> Optional[list[dict[str, Any]]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT trade_date, open, high, low, close, volume, amount, source, updated_at "
            "FROM kline WHERE symbol = ? AND period = ? ORDER BY trade_date ASC",
            (symbol, period),
        ).fetchall()
    if not rows:
        return None
    updated = rows[-1]["updated_at"]
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(updated)).total_seconds()
    except (TypeError, ValueError):
        return None
    if age > ttl_seconds:
        return None
    return [
        {
            "trade_date": row["trade_date"],
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
            "volume": row["volume"],
            "amount": row["amount"],
            "source": row["source"],
        }
        for row in rows
    ]


def save_kline(symbol: str, period: str, candles: Iterable[dict[str, Any]], source: str) -> None:
    timestamp = now_iso()
    with connection() as conn:
        conn.executemany(
            "INSERT INTO kline(symbol, period, trade_date, open, high, low, close, "
            "volume, amount, source, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol, period, trade_date) DO UPDATE SET "
            "open=excluded.open, high=excluded.high, low=excluded.low, "
            "close=excluded.close, volume=excluded.volume, amount=excluded.amount, "
            "source=excluded.source, updated_at=excluded.updated_at",
            [
                (
                    symbol,
                    period,
                    item["trade_date"],
                    item.get("open"),
                    item.get("high"),
                    item.get("low"),
                    item.get("close"),
                    item.get("volume"),
                    item.get("amount"),
                    source,
                    timestamp,
                )
                for item in candles
            ],
        )


# -------------------------------------------------------------- fundamentals
def load_fundamentals(symbol: str, ttl_seconds: int) -> Optional[dict[str, Any]]:
    with connection() as conn:
        row = conn.execute(
            "SELECT * FROM fundamentals WHERE symbol = ?", (symbol,)
        ).fetchone()
    if not row:
        return None
    try:
        age = (
            datetime.now(timezone.utc)
            - datetime.fromisoformat(row["updated_at"])
        ).total_seconds()
    except (TypeError, ValueError):
        return None
    if age > ttl_seconds:
        return None
    return dict(row)


def save_fundamentals(symbol: str, data: dict[str, Any]) -> None:
    with connection() as conn:
        conn.execute(
            "INSERT INTO fundamentals(symbol, name, asset_type, report_date, revenue, "
            "net_profit, roe, gross_margin, debt_ratio, eps, bps, pe, pb, total_mv, "
            "source, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol) DO UPDATE SET name=excluded.name, "
            "asset_type=excluded.asset_type, report_date=excluded.report_date, "
            "revenue=excluded.revenue, net_profit=excluded.net_profit, roe=excluded.roe, "
            "gross_margin=excluded.gross_margin, debt_ratio=excluded.debt_ratio, "
            "eps=excluded.eps, bps=excluded.bps, pe=excluded.pe, pb=excluded.pb, "
            "total_mv=excluded.total_mv, source=excluded.source, "
            "updated_at=excluded.updated_at",
            (
                symbol,
                data.get("name"),
                data.get("asset_type"),
                data.get("report_date"),
                data.get("revenue"),
                data.get("net_profit"),
                data.get("roe"),
                data.get("gross_margin"),
                data.get("debt_ratio"),
                data.get("eps"),
                data.get("bps"),
                data.get("pe"),
                data.get("pb"),
                data.get("total_mv"),
                data.get("source"),
                now_iso(),
            ),
        )


# ------------------------------------------------------------- research notes
def save_note(symbol: str, model: str, content: str) -> dict[str, Any]:
    created = now_iso()
    with connection() as conn:
        cur = conn.execute(
            "INSERT INTO research_notes(symbol, model, content, created_at) "
            "VALUES(?, ?, ?, ?)",
            (symbol, model, content, created),
        )
        note_id = cur.lastrowid
    return {
        "id": note_id,
        "symbol": symbol,
        "model": model,
        "content": content,
        "created_at": created,
    }


def list_notes(symbol: str, limit: int = 5) -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT id, symbol, model, content, created_at FROM research_notes "
            "WHERE symbol = ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (symbol, limit),
        ).fetchall()
        return [dict(row) for row in rows]
