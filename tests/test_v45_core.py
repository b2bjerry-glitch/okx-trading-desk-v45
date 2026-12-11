"""OKX V4.5 phase-1 core tests."""

from __future__ import annotations

import csv
import io
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database import get_conn, init_db  # noqa: E402
from risk_engine import (  # noqa: E402
    compute_position_size,
    session_state,
    validate_move_sl,
    violation_lockout_state,
)
from scripts.migrate_v40 import migrate  # noqa: E402
import main as app_main  # noqa: E402

SOURCE_DB = Path("/workspace/okx-accept/trading_journal.db")


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setattr(app_main, "get_conn", lambda: get_conn(str(db_path)))
    # also patch database.DB usage inside get_conn default - we pass path
    import database as dbmod

    monkeypatch.setattr(dbmod, "DB_PATH", str(db_path))
    monkeypatch.setattr(app_main, "get_conn", lambda db_path=None: get_conn(str(db_path or dbmod.DB_PATH)))
    init_db(str(db_path))

    async def fake_market(self, symbol):
        specs = {
            "BTC-USDT-SWAP": {"ctVal": 0.01, "lotSz": 1, "minSz": 1, "tickSz": 0.1, "last_price": 100000},
            "ETH-USDT-SWAP": {"ctVal": 0.1, "lotSz": 1, "minSz": 1, "tickSz": 0.01, "last_price": 3500},
            "SOL-USDT-SWAP": {"ctVal": 1, "lotSz": 1, "minSz": 1, "tickSz": 0.01, "last_price": 150},
        }
        spec = specs[symbol]
        return {
            "symbol": symbol,
            "last_price": spec["last_price"],
            "funding_rate": 0.0001,
            "open_interest": 12345,
            "ctVal": spec["ctVal"],
            "lotSz": spec["lotSz"],
            "minSz": spec["minSz"],
            "tickSz": spec["tickSz"],
            "degraded": False,
            "message": "",
        }

    monkeypatch.setattr(app_main.OkxClient, "get_market_bundle", fake_market)
    with TestClient(app_main.app) as c:
        yield c, str(db_path)


def _gate_all_true():
    from risk_engine import REQUIRED_GATE_IDS

    return {gid: True for gid in REQUIRED_GATE_IDS}


def test_session_winter_summer_and_transition():
    # Friday EU
    dt = datetime(2026, 12, 11, 16, 0, tzinfo=__import__("risk_engine").SHANGHAI)
    assert session_state(dt, is_dst=0)["session_tag"] == "EU_US"
    # Friday Asia
    dt = datetime(2026, 12, 11, 9, 0, tzinfo=__import__("risk_engine").SHANGHAI)
    assert session_state(dt, is_dst=0)["session_tag"] == "ASIA"
    # Winter US
    dt = datetime(2026, 12, 11, 22, 0, tzinfo=__import__("risk_engine").SHANGHAI)
    assert session_state(dt, is_dst=0)["session_tag"] == "EU_US"
    # Summer US starts earlier
    dt = datetime(2026, 7, 10, 20, 45, tzinfo=__import__("risk_engine").SHANGHAI)
    assert session_state(dt, is_dst=1)["session_tag"] == "EU_US"
    # Winter 20:45 is transition (before 21:30)
    dt = datetime(2026, 12, 11, 20, 45, tzinfo=__import__("risk_engine").SHANGHAI)
    assert session_state(dt, is_dst=0)["session_tag"] == "TRANSITION"
    # Overnight low liq winter
    dt = datetime(2026, 12, 11, 3, 0, tzinfo=__import__("risk_engine").SHANGHAI)
    assert session_state(dt, is_dst=0)["session_tag"] == "LOW_LIQ"
    # Weekend
    dt = datetime(2026, 12, 12, 12, 0, tzinfo=__import__("risk_engine").SHANGHAI)  # Saturday
    assert session_state(dt, is_dst=0)["session_tag"] == "LOW_LIQ"


