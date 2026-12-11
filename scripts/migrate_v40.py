#!/usr/bin/env python3
"""Migrate V4.0 trading_journal.db into V4.5 schema without data loss."""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database import DB_PATH, init_db  # noqa: E402
from risk_engine import SYMBOL_SPECS, normalize_setup, now_iso  # noqa: E402

DEFAULT_SOURCE = Path("/workspace/okx-accept/trading_journal.db")
BACKUP_DIR = ROOT / "backups"


def pct_to_fraction(value, old_is_percent: bool = True) -> float:
    """Convert V4.0 percent-style numbers into V4.5 fractions when needed."""
    if value is None:
        return None
    num = float(value)
    if not old_is_percent:
        return num
    # Values like 0.5 mean 0.5% in V4.0 config; 3.0 means 3%.
    return round(num / 100.0, 10)


def map_session(tag: str | None) -> str:
    if tag in ("EU_US", "ASIA", "LOW_LIQ", "TRANSITION"):
        return tag or "TRANSITION"
    return "TRANSITION"


def map_setup(setup: str | None) -> str:
    if not setup:
        return "NON_STANDARD"
    if setup == "OTHER":
        return "NON_STANDARD"
    return setup


def legacy_ct_val(symbol: str | None) -> float:
    spec = SYMBOL_SPECS.get(symbol or "") or SYMBOL_SPECS["BTC-USDT-SWAP"]
    return float(spec["ctVal"])


def coin_qty_to_contracts(coin_qty, ct_val: float) -> float | None:
    """旧库 qty/main_qty/runner_qty 是币数量，新库 *_contracts_sz 是张数。"""
    if coin_qty is None:
        return None
    if ct_val <= 0:
        return None
    return float(coin_qty) / float(ct_val)



