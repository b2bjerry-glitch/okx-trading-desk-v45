"""OKX V4.5 SQLite schema and connection helpers."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Optional

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = str(BASE_DIR / "trading_journal.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS account_config (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    equity_usdt REAL NOT NULL DEFAULT 10000,
    usd_cny_rate REAL NOT NULL DEFAULT 7.25,
    risk_mode TEXT NOT NULL DEFAULT 'PERCENT',
    risk_pct REAL NOT NULL DEFAULT 0.005,
    risk_fixed_usdt REAL NOT NULL DEFAULT 50,
    daily_loss_limit_pct REAL NOT NULL DEFAULT 0.03,
    fee_rate_roundtrip REAL NOT NULL DEFAULT 0.001,
    default_mmr REAL NOT NULL DEFAULT 0.005,
    main_ratio REAL NOT NULL DEFAULT 0.75,
    is_dst INTEGER NOT NULL DEFAULT 0,
    block_b1_in_strong_trend INTEGER NOT NULL DEFAULT 1,
    okx_mode TEXT NOT NULL DEFAULT 'READ_ONLY'
);

CREATE TABLE IF NOT EXISTS daily_watch_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    symbol TEXT,
    pre_market_equity REAL,
    source_type TEXT NOT NULL DEFAULT 'WORKFLOW',
    macro_event_flag INTEGER NOT NULL DEFAULT 0,
    macro_event_note TEXT,
    d1_key_levels TEXT,
    h4_cycle TEXT,
    h4_bias TEXT,
    poc_price REAL,
    hvn_levels TEXT,
    lvn_levels TEXT,
    in_watch_zone INTEGER NOT NULL DEFAULT 0,
    h1_gap_status TEXT,
    oi_trend TEXT,
    cvd_status TEXT,
    last_price REAL,
    funding_rate REAL,
    open_interest REAL,
    ct_val REAL,
    watch_note TEXT
);

CREATE TABLE IF NOT EXISTS observation_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    symbol TEXT,
    stage TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'WATCHING',
    h4_cycle TEXT,
    h4_bias TEXT,
    setup_type TEXT,
    direction TEXT,
    ref_price REAL,
    sl_price REAL,
    tp_price REAL,
    planned_rr REAL,
    unmet_reason TEXT,
    watch_trigger_note TEXT,
    review_note TEXT,
    snapshot_json TEXT,
    workflow_session_id INTEGER
);

CREATE TABLE IF NOT EXISTS workflow_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    current_step INTEGER NOT NULL DEFAULT 1,
    daily_watch_id INTEGER,
    observation_id INTEGER,
    symbol TEXT,
    setup_type TEXT,
    direction TEXT,
    strong_trend_relax_rr INTEGER NOT NULL DEFAULT 0,
    gate_checks_json TEXT,
    clx_bonus INTEGER NOT NULL DEFAULT 0,
    entry_rationale_summary TEXT,
    is_violation_override INTEGER NOT NULL DEFAULT 0,
    violation_reason TEXT,
    order_type TEXT,
    sl_anchor_type TEXT,
    entry_price REAL,
    sl_price REAL,
    tp_price REAL,
    risk_mode TEXT,
    risk_value REAL,
    calc_snapshot_json TEXT,
    trade_id INTEGER
);

CREATE TABLE IF NOT EXISTS trade_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    closed_at TEXT,
    trade_date TEXT,
    execution_mode TEXT NOT NULL DEFAULT 'READ_ONLY',
    status TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    setup_type TEXT NOT NULL,
    session_tag TEXT NOT NULL,
    entry_price REAL NOT NULL,
    initial_sl_price REAL NOT NULL,
    current_sl_price REAL NOT NULL,
    tp_price REAL NOT NULL,
    leverage REAL,
    planned_risk_usdt REAL,
    actual_risk_usdt REAL,
    coin_qty REAL,
    contracts_sz REAL,
    ct_val REAL,
    notional_usdt REAL,
    notional_cny REAL,
    max_safe_leverage REAL,
    net_rr REAL,
    fee_to_risk_pct REAL,
    main_contracts_sz REAL,
    runner_contracts_sz REAL,
    runner_breakeven_price REAL,
    main_tp_done INTEGER NOT NULL DEFAULT 0,
    entry_rationale_summary TEXT,
    entry_rationale_json TEXT,
    clx_bonus INTEGER NOT NULL DEFAULT 0,
    compliance_status TEXT NOT NULL DEFAULT 'COMPLIANT',
    violation_reason TEXT,
    okx_ord_id TEXT,
    okx_algo_id TEXT,
    okx_pos_id TEXT,
    exit_price REAL,
    exit_trigger TEXT,
    realized_pnl_usdt REAL,
    realized_net_r REAL,
    mfe_r REAL,
    mae_r REAL,
    review_note TEXT,
    daily_watch_id INTEGER,
    workflow_session_id INTEGER
);
"""


@contextmanager
def get_conn(db_path: Optional[str] = None):
    path = db_path or DB_PATH
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_to_dicts(rows: Iterable[sqlite3.Row]) -> list:
    return [row_to_dict(row) for row in rows]


def column_names(conn: sqlite3.Connection, table: str) -> list:
    return [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]


def ensure_column(conn: sqlite3.Connection, table: str, name: str, ddl: str) -> None:
    if name not in set(column_names(conn, table)):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def init_db(db_path: Optional[str] = None) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA)
        existing = conn.execute(
            "SELECT id FROM account_config WHERE id = 1"
        ).fetchone()
        if existing is None:
            conn.execute(
                """
                INSERT INTO account_config (
                    id, equity_usdt, usd_cny_rate, risk_mode, risk_pct,
                    risk_fixed_usdt, daily_loss_limit_pct, fee_rate_roundtrip,
                    default_mmr, main_ratio, is_dst, block_b1_in_strong_trend, okx_mode
                ) VALUES (1, 10000, 7.25, 'PERCENT', 0.005, 50, 0.03, 0.001, 0.005, 0.75, 0, 1, 'READ_ONLY')
                """
            )