def test_sizing_floor_never_over_budget_and_b2_split():
    result = compute_position_size(
        symbol="BTC-USDT-SWAP",
        direction="LONG",
        setup_type="SETUP_A_PULLBACK",
        entry_price=100000,
        sl_price=99000,
        tp_price=103000,
        equity_usdt=10000,
        usd_cny_rate=7.25,
        risk_mode="PERCENT",
        risk_pct=0.005,
        fee_rate_roundtrip=0.001,
        default_mmr=0.005,
        main_ratio=0.75,
        live_spec={"ctVal": 0.01, "lotSz": 1, "minSz": 1, "tickSz": 0.1},
    )
    assert result.actual_risk_usdt <= result.planned_risk_usdt + 1e-9
    assert result.contracts_sz == int(result.contracts_sz)

    b2 = compute_position_size(
        symbol="BTC-USDT-SWAP",
        direction="SHORT",
        setup_type="SETUP_B2_COUNTER_BIAS",
        entry_price=100000,
        sl_price=101000,
        tp_price=97000,
        equity_usdt=10000,
        usd_cny_rate=7.25,
        risk_mode="FIXED_USDT",
        risk_fixed_usdt=100,
        risk_value=100,
        fee_rate_roundtrip=0.001,
        default_mmr=0.005,
        main_ratio=0.75,
        live_spec={"ctVal": 0.01, "lotSz": 1, "minSz": 1, "tickSz": 0.1},
    )
    assert b2.main_contracts_sz == b2.contracts_sz
    assert b2.runner_contracts_sz == 0
    assert b2.runner_breakeven_price == 0


def test_move_sl_rejects_expansion():
    validate_move_sl("LONG", 100, 101)
    with pytest.raises(ValueError):
        validate_move_sl("LONG", 100, 99)
    validate_move_sl("SHORT", 100, 99)
    with pytest.raises(ValueError):
        validate_move_sl("SHORT", 100, 101)