def backup_source(source: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = backup_dir / f"v40_trading_journal_{stamp}.db"
    shutil.copy2(source, dest)
    # also keep a stable latest pointer
    latest = backup_dir / "v40_trading_journal_latest.db"
    shutil.copy2(source, latest)
    return dest


def open_ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def migrate(source: Path, target: Path, backup_dir: Path) -> dict:
    if not source.exists():
        raise FileNotFoundError(f"源库不存在：{source}")

    backup_path = backup_source(source, backup_dir)
    init_db(str(target))

    src = open_ro(source)
    dst = sqlite3.connect(str(target))
    dst.row_factory = sqlite3.Row
    dst.execute("PRAGMA foreign_keys = ON")
    dst.execute("PRAGMA journal_mode = WAL")

    report = {
        "source": str(source),
        "target": str(target),
        "backup": str(backup_path),
        "percent_conversion": (
            "旧库 risk_pct / daily_loss_limit_pct / fee_roundtrip_pct / default_mmr_pct / main_split_pct "
            "按百分数口径存储（例如 risk_pct=0.5 表示 0.5%）。"
            "迁移时统一除以 100 转为 V4.5 小数口径（0.005 / 0.03 / 0.001 / 0.0065 / 0.75）。"
        ),
        "before": {},
        "after": {},
        "notes": [],
    }

    # --- counts before ---
    cfg_before = src.execute("SELECT * FROM account_config WHERE id = 1").fetchone()
    checklist_before = src.execute("SELECT COUNT(*) AS c FROM daily_checklists").fetchone()["c"]
    trades_before = src.execute("SELECT COUNT(*) AS c FROM trade_ledger").fetchone()["c"]
    sum_r_before = src.execute(
        "SELECT COALESCE(SUM(actual_r), 0) AS s FROM trade_ledger WHERE status = 'CLOSED'"
    ).fetchone()["s"]
    report["before"] = {
        "account_config": 1 if cfg_before else 0,
        "daily_checklists": checklist_before,
        "trade_ledger": trades_before,
        "closed_sum_actual_r": float(sum_r_before or 0),
    }

    # --- config ---
    if cfg_before:
        is_dst = 1 if str(cfg_before["dst_mode"] or "").upper() == "SUMMER" else 0
        risk_pct = pct_to_fraction(cfg_before["risk_pct"])
        daily_limit = pct_to_fraction(cfg_before["daily_loss_limit_pct"])
        fee_rate = pct_to_fraction(cfg_before["fee_roundtrip_pct"])
        mmr = pct_to_fraction(cfg_before["default_mmr_pct"])
        main_ratio = pct_to_fraction(cfg_before["main_split_pct"])
        dst.execute("DELETE FROM account_config WHERE id = 1")
        dst.execute(
            """
            INSERT INTO account_config (
                id, equity_usdt, usd_cny_rate, risk_mode, risk_pct, risk_fixed_usdt,
                daily_loss_limit_pct, fee_rate_roundtrip, default_mmr, main_ratio,
                is_dst, block_b1_in_strong_trend, okx_mode
            ) VALUES (?, ?, ?, 'PERCENT', ?, ?, ?, ?, ?, ?, ?, 1, 'READ_ONLY')
            """,
            (
                1,
                float(cfg_before["equity_usdt"]),
                float(cfg_before["usd_cny_rate"]),
                risk_pct,
                float(cfg_before["equity_usdt"]) * risk_pct,
                daily_limit,
                fee_rate,
                mmr,
                main_ratio,
                is_dst,
            ),
        )
        report["notes"].append(
            f"配置迁移：equity={cfg_before['equity_usdt']}, risk_pct {cfg_before['risk_pct']}% -> {risk_pct}, "
            f"daily_loss_limit {cfg_before['daily_loss_limit_pct']}% -> {daily_limit}, "
            f"fee {cfg_before['fee_roundtrip_pct']}% -> {fee_rate}, "
            f"mmr {cfg_before['default_mmr_pct']}% -> {mmr}, "
            f"main_split {cfg_before['main_split_pct']}% -> {main_ratio}, "
            f"dst_mode={cfg_before['dst_mode']} -> is_dst={is_dst}"
        )

    # --- daily_checklists -> daily_watch_logs ---
    checklists = src.execute("SELECT * FROM daily_checklists ORDER BY trade_date").fetchall()
    for row in checklists:
        biases = []
        for key, label in (("btc_bias", "BTC"), ("eth_bias", "ETH"), ("sol_bias", "SOL")):
            if row[key]:
                biases.append(f"{label}:{row[key]}")
        d1_levels = "；".join(biases) if biases else None
        note_parts = []
        if row["session_note"]:
            note_parts.append(str(row["session_note"]))
        if row["funding_status"]:
            note_parts.append(f"资金费：{row['funding_status']}")
        if row["notes"]:
            note_parts.append(str(row["notes"]))
        watch_note = "；".join(note_parts) if note_parts else None
        created = row["updated_at"] or now_iso()
        dst.execute(
            """
            INSERT INTO daily_watch_logs (
                created_at, trade_date, symbol, pre_market_equity, source_type,
                macro_event_flag, macro_event_note, d1_key_levels,
                h4_cycle, h4_bias, in_watch_zone, watch_note
            ) VALUES (?, ?, NULL, ?, 'LEGACY_V40', ?, ?, ?, NULL, NULL, 0, ?)
            """,
            (
                created,
                row["trade_date"],
                row["pre_equity"],
                int(row["has_macro_event"] or 0),
                row["macro_note"],
                d1_levels,
                watch_note,
            ),
        )

    # --- trade_ledger ---
    trades = src.execute("SELECT * FROM trade_ledger ORDER BY id").fetchall()
    for row in trades:
        setup = map_setup(row["setup_type"])
        session = map_session(row["session_tag"])
        trade_date = None
        if row["created_at"]:
            trade_date = str(row["created_at"])[:10]
        ct_val = legacy_ct_val(row["symbol"])
        coin_qty = float(row["qty"]) if row["qty"] is not None else None
        contracts_sz = coin_qty_to_contracts(coin_qty, ct_val)
        main_contracts = coin_qty_to_contracts(row["main_qty"], ct_val)
        runner_contracts = coin_qty_to_contracts(row["runner_qty"], ct_val)
        # 保留旧库独有字段，避免 trade_class / checklist_score / allow_strong_trend_1r 丢失
        legacy_meta = {
            "legacy_v40": {
                "trade_class": row["trade_class"],
                "checklist_score": row["checklist_score"],
                "allow_strong_trend_1r": row["allow_strong_trend_1r"],
                "qty_coin": row["qty"],
                "main_qty_coin": row["main_qty"],
                "runner_qty_coin": row["runner_qty"],
            }
        }
        if row["checklist_json"]:
            try:
                parsed = json.loads(row["checklist_json"])
                if isinstance(parsed, dict):
                    legacy_meta["checklist"] = parsed
                else:
                    legacy_meta["checklist_raw"] = row["checklist_json"]
            except Exception:
                legacy_meta["checklist_raw"] = row["checklist_json"]
        rationale = json.dumps(legacy_meta, ensure_ascii=False)
        summary_bits = []
        if row["trade_class"]:
            summary_bits.append(f"旧分类:{row['trade_class']}")
        if row["checklist_score"] is not None:
            summary_bits.append(f"旧清单分:{row['checklist_score']}")
        if row["allow_strong_trend_1r"]:
            summary_bits.append("旧强趋势1R放宽:是")
        summary = "；".join(summary_bits) if summary_bits else None
        dst.execute(
            """
            INSERT INTO trade_ledger (
                id, created_at, closed_at, trade_date, execution_mode, status,
                symbol, direction, setup_type, session_tag,
                entry_price, initial_sl_price, current_sl_price, tp_price,
                leverage, planned_risk_usdt, actual_risk_usdt, coin_qty, contracts_sz, ct_val,
                notional_usdt, notional_cny, max_safe_leverage, net_rr, fee_to_risk_pct,
                main_contracts_sz, runner_contracts_sz, runner_breakeven_price, main_tp_done,
                entry_rationale_summary, entry_rationale_json, clx_bonus,
                compliance_status, violation_reason,
                exit_price, exit_trigger, realized_pnl_usdt, realized_net_r,
                mfe_r, mae_r, review_note
            ) VALUES (
                ?, ?, ?, ?, 'READ_ONLY', ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                NULL, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, NULL,
                ?, ?, ?, 0,
                ?, ?, 0,
                ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?
            )
            """,
            (
                row["id"],
                row["created_at"],
                row["closed_at"],
                trade_date,
                row["status"],
                row["symbol"],
                row["direction"],
                setup,
                session,
                row["entry_price"],
                row["sl_price"],
                row["sl_price"],
                row["tp_price"],
                row["risk_amount_usdt"],
                row["risk_amount_usdt"],
                coin_qty,
                contracts_sz,
                ct_val,
                row["nominal_usdt"],
                row["nominal_cny"],
                row["max_safe_leverage"],
                row["planned_rr"],
                main_contracts,
                runner_contracts,
                row["runner_be_price"],
                summary,
                rationale,
                row["compliance_status"],
                row["violation_reason"],
                row["exit_price"],
                row["exit_trigger"] or None,
                row["actual_pnl_usdt"],
                row["actual_r"],
                row["mfe_r"],
                row["mae_r"],
                row["review_notes"],
            ),
        )

    report["notes"].append(
        "交易迁移：旧 qty/main_qty/runner_qty 为币数量，已按 SYMBOL_SPECS.ctVal 换算为 contracts_sz/main_contracts_sz/runner_contracts_sz；"
        "trade_class/checklist_score/allow_strong_trend_1r 写入 entry_rationale_json.legacy_v40。"
    )

    # keep autoincrement in sync
    max_id = dst.execute("SELECT COALESCE(MAX(id), 0) AS m FROM trade_ledger").fetchone()["m"]
    if max_id:
        dst.execute("DELETE FROM sqlite_sequence WHERE name = 'trade_ledger'")
        dst.execute(
            "INSERT INTO sqlite_sequence(name, seq) VALUES ('trade_ledger', ?)",
            (max_id,),
        )

    dst.commit()

    watch_after = dst.execute("SELECT COUNT(*) AS c FROM daily_watch_logs").fetchone()["c"]
    trades_after = dst.execute("SELECT COUNT(*) AS c FROM trade_ledger").fetchone()["c"]
    sum_r_after = dst.execute(
        "SELECT COALESCE(SUM(realized_net_r), 0) AS s FROM trade_ledger WHERE status = 'CLOSED'"
    ).fetchone()["s"]
    report["after"] = {
        "account_config": dst.execute("SELECT COUNT(*) AS c FROM account_config").fetchone()["c"],
        "daily_watch_logs": watch_after,
        "trade_ledger": trades_after,
        "closed_sum_realized_net_r": float(sum_r_after or 0),
        "observation_logs": dst.execute("SELECT COUNT(*) AS c FROM observation_logs").fetchone()["c"],
        "workflow_sessions": dst.execute("SELECT COUNT(*) AS c FROM workflow_sessions").fetchone()["c"],
    }
    report["net_r_match"] = (
        abs(report["before"]["closed_sum_actual_r"] - report["after"]["closed_sum_realized_net_r"]) < 1e-9
    )
    report["row_match"] = (
        report["before"]["trade_ledger"] == report["after"]["trade_ledger"]
        and report["before"]["daily_checklists"] == report["after"]["daily_watch_logs"]
    )

    src.close()
    dst.close()
    return report


def main():
    parser = argparse.ArgumentParser(description="V4.0 -> V4.5 无损迁移")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--target", type=Path, default=Path(DB_PATH))
    parser.add_argument("--backup-dir", type=Path, default=BACKUP_DIR)
    args = parser.parse_args()
    report = migrate(args.source, args.target, args.backup_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["row_match"] or not report["net_r_match"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