def test_workflow_gates_and_lockout(client):
    c, db_path = client

    # illegal step2 without step1
    r = c.post(
        "/api/workflow/step2",
        json={
            "setup_type": "SETUP_A_PULLBACK",
            "direction": "LONG",
            "gate_checks": _gate_all_true(),
        },
    )
    assert r.status_code == 400

    # step1 blocked by macro
    r = c.post(
        "/api/workflow/step1",
        json={
            "symbol": "BTC-USDT-SWAP",
            "h4_cycle": "WIDE_CHANNEL",
            "h4_bias": "BULL",
            "in_watch_zone": 1,
            "macro_event_flag": 1,
            "macro_event_note": "非农",
        },
    )
    assert r.status_code == 200
    assert r.json()["ok"] is False
    assert "宏观" in r.json()["message"]

    # step1 blocked by not in watch zone
    r = c.post(
        "/api/workflow/step1",
        json={
            "symbol": "BTC-USDT-SWAP",
            "h4_cycle": "WIDE_CHANNEL",
            "h4_bias": "BULL",
            "in_watch_zone": 0,
            "macro_event_flag": 0,
        },
    )
    assert r.json()["ok"] is False

    # happy step1
    r = c.post(
        "/api/workflow/step1",
        json={
            "symbol": "BTC-USDT-SWAP",
            "h4_cycle": "STRONG_TREND",
            "h4_bias": "BULL",
            "in_watch_zone": 1,
            "macro_event_flag": 0,
        },
    )
    assert r.json()["ok"] is True
    assert r.json()["workflow"]["current_step"] == 2

    # B2 blocked in strong trend
    r = c.post(
        "/api/workflow/step2",
        json={
            "setup_type": "SETUP_B2_COUNTER_BIAS",
            "direction": "SHORT",
            "gate_checks": _gate_all_true(),
        },
    )
    assert r.status_code == 400
    assert "B2" in r.json()["detail"]

    # B1 blocked in strong trend by config
    r = c.post(
        "/api/workflow/step2",
        json={
            "setup_type": "SETUP_B1_WITH_BIAS",
            "direction": "LONG",
            "gate_checks": _gate_all_true(),
        },
    )
    assert r.status_code == 400

    # violation override path
    r = c.post(
        "/api/workflow/step2",
        json={
            "setup_type": "SETUP_B1_WITH_BIAS",
            "direction": "LONG",
            "gate_checks": {},
            "violation_override": True,
            "violation_reason": "测试违规报备",
        },
    )
    assert r.status_code == 200
    assert r.json()["compliance_status"] == "VIOLATION"

    # step3 confirm
    r = c.post(
        "/api/workflow/step3/confirm",
        json={
            "entry_price": 100000,
            "sl_price": 99000,
            "tp_price": 104000,
            "risk_mode": "FIXED_USDT",
            "risk_value": 80,
            "use_live_spec": True,
        },
    )
    assert r.status_code == 200
    assert r.json()["workflow"]["current_step"] == 4

    # execute readonly
    r = c.post("/api/workflow/step4/execute", json={})
    assert r.status_code == 200
    trade = r.json()["trade"]
    assert trade["compliance_status"] == "VIOLATION"
    trade_id = trade["id"]

    # forbid wash
    r = c.put(f"/api/trades/{trade_id}", json={"compliance_status": "COMPLIANT"})
    assert r.status_code == 400
    assert "洗白" in r.json()["detail"]

    # insert second violation to trigger lockout
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO trade_ledger (
                created_at, trade_date, execution_mode, status, symbol, direction,
                setup_type, session_tag, entry_price, initial_sl_price, current_sl_price,
                tp_price, compliance_status, violation_reason, planned_risk_usdt, actual_risk_usdt
            ) VALUES (?, ?, 'READ_ONLY', 'CLOSED', 'BTC-USDT-SWAP', 'LONG',
                'SETUP_A_PULLBACK', 'EU_US', 1, 0.9, 0.9, 1.2, 'VIOLATION', '第二笔', 10, 10)
            """,
            (app_main.now_iso(), app_main.today_shanghai()),
        )
        # mark first open trade also countable; lockout uses latest 2 rows by created_at
        conn.execute(
            "UPDATE trade_ledger SET status='CLOSED', closed_at=?, compliance_status='VIOLATION' WHERE id=?",
            (app_main.now_iso(), trade_id),
        )

    status = c.get("/api/status").json()
    assert status["violation_lockout"] is True

    # step1 blocked by lockout
    r = c.post(
        "/api/workflow/step1",
        json={
            "symbol": "ETH-USDT-SWAP",
            "h4_cycle": "WIDE_CHANNEL",
            "h4_bias": "NEUTRAL",
            "in_watch_zone": 1,
            "macro_event_flag": 0,
        },
    )
    assert r.json()["ok"] is False
    assert "违规" in r.json()["message"] or "停盘" in r.json()["message"]


def test_daily_breaker_blocks_step1(client):
    c, db_path = client
    with get_conn(db_path) as conn:
        cfg = conn.execute("SELECT * FROM account_config WHERE id=1").fetchone()
        # 3% of 10000 = 300
        conn.execute(
            """
            INSERT INTO trade_ledger (
                created_at, closed_at, trade_date, execution_mode, status, symbol, direction,
                setup_type, session_tag, entry_price, initial_sl_price, current_sl_price,
                tp_price, compliance_status, realized_pnl_usdt, realized_net_r,
                planned_risk_usdt, actual_risk_usdt
            ) VALUES (?, ?, ?, 'READ_ONLY', 'CLOSED', 'BTC-USDT-SWAP', 'LONG',
                'SETUP_A_PULLBACK', 'EU_US', 1, 0.9, 0.9, 1.2, 'COMPLIANT', -300, -3, 50, 50)
            """,
            (app_main.now_iso(), app_main.now_iso(), app_main.today_shanghai()),
        )
    r = c.post(
        "/api/workflow/step1",
        json={
            "symbol": "BTC-USDT-SWAP",
            "h4_cycle": "TRADING_RANGE",
            "h4_bias": "NEUTRAL",
            "in_watch_zone": 1,
            "macro_event_flag": 0,
        },
    )
    assert r.json()["ok"] is False
    assert "熔断" in r.json()["message"]


def test_observation_loop(client):
    c, db_path = client

    # archive step1
    r = c.post(
        "/api/observations",
        json={
            "stage": "STEP1_WATCH",
            "unmet_reason": "未进入观察区",
            "watch_trigger_note": "回到 HVN 再看",
            "step1": {
                "symbol": "ETH-USDT-SWAP",
                "h4_cycle": "WIDE_CHANNEL",
                "h4_bias": "BEAR",
                "in_watch_zone": 0,
                "macro_event_flag": 0,
            },
        },
    )
    assert r.status_code == 200
    obs1 = r.json()["observation"]
    assert obs1["status"] == "WATCHING"
    assert obs1["stage"] == "STEP1_WATCH"

    # create workflow then archive step2
    r = c.post(
        "/api/workflow/step1",
        json={
            "symbol": "SOL-USDT-SWAP",
            "h4_cycle": "TRADING_RANGE",
            "h4_bias": "BULL",
            "in_watch_zone": 1,
            "macro_event_flag": 0,
        },
    )
    assert r.json()["ok"] is True
    r = c.post(
        "/api/workflow/step2",
        json={
            "setup_type": "SETUP_A_PULLBACK",
            "direction": "LONG",
            "gate_checks": _gate_all_true(),
            "clx_bonus": 1,
        },
    )
    assert r.status_code == 200
    r = c.post(
        "/api/observations",
        json={
            "stage": "STEP2_GATE",
            "unmet_reason": "触发未到",
            "reset_workflow": True,
        },
    )
    obs2 = r.json()["observation"]
    assert obs2["stage"] == "STEP2_GATE"
    assert c.get("/api/workflow/active").json()["active"] is False

    # rebuild to step3 then archive
    r = c.post(
        "/api/workflow/step1",
        json={
            "symbol": "BTC-USDT-SWAP",
            "h4_cycle": "WIDE_CHANNEL",
            "h4_bias": "BULL",
            "in_watch_zone": 1,
            "macro_event_flag": 0,
        },
    )
    c.post(
        "/api/workflow/step2",
        json={
            "setup_type": "SETUP_A_PULLBACK",
            "direction": "LONG",
            "gate_checks": _gate_all_true(),
        },
    )
    c.post(
        "/api/workflow/step3/confirm",
        json={
            "entry_price": 100000,
            "sl_price": 99500,
            "tp_price": 102000,
            "risk_mode": "FIXED_USDT",
            "risk_value": 50,
        },
    )
    # currently step4 after confirm; still allow archive as STEP3_CALC from snapshot
    # reset manually to keep stage meaning: archive before execute
    r = c.post(
        "/api/observations",
        json={
            "stage": "STEP3_CALC",
            "unmet_reason": "等待更好盈亏比",
            "reset_workflow": True,
        },
    )
    obs3 = r.json()["observation"]
    assert obs3["stage"] == "STEP3_CALC"

    # activate obs2
    r = c.post(f"/api/observations/{obs2['id']}/activate")
    assert r.status_code == 200
    assert r.json()["observation"]["status"] == "PROMOTED"
    assert r.json()["workflow"]["current_step"] == 2
    assert r.json()["workflow"]["symbol"] == "SOL-USDT-SWAP"


def test_migrate_v40_empty_source(tmp_path):
    target = tmp_path / "v45.db"
    backup_dir = tmp_path / "backups"
    report = migrate(SOURCE_DB, target, backup_dir)
    assert report["before"]["trade_ledger"] == 0
    assert report["before"]["daily_checklists"] == 0
    assert report["after"]["trade_ledger"] == 0
    assert report["after"]["daily_watch_logs"] == 0
    assert report["net_r_match"] is True
    assert report["row_match"] is True
    assert Path(report["backup"]).exists()
    # config conversion sanity
    with get_conn(str(target)) as conn:
        cfg = dict(conn.execute("SELECT * FROM account_config WHERE id=1").fetchone())
    assert abs(cfg["risk_pct"] - 0.005) < 1e-12
    assert abs(cfg["daily_loss_limit_pct"] - 0.03) < 1e-12
    assert abs(cfg["fee_rate_roundtrip"] - 0.001) < 1e-12
    assert abs(cfg["main_ratio"] - 0.75) < 1e-12
    assert cfg["okx_mode"] == "READ_ONLY"


def test_migrate_with_sample_rows(tmp_path):
    src = tmp_path / "old.db"
    shutil.copy2(SOURCE_DB, src)
    import sqlite3

    conn = sqlite3.connect(src)
    conn.execute(
        """
        INSERT INTO daily_checklists (
            trade_date, pre_equity, has_macro_event, macro_note, session_note,
            btc_bias, eth_bias, sol_bias, funding_status, notes, updated_at
        ) VALUES ('2026-12-04', 10000, 0, '', '亚盘', '偏多', '中性', '偏空', '中性正常', '备注', '2026-12-04T09:00:00+08:00')
        """
    )
    conn.execute(
        """
        INSERT INTO trade_ledger (
            created_at, closed_at, status, symbol, direction, setup_type, trade_class,
            session_tag, entry_price, sl_price, tp_price, risk_amount_usdt, qty,
            nominal_usdt, nominal_cny, max_safe_leverage, planned_rr, main_qty, runner_qty,
            runner_be_price, checklist_score, checklist_json, compliance_status,
            violation_reason, exit_price, actual_pnl_usdt, actual_r, mfe_r, mae_r,
            review_notes, exit_trigger, allow_strong_trend_1r
        ) VALUES (
            '2026-12-04T21:40:00+08:00', '2026-12-04T22:10:00+08:00', 'CLOSED',
            'BTC-USDT-SWAP', 'LONG', 'SETUP_B_FAKEOUT', 'REVERSAL', 'EU_US',
            100000, 99000, 103000, 50, 0.05, 5000, 36250, 8, 1.8, 0.05, 0,
            0, 8, '{}', 'COMPLIANT', '', 102000, 90, 1.8, 2.0, 0.3,
            '旧单', 'TP_FRONT_RUN', 0
        )
        """
    )
    conn.commit()
    conn.close()

    target = tmp_path / "v45.db"
    report = migrate(src, target, tmp_path / "backups")
    assert report["before"]["trade_ledger"] == 1
    assert report["after"]["trade_ledger"] == 1
    assert report["before"]["daily_checklists"] == 1
    assert report["after"]["daily_watch_logs"] == 1
    assert abs(report["after"]["closed_sum_realized_net_r"] - 1.8) < 1e-9
    with get_conn(str(target)) as conn:
        trade = dict(conn.execute("SELECT * FROM trade_ledger").fetchone())
        watch = dict(conn.execute("SELECT * FROM daily_watch_logs").fetchone())
    assert trade["setup_type"] == "SETUP_B_FAKEOUT"
    assert trade["realized_net_r"] == 1.8
    assert trade["review_note"] == "旧单"
    assert watch["source_type"] == "LEGACY_V40"
    # 币数量 0.05 BTC / ctVal 0.01 = 5 张；不可把币数量直接写入 *_contracts_sz
    assert abs(float(trade["coin_qty"]) - 0.05) < 1e-12
    assert abs(float(trade["ct_val"]) - 0.01) < 1e-12
    assert abs(float(trade["contracts_sz"]) - 5.0) < 1e-12
    assert abs(float(trade["main_contracts_sz"]) - 5.0) < 1e-12
    assert abs(float(trade["runner_contracts_sz"]) - 0.0) < 1e-12
    meta = json.loads(trade["entry_rationale_json"])
    assert meta["legacy_v40"]["trade_class"] == "REVERSAL"
    assert meta["legacy_v40"]["checklist_score"] == 8
    assert meta["legacy_v40"]["allow_strong_trend_1r"] == 0


def test_chinese_export(client):
    c, db_path = client
    # create one closed trade via SQL for export
    with get_conn(db_path) as conn:
        conn.execute(
            """
            INSERT INTO trade_ledger (
                created_at, closed_at, trade_date, execution_mode, status, symbol, direction,
                setup_type, session_tag, entry_price, initial_sl_price, current_sl_price,
                tp_price, compliance_status, exit_trigger, realized_pnl_usdt, realized_net_r,
                planned_risk_usdt, actual_risk_usdt, clx_bonus
            ) VALUES (?, ?, ?, 'READ_ONLY', 'CLOSED', 'BTC-USDT-SWAP', 'LONG',
                'SETUP_A_PULLBACK', 'EU_US', 100, 99, 99, 105, 'COMPLIANT',
                'HARD_STOP_LOSS', -10, -1, 10, 10, 1)
            """,
            (app_main.now_iso(), app_main.now_iso(), app_main.today_shanghai()),
        )

    csv_resp = c.get("/api/export/csv")
    assert csv_resp.status_code == 200
    text = csv_resp.content.decode("utf-8-sig")
    reader = csv.reader(io.StringIO(text))
    headers = next(reader)
    row = next(reader)
    assert "编号" in headers
    assert "标的" in headers
    assert "离场触发" in headers
    # no raw english enum cells for mapped fields
    assert "COMPLIANT" not in row
    assert "HARD_STOP_LOSS" not in row
    assert "合规" in row
    assert "硬止损触发" in row

    xlsx_resp = c.get("/api/export/xlsx")
    assert xlsx_resp.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_resp.content))
    ws = wb.active
    headers = [cell.value for cell in ws[1]]
    assert "复盘备注" in headers
    values = [cell.value for cell in ws[2]]
    assert "COMPLIANT" not in values
    assert "合规" in values

    analytics = c.get("/api/analytics").json()
    assert "equity_curve" in analytics
    assert "b1_vs_b2" in analytics
    assert "clx_compare" in analytics


def test_status_and_config(client):
    c, _ = client
    st = c.get("/api/status").json()
    assert st["okx_mode"] == "READ_ONLY"
    assert "session_tag" in st
    cfg = c.get("/api/config").json()
    assert abs(cfg["risk_pct"] - 0.005) < 1e-12
    updated = c.put("/api/config", json={"is_dst": 1, "risk_fixed_usdt": 66}).json()
    assert updated["is_dst"] == 1
    assert updated["risk_fixed_usdt"] == 66


def _insert_open_trade(db_path, **overrides):
    base = {
        "created_at": app_main.now_iso(),
        "trade_date": app_main.today_shanghai(),
        "execution_mode": "READ_ONLY",
        "status": "OPEN",
        "symbol": "BTC-USDT-SWAP",
        "direction": "LONG",
        "setup_type": "SETUP_A_PULLBACK",
        "session_tag": "EU_US",
        "entry_price": 100000,
        "initial_sl_price": 99000,
        "current_sl_price": 99000,
        "tp_price": 103000,
        "leverage": 5,
        "planned_risk_usdt": 100,
        "actual_risk_usdt": 100,
        "coin_qty": 0.1,
        "contracts_sz": 10,
        "ct_val": 0.01,
        "notional_usdt": 10000,
        "notional_cny": 72000,
        "max_safe_leverage": 8,
        "net_rr": 2.0,
        "fee_to_risk_pct": 10,
        "main_contracts_sz": 8,
        "runner_contracts_sz": 2,
        "runner_breakeven_price": 100100,
        "main_tp_done": 0,
        "compliance_status": "COMPLIANT",
        "clx_bonus": 0,
    }
    base.update(overrides)
    cols = ", ".join(base.keys())
    qs = ", ".join(["?"] * len(base))
    with get_conn(db_path) as conn:
        cur = conn.execute(
            f"INSERT INTO trade_ledger ({cols}) VALUES ({qs})",
            list(base.values()),
        )
        return cur.lastrowid


def test_rule_lights_time_1r_and_main_tp(client, monkeypatch):
    from datetime import timedelta
    from risk_engine import bars_since, rule_lights, now_shanghai

    c, db_path = client
    # stale open > 90 minutes
    old = (now_shanghai() - timedelta(minutes=100)).isoformat(timespec="seconds")
    tid = _insert_open_trade(db_path, created_at=old, current_sl_price=99000, runner_breakeven_price=100100)

    # force mark near entry => net R ~ 0 after fees -> time stop active
    async def fake_market_flat(self, symbol):
        return {
            "symbol": symbol,
            "last_price": 100050,
            "funding_rate": 0.0001,
            "open_interest": 1,
            "ctVal": 0.01,
            "lotSz": 1,
            "minSz": 1,
            "tickSz": 0.1,
            "degraded": False,
            "message": "",
        }

    monkeypatch.setattr(app_main.OkxClient, "get_market_bundle", fake_market_flat)
    live = c.get("/api/positions/live").json()["items"][0]
    assert live["bars_15m"] >= 6
    lights = {x["id"]: x for x in live["rule_lights"]}
    assert lights["TIME_STOP"]["active"] is True
    assert lights["MICRO_FALSIFY"]["active"] is True
    assert "走势停滞超时" in lights["TIME_STOP"]["detail"]

    # 1R push: mark high enough and SL still below BE
    async def fake_market_1r(self, symbol):
        return {
            "symbol": symbol,
            "last_price": 102000,
            "funding_rate": 0.0001,
            "open_interest": 1,
            "ctVal": 0.01,
            "lotSz": 1,
            "minSz": 1,
            "tickSz": 0.1,
            "degraded": False,
            "message": "",
        }

    monkeypatch.setattr(app_main.OkxClient, "get_market_bundle", fake_market_1r)
    live = c.get("/api/positions/live").json()["items"][0]
    lights = {x["id"]: x for x in live["rule_lights"]}
    assert live["unrealized_net_r"] >= 1.0
    assert lights["PROTECT_1R"]["active"] is True
    assert "已达 1R" in lights["PROTECT_1R"]["detail"]
    # main tp also likely active at >=1.5R or tp hit
    assert lights["MAIN_TP_BE"]["active"] is True

    # unit: B2 message
    pos = {
        "direction": "LONG",
        "setup_type": "SETUP_B2_COUNTER_BIAS",
        "entry_price": 100,
        "current_sl_price": 99,
        "initial_sl_price": 99,
        "runner_breakeven_price": 100.1,
        "tp_price": 101,
        "main_tp_done": 0,
        "runner_contracts_sz": 0,
    }
    b2_lights = {x["id"]: x for x in rule_lights(pos, 102, 2, unrealized_net_r=2.0)}
    assert "剧本 B2 中轨全平" in b2_lights["MAIN_TP_BE"]["detail"]


def test_audit_engine_mock_rogue_cross_liq_and_dedupe(client, monkeypatch):
    from audit_engine import (
        audit_exchange_positions,
        dedupe_history_by_pos_id,
        import_rogue_trade,
        ROGUE_VIOLATION_REASON,
    )

    c, db_path = client
    local_id = _insert_open_trade(
        db_path,
        symbol="BTC-USDT-SWAP",
        direction="LONG",
        current_sl_price=99000,
        okx_pos_id="LOCAL1",
    )

    async def fake_positions(self):
        return [
            {
                "instId": "BTC-USDT-SWAP",
                "pos": "10",
                "posSide": "long",
                "mgnMode": "isolated",
                "avgPx": "100000",
                "liqPx": "99500",  # above SL 99000 => breach for LONG
                "markPx": "100100",
                "posId": "LOCAL1",
                "lever": "5",
            },
            {
                "instId": "ETH-USDT-SWAP",
                "pos": "3",
                "posSide": "short",
                "mgnMode": "cross",
                "avgPx": "3500",
                "liqPx": "3600",
                "markPx": "3490",
                "posId": "ROGUE1",
                "lever": "8",
            },
        ]

    monkeypatch.setattr(app_main.OkxClient, "get_swap_positions", fake_positions)
    # credentials gate: patch credentials_ready True without real keys
    monkeypatch.setattr(app_main.OkxClient, "credentials_ready", lambda self: True)

    res = c.get("/api/audit/positions").json()
    assert res["ok"] is True
    assert len(res["rogues"]) == 1
    assert res["rogues"][0]["symbol"] == "ETH-USDT-SWAP"
    assert res["rogues"][0]["is_cross_margin"] is True
    assert any(a["code"] == "CROSS_MARGIN" for a in res["alerts"])
    assert any(a["code"] == "LIQ_BEFORE_SL" for a in res["alerts"])
    assert any(a["code"] == "ROGUE" for a in res["alerts"])

    imp = c.post(
        "/api/audit/import-rogue",
        json={
            "symbol": "ETH-USDT-SWAP",
            "direction": "SHORT",
            "contracts_sz": 3,
            "avg_px": 3500,
            "okx_pos_id": "ROGUE1",
            "mgn_mode": "cross",
            "lever": 8,
            "ct_val": 0.1,
        },
    )
    assert imp.status_code == 200
    trade = imp.json()["trade"]
    assert trade["setup_type"] == "NON_STANDARD"
    assert trade["compliance_status"] == "VIOLATION"
    assert trade["violation_reason"] == ROGUE_VIOLATION_REASON

    # wash blocked
    bad = c.put(f"/api/trades/{trade['id']}", json={"compliance_status": "COMPLIANT"})
    assert bad.status_code == 400

    # dedupe history by pos_id
    rows = [
        {"posId": "A", "uTime": "1", "closeAvgPx": "1"},
        {"posId": "A", "uTime": "9", "closeAvgPx": "2"},
        {"posId": "B", "uTime": "3", "closeAvgPx": "3"},
        {"posId": "", "uTime": "4", "closeAvgPx": "4"},
    ]
    deduped = dedupe_history_by_pos_id(rows)
    a_rows = [r for r in deduped if r.get("posId") == "A"]
    assert len(a_rows) == 1
    assert a_rows[0]["closeAvgPx"] == "2"

    # sync-equity without credentials should Chinese-fail and not change equity
    monkeypatch.setattr(app_main.OkxClient, "credentials_ready", lambda self: False)
    before = c.get("/api/config").json()["equity_usdt"]
    se = c.get("/api/audit/sync-equity")
    assert se.status_code == 400
    assert "未配置" in se.json()["detail"]
    after = c.get("/api/config").json()["equity_usdt"]
    assert after == before


def test_main_tp_moves_to_breakeven_and_live_confirm_403(client):
    c, db_path = client
    tid = _insert_open_trade(
        db_path,
        main_contracts_sz=8,
        runner_contracts_sz=2,
        contracts_sz=10,
        current_sl_price=99000,
        runner_breakeven_price=100100,
        entry_price=100000,
    )
    resp = c.post(f"/api/trades/{tid}/partial-close", json={"mode": "MAIN_TP"})
    assert resp.status_code == 200
    trade = resp.json()
    assert trade["main_tp_done"] == 1
    assert abs(float(trade["current_sl_price"]) - 100100) < 1e-9
    assert float(trade["contracts_sz"]) == 2

    # LIVE mode without hand-typed symbol confirm -> 403
    with get_conn(db_path) as conn:
        conn.execute("UPDATE account_config SET okx_mode='LIVE' WHERE id=1")
        conn.execute(
            "UPDATE trade_ledger SET okx_algo_id='algo1', status='OPEN', contracts_sz=2, main_tp_done=1 WHERE id=?",
            (tid,),
        )
    import os
    os.environ["OKX_ALLOW_LIVE"] = "true"
    # Reload allow flag via new client instances (OkxClient reads env in __init__)
    move = c.post(
        f"/api/trades/{tid}/move-sl",
        json={"new_sl_price": 100200},  # missing live_confirm_symbol
    )
    assert move.status_code == 403
    detail = move.json()["detail"]
    assert ("live_confirm_symbol" in detail) or ("实盘" in detail)


def test_okx_pos_side_modes(monkeypatch):
    """下单/平仓必须按账户持仓模式自动填充 posSide，避免 51000。"""
    import asyncio
    from okx_client import OkxClient

    client = OkxClient(mode="DEMO", api_key="k", secret_key="s", passphrase="p")
    captured = {}

    async def fake_mode(self):
        return captured["mode"]

    async def fake_private_request(self, method, path, body=None, *, symbol, live_confirm_symbol=None):
        captured.setdefault("calls", []).append({"path": path, "body": dict(body or {})})
        return {"code": "0", "data": [{"ordId": "1"}]}

    monkeypatch.setattr(OkxClient, "get_position_mode", fake_mode)
    monkeypatch.setattr(OkxClient, "_private_request", fake_private_request)

    async def run_case(mode, expect_side):
        captured.clear()
        captured["mode"] = mode
        captured["calls"] = []
        await client.place_order_with_sl(
            symbol="BTC-USDT-SWAP",
            direction="LONG",
            contracts_sz=4,
            entry_price=None,
            sl_price=99000,
            leverage=5,
        )
        order = [c for c in captured["calls"] if c["path"] == "/api/v5/trade/order"][0]
        if expect_side == "net":
            assert "posSide" not in order["body"]
        else:
            assert order["body"]["posSide"] == expect_side
        lev = [c for c in captured["calls"] if c["path"] == "/api/v5/account/set-leverage"][0]
        if expect_side == "net":
            assert "posSide" not in lev["body"]
        else:
            assert lev["body"]["posSide"] == expect_side
        captured["calls"] = []
        await client.close_position(
            symbol="BTC-USDT-SWAP",
            direction="LONG",
            contracts_sz=4,
        )
        close = captured["calls"][0]
        if expect_side == "net":
            assert "posSide" not in close["body"]
        else:
            assert close["body"]["posSide"] == expect_side

    asyncio.run(run_case("net_mode", "net"))
    asyncio.run(run_case("long_short_mode", "long"))
    assert OkxClient.resolve_pos_side("SHORT", "long_short_mode") == "short"
    assert OkxClient.resolve_pos_side("SHORT", "net_mode") == "net"


def test_standard_sizing_case_b1_b2():
    live = {"ctVal": 0.01, "lotSz": 1, "minSz": 1, "tickSz": 0.1}
    common = dict(
        symbol="BTC-USDT-SWAP",
        direction="LONG",
        entry_price=100000,
        sl_price=99000,
        tp_price=101800,
        equity_usdt=10000,
        usd_cny_rate=7.25,
        risk_mode="PERCENT",
        risk_pct=0.005,
        fee_rate_roundtrip=0.001,
        live_spec=live,
    )
    b1 = compute_position_size(setup_type="SETUP_B1_WITH_BIAS", **common)
    assert b1.contracts_sz == 4
    assert abs(b1.coin_qty - 0.04) < 1e-12
    assert abs(b1.notional_usdt - 4000) < 1e-9
    assert b1.actual_risk_usdt <= 50
    assert abs(b1.net_rr - 1.5454545454545454) < 1e-9
    assert b1.rr_ok is False
    assert b1.main_contracts_sz == 3
    assert b1.runner_contracts_sz == 1
    b2 = compute_position_size(setup_type="SETUP_B2_COUNTER_BIAS", **common)
    assert b2.rr_ok is True
    assert b2.main_contracts_sz == 4
    assert b2.runner_contracts_sz == 0
