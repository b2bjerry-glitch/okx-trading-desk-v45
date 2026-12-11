"""OKX V4.5 trading discipline API.

uvicorn main:app --host 127.0.0.1 --port 8000
"""

from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

import asyncio

from analytics import build_analytics, trades_to_csv, trades_to_xlsx
from audit_engine import (
    audit_exchange_positions,
    fetch_close_fill_for_trade,
    import_rogue_trade,
    sync_equity_from_okx,
)
from database import get_conn, init_db, row_to_dict, rows_to_dicts
from okx_client import OkxClient, OkxClientError
from risk_engine import (
    EXIT_TRIGGERS,
    EXIT_TRIGGER_CN,
    GATE_LAYERS,
    SYMBOL_SPECS,
    attach_unrealized_cny,
    bars_since,
    compute_position_size,
    compute_unrealized,
    daily_breaker_state,
    forbid_wash_compliance,
    normalize_setup,
    now_iso,
    now_shanghai,
    rule_lights,
    session_state,
    summarize_gate_checks,
    today_shanghai,
    validate_gate_or_violation,
    validate_move_sl,
    violation_lockout_state,
)

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
INDEX_PATH = STATIC_DIR / "index.html"

CORE_SYMBOLS = ("BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP")


def cn_http(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail)


def load_config(conn) -> dict:
    row = conn.execute("SELECT * FROM account_config WHERE id = 1").fetchone()
    if row is None:
        raise cn_http(500, "账户配置缺失")
    return row_to_dict(row)


def okx_client_from_config(cfg: dict) -> OkxClient:
    return OkxClient(mode=cfg.get("okx_mode") or "READ_ONLY")


def latest_two_trades(conn) -> list:
    return rows_to_dicts(
        conn.execute(
            """
            SELECT compliance_status, created_at, closed_at, id
            FROM trade_ledger
            ORDER BY created_at DESC, id DESC
            LIMIT 2
            """
        ).fetchall()
    )


def closed_trades(conn) -> list:
    return rows_to_dicts(
        conn.execute("SELECT * FROM trade_ledger WHERE status = 'CLOSED'").fetchall()
    )


def active_workflow(conn) -> Optional[dict]:
    return row_to_dict(
        conn.execute(
            """
            SELECT * FROM workflow_sessions
            WHERE status = 'ACTIVE'
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
    )


def cancel_active_workflows(conn) -> int:
    cur = conn.execute(
        """
        UPDATE workflow_sessions
        SET status = 'CANCELLED', updated_at = ?
        WHERE status = 'ACTIVE'
        """,
        (now_iso(),),
    )
    return cur.rowcount


def get_watch(conn, watch_id: Optional[int]) -> Optional[dict]:
    if not watch_id:
        return None
    return row_to_dict(
        conn.execute("SELECT * FROM daily_watch_logs WHERE id = ?", (watch_id,)).fetchone()
    )


def dumps(data: Any) -> Optional[str]:
    if data is None:
        return None
    if isinstance(data, str):
        return data
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def loads(data: Any, default=None):
    if data is None or data == "":
        return default
    if isinstance(data, (dict, list)):
        return data
    try:
        return json.loads(data)
    except Exception:
        return default


# ---------- pydantic models ----------


class ConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    equity_usdt: Optional[float] = Field(default=None, gt=0)
    usd_cny_rate: Optional[float] = Field(default=None, gt=0)
    risk_mode: Optional[Literal["PERCENT", "FIXED_USDT"]] = None
    risk_pct: Optional[float] = Field(default=None, gt=0, le=1)
    risk_fixed_usdt: Optional[float] = Field(default=None, gt=0)
    daily_loss_limit_pct: Optional[float] = Field(default=None, gt=0, le=1)
    fee_rate_roundtrip: Optional[float] = Field(default=None, gt=0, le=0.05)
    default_mmr: Optional[float] = Field(default=None, gt=0, le=0.2)
    main_ratio: Optional[float] = Field(default=None, gt=0, le=1)
    is_dst: Optional[int] = Field(default=None, ge=0, le=1)
    block_b1_in_strong_trend: Optional[int] = Field(default=None, ge=0, le=1)
    okx_mode: Optional[Literal["READ_ONLY", "DEMO", "LIVE"]] = None


class Step1Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: Literal["BTC-USDT-SWAP", "ETH-USDT-SWAP", "SOL-USDT-SWAP"]
    pre_market_equity: Optional[float] = None
    macro_event_flag: int = 0
    macro_event_note: Optional[str] = None
    d1_key_levels: Optional[str] = None
    h4_cycle: Literal["STRONG_TREND", "NARROW_CHANNEL", "WIDE_CHANNEL", "TRADING_RANGE"]
    h4_bias: Literal["BULL", "BEAR", "NEUTRAL"]
    poc_price: Optional[float] = None
    hvn_levels: Optional[str] = None
    lvn_levels: Optional[str] = None
    in_watch_zone: int = 0
    h1_gap_status: Optional[str] = None
    oi_trend: Optional[Literal["UP", "DOWN", "FLAT"]] = None
    cvd_status: Optional[Literal["ALIGNED", "DIVERGENCE", "NEUTRAL"]] = None
    last_price: Optional[float] = None
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None
    ct_val: Optional[float] = None
    watch_note: Optional[str] = None
    sync_market: bool = False


class Step2Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    setup_type: Literal[
        "SETUP_A_PULLBACK",
        "SETUP_B1_WITH_BIAS",
        "SETUP_B2_COUNTER_BIAS",
        "NON_STANDARD",
    ]
    direction: Literal["LONG", "SHORT"]
    gate_checks: dict[str, bool] = Field(default_factory=dict)
    clx_bonus: int = 0
    strong_trend_relax_rr: int = 0
    violation_override: bool = False
    violation_reason: Optional[str] = None
    order_type: Optional[Literal["STOP_BREAKOUT", "MARKET_CLOSE"]] = None
    sl_anchor_type: Optional[Literal["SIGNAL_BAR", "SWING_POINT", "FAKEOUT_WICK"]] = None


class Step3Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_price: float
    sl_price: float
    tp_price: float
    risk_mode: Optional[Literal["PERCENT", "FIXED_USDT"]] = None
    risk_value: Optional[float] = None
    use_live_spec: bool = True
    order_type: Optional[Literal["STOP_BREAKOUT", "MARKET_CLOSE"]] = None
    sl_anchor_type: Optional[Literal["SIGNAL_BAR", "SWING_POINT", "FAKEOUT_WICK"]] = None


class Step4Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    live_confirm_symbol: Optional[str] = None
    leverage: Optional[float] = None
    note: Optional[str] = None


class ObservationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["STEP1_WATCH", "STEP2_GATE", "STEP3_CALC"]
    unmet_reason: str
    watch_trigger_note: Optional[str] = None
    snapshot: Optional[dict] = None
    reset_workflow: bool = True
    # optional fields when archiving without active session
    symbol: Optional[str] = None
    trade_date: Optional[str] = None
    h4_cycle: Optional[str] = None
    h4_bias: Optional[str] = None
    setup_type: Optional[str] = None
    direction: Optional[str] = None
    ref_price: Optional[float] = None
    sl_price: Optional[float] = None
    tp_price: Optional[float] = None
    planned_rr: Optional[float] = None
    step1: Optional[Step1Body] = None


class ObservationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Optional[Literal["WATCHING", "EXPIRED"]] = None
    watch_trigger_note: Optional[str] = None
    review_note: Optional[str] = None


class WatchLogCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trade_date: Optional[str] = None
    symbol: Optional[str] = None
    pre_market_equity: Optional[float] = None
    macro_event_flag: int = 0
    macro_event_note: Optional[str] = None
    d1_key_levels: Optional[str] = None
    h4_cycle: Optional[str] = None
    h4_bias: Optional[str] = None
    poc_price: Optional[float] = None
    hvn_levels: Optional[str] = None
    lvn_levels: Optional[str] = None
    in_watch_zone: int = 0
    h1_gap_status: Optional[str] = None
    oi_trend: Optional[str] = None
    cvd_status: Optional[str] = None
    last_price: Optional[float] = None
    funding_rate: Optional[float] = None
    open_interest: Optional[float] = None
    ct_val: Optional[float] = None
    watch_note: Optional[str] = None


class MoveSlBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    new_sl_price: float
    live_confirm_symbol: Optional[str] = None


class PartialCloseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["MAIN_TP", "HALF_CLOSE"]
    exit_price: Optional[float] = None
    live_confirm_symbol: Optional[str] = None


class CloseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exit_price: float
    exit_trigger: Literal[
        "TP_FRONT_RUN",
        "TRAILING_MAJOR_HL_LH",
        "HARD_STOP_LOSS",
        "TIME_STOP_6_8_BARS",
        "VOLUME_FALSIFICATION",
        "MACRO_EVENT_HEDGE",
        "EMOTIONAL_MANUAL",
    ]
    realized_pnl_usdt: Optional[float] = None
    realized_net_r: Optional[float] = None
    mfe_r: Optional[float] = None
    mae_r: Optional[float] = None
    review_note: Optional[str] = None
    live_confirm_symbol: Optional[str] = None


class RogueImportBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str
    direction: Literal["LONG", "SHORT"]
    contracts_sz: float
    avg_px: Optional[float] = None
    mark_px: Optional[float] = None
    okx_pos_id: Optional[str] = None
    mgn_mode: Optional[str] = None
    lever: Optional[float] = None
    ct_val: Optional[float] = None
    liq_px: Optional[float] = None


class SyncOkxCloseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    apply: bool = True
    exit_trigger: Optional[
        Literal[
            "TP_FRONT_RUN",
            "TRAILING_MAJOR_HL_LH",
            "HARD_STOP_LOSS",
            "TIME_STOP_6_8_BARS",
            "VOLUME_FALSIFICATION",
            "MACRO_EVENT_HEDGE",
            "EMOTIONAL_MANUAL",
        ]
    ] = None
    review_note: Optional[str] = None


class TradeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_note: Optional[str] = None
    mfe_r: Optional[float] = None
    mae_r: Optional[float] = None
    compliance_status: Optional[Literal["COMPLIANT", "VIOLATION"]] = None
    violation_reason: Optional[str] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="OKX 交易纪律终端 V4.5", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
def index():
    if INDEX_PATH.exists():
        return FileResponse(INDEX_PATH)
    return {"message": "OKX V4.5 后端运行中", "docs": "/docs"}


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/favicon.ico")
def favicon():
    # 避免浏览器默认请求产生控制台 404；本系统无独立图标资源。
    return Response(status_code=204)




@app.get("/api/status")
def api_status():
    now = now_shanghai()
    with get_conn() as conn:
        cfg = load_config(conn)
        closed = closed_trades(conn)
        breaker = daily_breaker_state(
            closed, cfg["equity_usdt"], cfg["daily_loss_limit_pct"], today_shanghai()
        )
        lockout = violation_lockout_state(latest_two_trades(conn), now)
        session = session_state(now, cfg.get("is_dst") or 0)
        watching_count = conn.execute(
            "SELECT COUNT(*) AS c FROM observation_logs WHERE status = 'WATCHING'"
        ).fetchone()["c"]
        open_count = conn.execute(
            "SELECT COUNT(*) AS c FROM trade_ledger WHERE status = 'OPEN'"
        ).fetchone()["c"]
    return {
        "equity_usdt": cfg["equity_usdt"],
        "usd_cny_rate": cfg["usd_cny_rate"],
        "equity_cny": float(cfg["equity_usdt"]) * float(cfg["usd_cny_rate"]),
        "realized_pnl_usdt_today": breaker["realized_pnl_usdt"],
        "realized_net_r_today": breaker["realized_net_r"],
        "daily_breaker": breaker["daily_breaker"],
        "daily_breaker_reason": breaker["daily_breaker_reason"],
        "daily_loss_usdt": breaker["daily_loss_usdt"],
        "daily_loss_limit_usdt": breaker["daily_loss_limit_usdt"],
        "violation_lockout": lockout["violation_lockout"],
        "lockout_until": lockout["lockout_until"],
        "lockout_remaining_minutes": lockout["lockout_remaining_minutes"],
        "lockout_reason": lockout["lockout_reason"],
        "now_shanghai": now.isoformat(timespec="seconds"),
        "session_tag": session["session_tag"],
        "session_label": session["session_label"],
        "is_dst": int(cfg.get("is_dst") or 0),
        "okx_mode": cfg.get("okx_mode") or "READ_ONLY",
        "watching_count": watching_count,
        "open_positions": open_count,
        "okx_api_configured": bool(
            os.getenv("OKX_API_KEY", "").strip()
            and os.getenv("OKX_SECRET_KEY", "").strip()
            and os.getenv("OKX_PASSPHRASE", "").strip()
        ),
        "okx_allow_live": os.getenv("OKX_ALLOW_LIVE", "false").strip().lower()
        in ("1", "true", "yes"),
        "gate_layers": GATE_LAYERS,
        "exit_triggers": [
            {"value": k, "label": EXIT_TRIGGER_CN[k]} for k in EXIT_TRIGGERS
        ],
    }


@app.get("/api/config")
def api_get_config():
    with get_conn() as conn:
        return load_config(conn)


@app.put("/api/config")
def api_put_config(body: ConfigUpdate):
    payload = body.model_dump(exclude_unset=True)
    if not payload:
        raise cn_http(400, "没有可更新的配置字段")
    if payload.get("okx_mode") == "LIVE":
        allow = os.getenv("OKX_ALLOW_LIVE", "false").strip().lower() in ("1", "true", "yes")
        if not allow:
            raise cn_http(403, "环境变量未允许实盘，无法将运行模式设为 LIVE")
    sets = ", ".join(f"{k} = ?" for k in payload.keys())
    values = list(payload.values())
    with get_conn() as conn:
        conn.execute(f"UPDATE account_config SET {sets} WHERE id = 1", values)
        return load_config(conn)


@app.get("/api/okx/market/{symbol}")
async def api_market(symbol: str):
    if symbol not in CORE_SYMBOLS:
        raise cn_http(400, "仅支持 BTC/ETH/SOL USDT 永续")
    with get_conn() as conn:
        cfg = load_config(conn)
    client = okx_client_from_config(cfg)
    return await client.get_market_bundle(symbol)


@app.get("/api/workflow/active")
def api_workflow_active():
    with get_conn() as conn:
        wf = active_workflow(conn)
        if not wf:
            return {"active": False, "workflow": None, "daily_watch": None}
        watch = get_watch(conn, wf.get("daily_watch_id"))
        wf["gate_checks"] = loads(wf.get("gate_checks_json"), {})
        wf["calc_snapshot"] = loads(wf.get("calc_snapshot_json"), None)
        return {"active": True, "workflow": wf, "daily_watch": watch}


@app.post("/api/workflow/reset")
def api_workflow_reset():
    with get_conn() as conn:
        n = cancel_active_workflows(conn)
    return {"ok": True, "cancelled": n, "message": "已取消当前活跃流程，可从第 1 步重新开始"}


@app.post("/api/workflow/step1")
async def api_workflow_step1(body: Step1Body):
    now = now_shanghai()
    with get_conn() as conn:
        cfg = load_config(conn)
        closed = closed_trades(conn)
        breaker = daily_breaker_state(
            closed, cfg["equity_usdt"], cfg["daily_loss_limit_pct"], today_shanghai()
        )
        lockout = violation_lockout_state(latest_two_trades(conn), now)

        market = {}
        if body.sync_market:
            client = okx_client_from_config(cfg)
            market = await client.get_market_bundle(body.symbol)

        last_price = body.last_price if body.last_price is not None else market.get("last_price")
        funding_rate = (
            body.funding_rate if body.funding_rate is not None else market.get("funding_rate")
        )
        open_interest = (
            body.open_interest if body.open_interest is not None else market.get("open_interest")
        )
        ct_val = body.ct_val if body.ct_val is not None else market.get("ctVal")

        blockers = []
        if breaker["daily_breaker"]:
            blockers.append(breaker["daily_breaker_reason"] or "已触发日熔断")
        if lockout["violation_lockout"]:
            blockers.append(lockout["lockout_reason"] or "连续违规停盘中")
        if int(body.macro_event_flag or 0) == 1:
            blockers.append("存在宏观高危事件，禁止推进开单流程")
        if int(body.in_watch_zone or 0) != 1:
            blockers.append("尚未进入观察区，不能推进到第 2 步")

        cur = conn.execute(
            """
            INSERT INTO daily_watch_logs (
                created_at, trade_date, symbol, pre_market_equity, source_type,
                macro_event_flag, macro_event_note, d1_key_levels,
                h4_cycle, h4_bias, poc_price, hvn_levels, lvn_levels, in_watch_zone,
                h1_gap_status, oi_trend, cvd_status, last_price, funding_rate,
                open_interest, ct_val, watch_note
            ) VALUES (?, ?, ?, ?, 'WORKFLOW', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso(),
                today_shanghai(),
                body.symbol,
                body.pre_market_equity if body.pre_market_equity is not None else cfg["equity_usdt"],
                int(body.macro_event_flag or 0),
                body.macro_event_note,
                body.d1_key_levels,
                body.h4_cycle,
                body.h4_bias,
                body.poc_price,
                body.hvn_levels,
                body.lvn_levels,
                int(body.in_watch_zone or 0),
                body.h1_gap_status,
                body.oi_trend,
                body.cvd_status,
                last_price,
                funding_rate,
                open_interest,
                ct_val,
                body.watch_note,
            ),
        )
        watch_id = cur.lastrowid
        watch = get_watch(conn, watch_id)

        if blockers:
            return {
                "ok": False,
                "advanced": False,
                "blockers": blockers,
                "message": "；".join(blockers),
                "daily_watch": watch,
                "workflow": active_workflow(conn),
            }

        cancel_active_workflows(conn)
        cur = conn.execute(
            """
            INSERT INTO workflow_sessions (
                created_at, updated_at, status, current_step, daily_watch_id, symbol
            ) VALUES (?, ?, 'ACTIVE', 2, ?, ?)
            """,
            (now_iso(), now_iso(), watch_id, body.symbol),
        )
        wf = row_to_dict(
            conn.execute("SELECT * FROM workflow_sessions WHERE id = ?", (cur.lastrowid,)).fetchone()
        )
        return {
            "ok": True,
            "advanced": True,
            "message": "第 1 步通过，已进入第 2 步门禁",
            "daily_watch": watch,
            "workflow": wf,
        }


@app.post("/api/workflow/step2")
def api_workflow_step2(body: Step2Body):
    with get_conn() as conn:
        cfg = load_config(conn)
        wf = active_workflow(conn)
        if not wf:
            raise cn_http(400, "没有进行中的流程，请先完成第 1 步")
        if int(wf["current_step"]) != 2:
            raise cn_http(400, f"当前在第 {wf['current_step']} 步，不能跨步提交第 2 步")
        watch = get_watch(conn, wf.get("daily_watch_id"))
        h4_cycle = watch.get("h4_cycle") if watch else None
        result = validate_gate_or_violation(
            h4_cycle=h4_cycle,
            setup_type=body.setup_type,
            gate_checks=body.gate_checks or {},
            block_b1_in_strong_trend=bool(cfg.get("block_b1_in_strong_trend", 1)),
            violation_override=body.violation_override,
            violation_reason=body.violation_reason or "",
        )
        if not result["ok"]:
            raise cn_http(400, result["message"])

        summary = summarize_gate_checks(body.gate_checks or {}, bool(body.clx_bonus))
        compliance = result["compliance_status"]
        violation_reason = result.get("violation_reason") or ""
        is_override = 1 if compliance == "VIOLATION" else 0

        conn.execute(
            """
            UPDATE workflow_sessions SET
                updated_at = ?, current_step = 3,
                setup_type = ?, direction = ?, strong_trend_relax_rr = ?,
                gate_checks_json = ?, clx_bonus = ?, entry_rationale_summary = ?,
                is_violation_override = ?, violation_reason = ?,
                order_type = ?, sl_anchor_type = ?
            WHERE id = ?
            """,
            (
                now_iso(),
                normalize_setup(body.setup_type),
                body.direction,
                int(body.strong_trend_relax_rr or 0),
                dumps(body.gate_checks or {}),
                int(body.clx_bonus or 0),
                summary,
                is_override,
                violation_reason,
                body.order_type,
                body.sl_anchor_type,
                wf["id"],
            ),
        )
        wf = row_to_dict(
            conn.execute("SELECT * FROM workflow_sessions WHERE id = ?", (wf["id"],)).fetchone()
        )
        wf["gate_checks"] = loads(wf.get("gate_checks_json"), {})
        return {
            "ok": True,
            "message": "第 2 步通过，已进入第 3 步算仓",
            "compliance_status": compliance,
            "entry_rationale_summary": summary,
            "workflow": wf,
            "daily_watch": watch,
        }


async def _run_sizing(conn, wf: dict, body: Step3Body, cfg: dict):
    live_spec = None
    if body.use_live_spec:
        client = okx_client_from_config(cfg)
        market = await client.get_market_bundle(wf["symbol"])
        live_spec = {
            "ctVal": market.get("ctVal"),
            "lotSz": market.get("lotSz"),
            "minSz": market.get("minSz"),
            "tickSz": market.get("tickSz"),
        }
    risk_mode = body.risk_mode or cfg.get("risk_mode") or "PERCENT"
    try:
        result = compute_position_size(
            symbol=wf["symbol"],
            direction=wf["direction"],
            setup_type=wf["setup_type"],
            entry_price=body.entry_price,
            sl_price=body.sl_price,
            tp_price=body.tp_price,
            equity_usdt=cfg["equity_usdt"],
            usd_cny_rate=cfg["usd_cny_rate"],
            risk_mode=risk_mode,
            risk_pct=cfg["risk_pct"],
            risk_fixed_usdt=cfg["risk_fixed_usdt"],
            risk_value=body.risk_value,
            fee_rate_roundtrip=cfg["fee_rate_roundtrip"],
            default_mmr=cfg["default_mmr"],
            main_ratio=cfg["main_ratio"],
            strong_trend_relax_rr=bool(wf.get("strong_trend_relax_rr")),
            live_spec=live_spec,
        )
    except ValueError as exc:
        raise cn_http(400, str(exc)) from exc
    return result


@app.post("/api/workflow/step3/preview")
async def api_workflow_step3_preview(body: Step3Body):
    with get_conn() as conn:
        cfg = load_config(conn)
        wf = active_workflow(conn)
        if not wf:
            raise cn_http(400, "没有进行中的流程")
        if int(wf["current_step"]) not in (3, 4):
            raise cn_http(400, f"当前在第 {wf['current_step']} 步，不能预览算仓")
        if not wf.get("direction") or not wf.get("setup_type"):
            raise cn_http(400, "流程缺少方向或剧本，请先完成第 2 步")
        result = await _run_sizing(conn, wf, body, cfg)
        data = result.to_dict()
        data["preview_only"] = True
        return data


@app.post("/api/workflow/step3/confirm")
async def api_workflow_step3_confirm(body: Step3Body):
    with get_conn() as conn:
        cfg = load_config(conn)
        wf = active_workflow(conn)
        if not wf:
            raise cn_http(400, "没有进行中的流程")
        if int(wf["current_step"]) != 3:
            raise cn_http(400, f"当前在第 {wf['current_step']} 步，不能确认第 3 步")
        result = await _run_sizing(conn, wf, body, cfg)
        if result.contracts_sz <= 0:
            raise cn_http(400, result.message or "合约张数不足最小下单量")
        setup = normalize_setup(wf["setup_type"])
        if setup not in ("NON_STANDARD", "OTHER") and not result.rr_ok:
            raise cn_http(400, result.message or "净盈亏比未达标")

        risk_mode = body.risk_mode or cfg.get("risk_mode") or "PERCENT"
        snapshot = result.to_dict()
        order_type = body.order_type if body.order_type is not None else wf.get("order_type")
        sl_anchor_type = (
            body.sl_anchor_type if body.sl_anchor_type is not None else wf.get("sl_anchor_type")
        )
        conn.execute(
            """
            UPDATE workflow_sessions SET
                updated_at = ?, current_step = 4,
                entry_price = ?, sl_price = ?, tp_price = ?,
                risk_mode = ?, risk_value = ?, calc_snapshot_json = ?,
                order_type = ?, sl_anchor_type = ?
            WHERE id = ?
            """,
            (
                now_iso(),
                body.entry_price,
                body.sl_price,
                body.tp_price,
                risk_mode,
                body.risk_value,
                dumps(snapshot),
                order_type,
                sl_anchor_type,
                wf["id"],
            ),
        )
        wf = row_to_dict(
            conn.execute("SELECT * FROM workflow_sessions WHERE id = ?", (wf["id"],)).fetchone()
        )
        wf["calc_snapshot"] = snapshot
        return {
            "ok": True,
            "message": "算仓已锁定，进入第 4 步执行",
            "sizing": snapshot,
            "workflow": wf,
        }


@app.post("/api/workflow/step4/execute")
async def api_workflow_step4_execute(body: Step4Body):
    with get_conn() as conn:
        cfg = load_config(conn)
        wf = active_workflow(conn)
        if not wf:
            raise cn_http(400, "没有进行中的流程")
        if int(wf["current_step"]) != 4:
            raise cn_http(400, f"当前在第 {wf['current_step']} 步，不能执行开仓")
        snapshot = loads(wf.get("calc_snapshot_json"))
        if not snapshot:
            raise cn_http(400, "缺少算仓快照，请先确认第 3 步")

        mode = cfg.get("okx_mode") or "READ_ONLY"
        session = session_state(now_shanghai(), cfg.get("is_dst") or 0)
        compliance = "VIOLATION" if int(wf.get("is_violation_override") or 0) == 1 else "COMPLIANT"
        if snapshot.get("compliance_forced_violation"):
            compliance = "VIOLATION"
        violation_reason = wf.get("violation_reason") or (
            "非标准剧本" if compliance == "VIOLATION" and not wf.get("violation_reason") else None
        )

        okx_ord_id = None
        okx_algo_id = None
        okx_pos_id = None
        if mode in ("DEMO", "LIVE"):
            client = okx_client_from_config(cfg)
            try:
                resp = await client.place_order_with_sl(
                    symbol=wf["symbol"],
                    direction=wf["direction"],
                    contracts_sz=float(snapshot["contracts_sz"]),
                    entry_price=float(snapshot["entry_price"]),
                    sl_price=float(snapshot["sl_price"]),
                    leverage=float(body.leverage or snapshot.get("suggested_leverage") or 1),
                    live_confirm_symbol=body.live_confirm_symbol,
                )
                data0 = (resp.get("data") or [{}])[0]
                okx_ord_id = data0.get("ordId")
                okx_algo_id = data0.get("algoId")
            except OkxClientError as exc:
                raise cn_http(exc.status_code, exc.message) from exc

        cur = conn.execute(
            """
            INSERT INTO trade_ledger (
                created_at, trade_date, execution_mode, status, symbol, direction,
                setup_type, session_tag, entry_price, initial_sl_price, current_sl_price,
                tp_price, leverage, planned_risk_usdt, actual_risk_usdt, coin_qty,
                contracts_sz, ct_val, notional_usdt, notional_cny, max_safe_leverage,
                net_rr, fee_to_risk_pct, main_contracts_sz, runner_contracts_sz,
                runner_breakeven_price, main_tp_done, entry_rationale_summary,
                entry_rationale_json, clx_bonus, compliance_status, violation_reason,
                okx_ord_id, okx_algo_id, okx_pos_id, review_note, daily_watch_id,
                workflow_session_id
            ) VALUES (
                ?, ?, ?, 'OPEN', ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, 0, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?, ?,
                ?
            )
            """,
            (
                now_iso(),
                today_shanghai(),
                mode,
                wf["symbol"],
                wf["direction"],
                wf["setup_type"],
                session["session_tag"],
                snapshot["entry_price"],
                snapshot["sl_price"],
                snapshot["sl_price"],
                snapshot["tp_price"],
                body.leverage or snapshot.get("suggested_leverage"),
                snapshot["planned_risk_usdt"],
                snapshot["actual_risk_usdt"],
                snapshot["coin_qty"],
                snapshot["contracts_sz"],
                snapshot["ct_val"],
                snapshot["notional_usdt"],
                snapshot["notional_cny"],
                snapshot["max_safe_leverage"],
                snapshot["net_rr"],
                snapshot["fee_to_risk_pct"],
                snapshot["main_contracts_sz"],
                snapshot["runner_contracts_sz"],
                snapshot["runner_breakeven_price"],
                wf.get("entry_rationale_summary"),
                wf.get("gate_checks_json"),
                int(wf.get("clx_bonus") or 0),
                compliance,
                violation_reason,
                okx_ord_id,
                okx_algo_id,
                okx_pos_id,
                body.note,
                wf.get("daily_watch_id"),
                wf["id"],
            ),
        )
        trade_id = cur.lastrowid
        conn.execute(
            """
            UPDATE workflow_sessions
            SET status = 'EXECUTED', updated_at = ?, trade_id = ?
            WHERE id = ?
            """,
            (now_iso(), trade_id, wf["id"]),
        )
        trade = row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )
        return {
            "ok": True,
            "message": "开仓已登记" if mode == "READ_ONLY" else "已提交交易所并登记台账",
            "execution_mode": mode,
            "trade": trade,
        }


@app.post("/api/observations")
def api_create_observation(body: ObservationCreate):
    with get_conn() as conn:
        cfg = load_config(conn)
        wf = active_workflow(conn)
        snapshot = body.snapshot or {}
        watch_id = None
        symbol = body.symbol
        h4_cycle = body.h4_cycle
        h4_bias = body.h4_bias
        setup_type = body.setup_type
        direction = body.direction
        ref_price = body.ref_price
        sl_price = body.sl_price
        tp_price = body.tp_price
        planned_rr = body.planned_rr
        session_id = wf["id"] if wf else None

        if body.stage == "STEP1_WATCH":
            step1 = body.step1
            if step1 is None and isinstance(snapshot.get("step1"), dict):
                step1 = Step1Body(**snapshot["step1"])
            if step1 is None:
                # minimal archive from flat fields
                symbol = symbol or snapshot.get("symbol")
                if not symbol:
                    raise cn_http(400, "第 1 步存档需要 symbol 或 step1 数据")
                cur = conn.execute(
                    """
                    INSERT INTO daily_watch_logs (
                        created_at, trade_date, symbol, pre_market_equity, source_type,
                        macro_event_flag, macro_event_note, d1_key_levels,
                        h4_cycle, h4_bias, poc_price, hvn_levels, lvn_levels, in_watch_zone,
                        watch_note
                    ) VALUES (?, ?, ?, ?, 'WORKFLOW', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now_iso(),
                        body.trade_date or today_shanghai(),
                        symbol,
                        snapshot.get("pre_market_equity", cfg["equity_usdt"]),
                        int(snapshot.get("macro_event_flag") or 0),
                        snapshot.get("macro_event_note"),
                        snapshot.get("d1_key_levels"),
                        snapshot.get("h4_cycle") or h4_cycle,
                        snapshot.get("h4_bias") or h4_bias,
                        snapshot.get("poc_price"),
                        snapshot.get("hvn_levels"),
                        snapshot.get("lvn_levels"),
                        int(snapshot.get("in_watch_zone") or 0),
                        snapshot.get("watch_note") or body.unmet_reason,
                    ),
                )
                watch_id = cur.lastrowid
                h4_cycle = h4_cycle or snapshot.get("h4_cycle")
                h4_bias = h4_bias or snapshot.get("h4_bias")
            else:
                cur = conn.execute(
                    """
                    INSERT INTO daily_watch_logs (
                        created_at, trade_date, symbol, pre_market_equity, source_type,
                        macro_event_flag, macro_event_note, d1_key_levels,
                        h4_cycle, h4_bias, poc_price, hvn_levels, lvn_levels, in_watch_zone,
                        h1_gap_status, oi_trend, cvd_status, last_price, funding_rate,
                        open_interest, ct_val, watch_note
                    ) VALUES (?, ?, ?, ?, 'WORKFLOW', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        now_iso(),
                        body.trade_date or today_shanghai(),
                        step1.symbol,
                        step1.pre_market_equity
                        if step1.pre_market_equity is not None
                        else cfg["equity_usdt"],
                        int(step1.macro_event_flag or 0),
                        step1.macro_event_note,
                        step1.d1_key_levels,
                        step1.h4_cycle,
                        step1.h4_bias,
                        step1.poc_price,
                        step1.hvn_levels,
                        step1.lvn_levels,
                        int(step1.in_watch_zone or 0),
                        step1.h1_gap_status,
                        step1.oi_trend,
                        step1.cvd_status,
                        step1.last_price,
                        step1.funding_rate,
                        step1.open_interest,
                        step1.ct_val,
                        step1.watch_note or body.unmet_reason,
                    ),
                )
                watch_id = cur.lastrowid
                symbol = step1.symbol
                h4_cycle = step1.h4_cycle
                h4_bias = step1.h4_bias
                snapshot = {**snapshot, "step1": step1.model_dump(), "daily_watch_id": watch_id}
        else:
            if wf:
                symbol = symbol or wf.get("symbol")
                setup_type = setup_type or wf.get("setup_type")
                direction = direction or wf.get("direction")
                ref_price = ref_price if ref_price is not None else wf.get("entry_price")
                sl_price = sl_price if sl_price is not None else wf.get("sl_price")
                tp_price = tp_price if tp_price is not None else wf.get("tp_price")
                snap = loads(wf.get("calc_snapshot_json"), {}) or {}
                planned_rr = planned_rr if planned_rr is not None else snap.get("net_rr")
                watch = get_watch(conn, wf.get("daily_watch_id"))
                if watch:
                    h4_cycle = h4_cycle or watch.get("h4_cycle")
                    h4_bias = h4_bias or watch.get("h4_bias")
                    watch_id = watch.get("id")
                snapshot = {
                    **snapshot,
                    "workflow": {
                        k: wf.get(k)
                        for k in (
                            "id",
                            "current_step",
                            "symbol",
                            "setup_type",
                            "direction",
                            "strong_trend_relax_rr",
                            "gate_checks_json",
                            "clx_bonus",
                            "entry_rationale_summary",
                            "is_violation_override",
                            "violation_reason",
                            "order_type",
                            "sl_anchor_type",
                            "entry_price",
                            "sl_price",
                            "tp_price",
                            "risk_mode",
                            "risk_value",
                            "calc_snapshot_json",
                            "daily_watch_id",
                        )
                    },
                    "daily_watch": watch,
                }

        if not symbol:
            raise cn_http(400, "观察单缺少标的")

        cur = conn.execute(
            """
            INSERT INTO observation_logs (
                created_at, updated_at, trade_date, symbol, stage, status,
                h4_cycle, h4_bias, setup_type, direction, ref_price, sl_price,
                tp_price, planned_rr, unmet_reason, watch_trigger_note,
                snapshot_json, workflow_session_id
            ) VALUES (?, ?, ?, ?, ?, 'WATCHING', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso(),
                now_iso(),
                body.trade_date or today_shanghai(),
                symbol,
                body.stage,
                h4_cycle,
                h4_bias,
                normalize_setup(setup_type) if setup_type else None,
                direction,
                ref_price,
                sl_price,
                tp_price,
                planned_rr,
                body.unmet_reason,
                body.watch_trigger_note,
                dumps(snapshot),
                session_id,
            ),
        )
        obs_id = cur.lastrowid
        if body.reset_workflow:
            cancel_active_workflows(conn)
        obs = row_to_dict(
            conn.execute("SELECT * FROM observation_logs WHERE id = ?", (obs_id,)).fetchone()
        )
        return {"ok": True, "observation": obs, "daily_watch_id": watch_id}


@app.get("/api/observations")
def api_list_observations(
    symbol: Optional[str] = None,
    status: Optional[str] = None,
    stage: Optional[str] = None,
):
    clauses = []
    params: list[Any] = []
    if symbol:
        clauses.append("symbol = ?")
        params.append(symbol)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if stage:
        clauses.append("stage = ?")
        params.append(stage)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with get_conn() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT * FROM observation_logs
                {where}
                ORDER BY id DESC
                LIMIT 100
                """,
                params,
            ).fetchall()
        )
    for row in rows:
        row["snapshot"] = loads(row.get("snapshot_json"), {})
    return {"items": rows, "count": len(rows)}


@app.put("/api/observations/{obs_id}")
def api_update_observation(obs_id: int, body: ObservationUpdate):
    payload = body.model_dump(exclude_unset=True)
    if not payload:
        raise cn_http(400, "没有可更新字段")
    with get_conn() as conn:
        row = row_to_dict(
            conn.execute("SELECT * FROM observation_logs WHERE id = ?", (obs_id,)).fetchone()
        )
        if not row:
            raise cn_http(404, "观察单不存在")
        sets = ", ".join(f"{k} = ?" for k in payload.keys())
        conn.execute(
            f"UPDATE observation_logs SET {sets}, updated_at = ? WHERE id = ?",
            [*payload.values(), now_iso(), obs_id],
        )
        return row_to_dict(
            conn.execute("SELECT * FROM observation_logs WHERE id = ?", (obs_id,)).fetchone()
        )


@app.post("/api/observations/{obs_id}/activate")
def api_activate_observation(obs_id: int):
    with get_conn() as conn:
        obs = row_to_dict(
            conn.execute("SELECT * FROM observation_logs WHERE id = ?", (obs_id,)).fetchone()
        )
        if not obs:
            raise cn_http(404, "观察单不存在")
        if obs.get("status") == "EXPIRED":
            raise cn_http(400, "已过期观察单不能激活")
        snapshot = loads(obs.get("snapshot_json"), {}) or {}
        cancel_active_workflows(conn)

        stage = obs["stage"]
        if stage == "STEP1_WATCH":
            current_step = 1
        elif stage == "STEP2_GATE":
            current_step = 2
        else:
            current_step = 3

        daily_watch_id = None
        if snapshot.get("daily_watch_id"):
            daily_watch_id = snapshot["daily_watch_id"]
        elif snapshot.get("daily_watch") and snapshot["daily_watch"].get("id"):
            daily_watch_id = snapshot["daily_watch"]["id"]

        wf_snap = snapshot.get("workflow") or {}
        cur = conn.execute(
            """
            INSERT INTO workflow_sessions (
                created_at, updated_at, status, current_step, daily_watch_id,
                observation_id, symbol, setup_type, direction, strong_trend_relax_rr,
                gate_checks_json, clx_bonus, entry_rationale_summary,
                is_violation_override, violation_reason, order_type, sl_anchor_type,
                entry_price, sl_price, tp_price, risk_mode, risk_value, calc_snapshot_json
            ) VALUES (?, ?, 'ACTIVE', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso(),
                now_iso(),
                current_step,
                daily_watch_id or wf_snap.get("daily_watch_id"),
                obs_id,
                obs.get("symbol") or wf_snap.get("symbol"),
                obs.get("setup_type") or wf_snap.get("setup_type"),
                obs.get("direction") or wf_snap.get("direction"),
                int(wf_snap.get("strong_trend_relax_rr") or 0),
                wf_snap.get("gate_checks_json"),
                int(wf_snap.get("clx_bonus") or 0),
                wf_snap.get("entry_rationale_summary"),
                int(wf_snap.get("is_violation_override") or 0),
                wf_snap.get("violation_reason"),
                wf_snap.get("order_type"),
                wf_snap.get("sl_anchor_type"),
                obs.get("ref_price") if obs.get("ref_price") is not None else wf_snap.get("entry_price"),
                obs.get("sl_price") if obs.get("sl_price") is not None else wf_snap.get("sl_price"),
                obs.get("tp_price") if obs.get("tp_price") is not None else wf_snap.get("tp_price"),
                wf_snap.get("risk_mode"),
                wf_snap.get("risk_value"),
                wf_snap.get("calc_snapshot_json"),
            ),
        )
        wf_id = cur.lastrowid
        conn.execute(
            """
            UPDATE observation_logs
            SET status = 'PROMOTED', updated_at = ?, workflow_session_id = ?
            WHERE id = ?
            """,
            (now_iso(), wf_id, obs_id),
        )
        wf = row_to_dict(
            conn.execute("SELECT * FROM workflow_sessions WHERE id = ?", (wf_id,)).fetchone()
        )
        obs = row_to_dict(
            conn.execute("SELECT * FROM observation_logs WHERE id = ?", (obs_id,)).fetchone()
        )
        return {
            "ok": True,
            "message": f"观察单已激活，恢复到第 {current_step} 步",
            "workflow": wf,
            "observation": obs,
            "daily_watch": get_watch(conn, wf.get("daily_watch_id")),
        }


@app.delete("/api/observations/{obs_id}")
def api_delete_observation(obs_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM observation_logs WHERE id = ?", (obs_id,))
        if cur.rowcount == 0:
            raise cn_http(404, "观察单不存在")
    return {"ok": True}


@app.get("/api/watch-logs")
def api_watch_logs(symbol: Optional[str] = None, days: int = Query(default=30, ge=1, le=365)):
    since = (now_shanghai().date() - timedelta(days=days - 1)).isoformat()
    clauses = ["trade_date >= ?"]
    params: list[Any] = [since]
    if symbol:
        clauses.append("symbol = ?")
        params.append(symbol)
    where = " AND ".join(clauses)
    with get_conn() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"""
                SELECT * FROM daily_watch_logs
                WHERE {where}
                ORDER BY trade_date DESC, id DESC
                """,
                params,
            ).fetchall()
        )
    return {"items": rows, "count": len(rows)}


@app.post("/api/watch-logs")
def api_create_watch_log(body: WatchLogCreate):
    with get_conn() as conn:
        cfg = load_config(conn)
        cur = conn.execute(
            """
            INSERT INTO daily_watch_logs (
                created_at, trade_date, symbol, pre_market_equity, source_type,
                macro_event_flag, macro_event_note, d1_key_levels, h4_cycle, h4_bias,
                poc_price, hvn_levels, lvn_levels, in_watch_zone, h1_gap_status,
                oi_trend, cvd_status, last_price, funding_rate, open_interest, ct_val, watch_note
            ) VALUES (?, ?, ?, ?, 'WORKFLOW', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso(),
                body.trade_date or today_shanghai(),
                body.symbol,
                body.pre_market_equity
                if body.pre_market_equity is not None
                else cfg["equity_usdt"],
                int(body.macro_event_flag or 0),
                body.macro_event_note,
                body.d1_key_levels,
                body.h4_cycle,
                body.h4_bias,
                body.poc_price,
                body.hvn_levels,
                body.lvn_levels,
                int(body.in_watch_zone or 0),
                body.h1_gap_status,
                body.oi_trend,
                body.cvd_status,
                body.last_price,
                body.funding_rate,
                body.open_interest,
                body.ct_val,
                body.watch_note,
            ),
        )
        return row_to_dict(
            conn.execute(
                "SELECT * FROM daily_watch_logs WHERE id = ?", (cur.lastrowid,)
            ).fetchone()
        )


@app.get("/api/trades")
def api_list_trades(
    status: Optional[str] = None,
    symbol: Optional[str] = None,
    setup_type: Optional[str] = None,
    direction: Optional[str] = None,
    session_tag: Optional[str] = None,
    compliance_status: Optional[str] = None,
):
    clauses = []
    params: list[Any] = []
    for key, value in (
        ("status", status),
        ("symbol", symbol),
        ("setup_type", setup_type),
        ("direction", direction),
        ("session_tag", session_tag),
        ("compliance_status", compliance_status),
    ):
        if value:
            clauses.append(f"{key} = ?")
            params.append(value)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with get_conn() as conn:
        rows = rows_to_dicts(
            conn.execute(
                f"SELECT * FROM trade_ledger {where} ORDER BY id DESC",
                params,
            ).fetchall()
        )
    return {"items": rows, "count": len(rows)}


@app.get("/api/positions/live")
async def api_positions_live():
    with get_conn() as conn:
        cfg = load_config(conn)
        rows = rows_to_dicts(
            conn.execute(
                "SELECT * FROM trade_ledger WHERE status = 'OPEN' ORDER BY id DESC"
            ).fetchall()
        )
    client = okx_client_from_config(cfg)

    async def enrich(pos: dict) -> dict:
        market = await client.get_market_bundle(pos["symbol"])
        last = market.get("last_price")
        market_stale = False
        if last in (None, 0) or market.get("degraded"):
            mark = pos.get("entry_price")
            # 优先用仓位上一次已知标记：若 market 无价则降级
            if last not in (None, 0):
                mark = last
            else:
                mark = pos.get("entry_price")
                market_stale = True
                market = {
                    **market,
                    "last_price": mark,
                    "degraded": True,
                    "message": "行情暂未更新",
                }
        else:
            mark = last
        unreal = attach_unrealized_cny(
            compute_unrealized(
                pos["direction"],
                pos["entry_price"],
                mark,
                pos.get("contracts_sz") or 0,
                pos.get("ct_val") or 0,
                cfg["fee_rate_roundtrip"],
                pos.get("actual_risk_usdt") or 0,
            ),
            cfg["usd_cny_rate"],
        )
        bars = bars_since(pos["created_at"])
        lights = rule_lights(pos, mark, bars, unreal["unrealized_net_r"])
        return {
            **pos,
            "market": market,
            **unreal,
            "bars_15m": bars,
            "rule_lights": lights,
            "market_stale": market_stale or bool(market.get("degraded")),
            "market_note": market.get("message") or ("行情暂未更新" if market_stale else ""),
        }

    result = list(await asyncio.gather(*[enrich(p) for p in rows])) if rows else []
    return {"items": result, "count": len(result)}


@app.post("/api/trades/{trade_id}/move-sl")
async def api_move_sl(trade_id: int, body: MoveSlBody):
    with get_conn() as conn:
        cfg = load_config(conn)
        trade = row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )
        if not trade:
            raise cn_http(404, "台账记录不存在")
        if trade["status"] != "OPEN":
            raise cn_http(400, "仅持仓中的订单可以移动止损")
        try:
            validate_move_sl(trade["direction"], trade["current_sl_price"], body.new_sl_price)
        except ValueError as exc:
            raise cn_http(400, str(exc)) from exc

        mode = cfg.get("okx_mode") or "READ_ONLY"
        if mode in ("DEMO", "LIVE") and trade.get("okx_algo_id"):
            client = okx_client_from_config(cfg)
            try:
                await client.amend_algo_sl(
                    symbol=trade["symbol"],
                    algo_id=trade["okx_algo_id"],
                    new_sl_price=body.new_sl_price,
                    live_confirm_symbol=body.live_confirm_symbol,
                )
            except OkxClientError as exc:
                raise cn_http(exc.status_code, exc.message) from exc

        conn.execute(
            "UPDATE trade_ledger SET current_sl_price = ? WHERE id = ?",
            (body.new_sl_price, trade_id),
        )
        return row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )


@app.post("/api/trades/{trade_id}/partial-close")
async def api_partial_close(trade_id: int, body: PartialCloseBody):
    with get_conn() as conn:
        cfg = load_config(conn)
        trade = row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )
        if not trade:
            raise cn_http(404, "台账记录不存在")
        if trade["status"] != "OPEN":
            raise cn_http(400, "仅持仓中的订单可以部分平仓")

        contracts = float(trade.get("contracts_sz") or 0)
        main_sz = float(trade.get("main_contracts_sz") or 0)
        runner_sz = float(trade.get("runner_contracts_sz") or 0)
        mode = cfg.get("okx_mode") or "READ_ONLY"

        if body.mode == "MAIN_TP":
            close_sz = main_sz if main_sz > 0 else contracts
            new_contracts = max(0.0, contracts - close_sz)
            new_main = 0.0
            new_runner = runner_sz if runner_sz <= new_contracts else new_contracts
            new_sl = float(trade.get("runner_breakeven_price") or trade["entry_price"])
            main_tp_done = 1
            # move SL to breakeven
            try:
                # allow equal-or-better; if already beyond BE, keep current if tighter
                validate_move_sl(trade["direction"], trade["current_sl_price"], new_sl)
            except ValueError:
                # if new_sl would expand, keep current
                new_sl = float(trade["current_sl_price"])
        else:
            close_sz = max(1.0, contracts // 2) if contracts >= 2 else contracts
            # use half of contracts floored
            close_sz = float(int(contracts // 2)) if contracts >= 2 else contracts
            new_contracts = contracts - close_sz
            new_main = min(float(trade.get("main_contracts_sz") or 0), new_contracts)
            new_runner = new_contracts - new_main
            new_sl = float(trade["current_sl_price"])
            main_tp_done = int(trade.get("main_tp_done") or 0)

        if mode in ("DEMO", "LIVE") and close_sz > 0:
            client = okx_client_from_config(cfg)
            try:
                await client.partial_close(
                    symbol=trade["symbol"],
                    direction=trade["direction"],
                    contracts_sz=close_sz,
                    live_confirm_symbol=body.live_confirm_symbol,
                )
            except OkxClientError as exc:
                raise cn_http(exc.status_code, exc.message) from exc

        if new_contracts <= 0:
            # fully closed via partial
            exit_price = body.exit_price if body.exit_price is not None else trade["entry_price"]
            conn.execute(
                """
                UPDATE trade_ledger SET
                    status = 'CLOSED', closed_at = ?, exit_price = ?,
                    exit_trigger = ?, contracts_sz = 0, main_contracts_sz = 0,
                    runner_contracts_sz = 0, main_tp_done = 1,
                    current_sl_price = ?
                WHERE id = ?
                """,
                (
                    now_iso(),
                    exit_price,
                    "TP_FRONT_RUN" if body.mode == "MAIN_TP" else "BREAKEVEN_RUNNER",
                    new_sl,
                    trade_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE trade_ledger SET
                    contracts_sz = ?, main_contracts_sz = ?, runner_contracts_sz = ?,
                    current_sl_price = ?, main_tp_done = ?,
                    coin_qty = ?, notional_usdt = ?, notional_cny = ?
                WHERE id = ?
                """,
                (
                    new_contracts,
                    new_main,
                    new_runner,
                    new_sl,
                    main_tp_done,
                    new_contracts * float(trade.get("ct_val") or 0),
                    new_contracts * float(trade.get("ct_val") or 0) * float(trade["entry_price"]),
                    new_contracts
                    * float(trade.get("ct_val") or 0)
                    * float(trade["entry_price"])
                    * float(cfg["usd_cny_rate"]),
                    trade_id,
                ),
            )
        return row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )


@app.post("/api/trades/{trade_id}/close")
async def api_close_trade(trade_id: int, body: CloseBody):
    with get_conn() as conn:
        cfg = load_config(conn)
        trade = row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )
        if not trade:
            raise cn_http(404, "台账记录不存在")
        if trade["status"] != "OPEN":
            raise cn_http(400, "该笔交易已平仓")
        if body.exit_trigger not in EXIT_TRIGGERS:
            raise cn_http(400, "离场触发不在 7 种标准枚举内")

        mode = cfg.get("okx_mode") or "READ_ONLY"
        if mode in ("DEMO", "LIVE"):
            client = okx_client_from_config(cfg)
            try:
                await client.close_position(
                    symbol=trade["symbol"],
                    direction=trade["direction"],
                    contracts_sz=float(trade.get("contracts_sz") or 0),
                    live_confirm_symbol=body.live_confirm_symbol,
                )
            except OkxClientError as exc:
                raise cn_http(exc.status_code, exc.message) from exc

        # estimate pnl if not provided
        if body.realized_pnl_usdt is None or body.realized_net_r is None:
            unreal = compute_unrealized(
                trade["direction"],
                trade["entry_price"],
                body.exit_price,
                trade.get("contracts_sz") or 0,
                trade.get("ct_val") or 0,
                cfg["fee_rate_roundtrip"],
                trade.get("actual_risk_usdt") or 0,
            )
            pnl = body.realized_pnl_usdt
            if pnl is None:
                pnl = unreal["unrealized_pnl_usdt"]
            net_r = body.realized_net_r
            if net_r is None:
                net_r = unreal["unrealized_net_r"]
        else:
            pnl = body.realized_pnl_usdt
            net_r = body.realized_net_r

        conn.execute(
            """
            UPDATE trade_ledger SET
                status = 'CLOSED', closed_at = ?, exit_price = ?, exit_trigger = ?,
                realized_pnl_usdt = ?, realized_net_r = ?, mfe_r = ?, mae_r = ?,
                review_note = COALESCE(?, review_note)
            WHERE id = ?
            """,
            (
                now_iso(),
                body.exit_price,
                body.exit_trigger,
                pnl,
                net_r,
                body.mfe_r,
                body.mae_r,
                body.review_note,
                trade_id,
            ),
        )
        return row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )


@app.put("/api/trades/{trade_id}")
def api_update_trade(trade_id: int, body: TradeUpdate):
    payload = body.model_dump(exclude_unset=True)
    if not payload:
        raise cn_http(400, "没有可更新字段")
    with get_conn() as conn:
        trade = row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )
        if not trade:
            raise cn_http(404, "台账记录不存在")
        try:
            forbid_wash_compliance(trade["compliance_status"], payload.get("compliance_status"))
        except ValueError as exc:
            raise cn_http(400, str(exc)) from exc
        # only allow non-wash fields
        allowed = {"review_note", "mfe_r", "mae_r", "compliance_status", "violation_reason"}
        bad = set(payload) - allowed
        if bad:
            raise cn_http(400, "仅允许编辑复盘备注等非洗白字段")
        if trade["compliance_status"] == "VIOLATION":
            payload.pop("compliance_status", None)
        sets = ", ".join(f"{k} = ?" for k in payload.keys())
        conn.execute(
            f"UPDATE trade_ledger SET {sets} WHERE id = ?",
            [*payload.values(), trade_id],
        )
        return row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )


@app.delete("/api/trades/{trade_id}")
def api_delete_trade(trade_id: int):
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM trade_ledger WHERE id = ?", (trade_id,))
        if cur.rowcount == 0:
            raise cn_http(404, "台账记录不存在")
    return {"ok": True}


@app.get("/api/audit/sync-equity")
async def api_audit_sync_equity():
    with get_conn() as conn:
        cfg = load_config(conn)
        client = okx_client_from_config(cfg)
        try:
            result = await sync_equity_from_okx(client, conn)
        except OkxClientError as exc:
            raise cn_http(exc.status_code, exc.message) from exc
        cfg2 = load_config(conn)
    result["config"] = cfg2
    return result


@app.get("/api/audit/positions")
async def api_audit_positions():
    with get_conn() as conn:
        cfg = load_config(conn)
        opens = rows_to_dicts(
            conn.execute(
                "SELECT * FROM trade_ledger WHERE status = 'OPEN' ORDER BY id DESC"
            ).fetchall()
        )
    client = okx_client_from_config(cfg)
    try:
        return await audit_exchange_positions(client, opens)
    except OkxClientError as exc:
        raise cn_http(exc.status_code, exc.message) from exc


@app.post("/api/audit/import-rogue")
async def api_audit_import_rogue(body: RogueImportBody):
    with get_conn() as conn:
        cfg = load_config(conn)
        payload = body.model_dump()
        if not payload.get("ct_val"):
            spec = SYMBOL_SPECS.get(payload["symbol"])
            if spec:
                payload["ct_val"] = float(spec["ctVal"])
        try:
            trade = import_rogue_trade(conn, payload, cfg)
        except ValueError as exc:
            raise cn_http(400, str(exc)) from exc
    return {"ok": True, "message": "野单已按违规单录入台账", "trade": trade}


@app.post("/api/trades/{trade_id}/sync-okx-close")
async def api_sync_okx_close(trade_id: int, body: SyncOkxCloseBody):
    with get_conn() as conn:
        cfg = load_config(conn)
        trade = row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )
        if not trade:
            raise cn_http(404, "台账记录不存在")
        client = okx_client_from_config(cfg)
        try:
            fill = await fetch_close_fill_for_trade(client, trade)
        except OkxClientError as exc:
            raise cn_http(exc.status_code, exc.message) from exc

        if not body.apply:
            return {"ok": True, "preview": True, **fill}

        exit_price = fill.get("exit_price")
        pnl = fill.get("realized_pnl_usdt")
        if exit_price is None:
            raise cn_http(400, "OKX 历史仓位未返回可用平仓均价")
        risk = float(trade.get("actual_risk_usdt") or 0)
        if pnl is None:
            unreal = compute_unrealized(
                trade["direction"],
                trade["entry_price"],
                exit_price,
                trade.get("contracts_sz") or 0,
                trade.get("ct_val") or 0,
                cfg["fee_rate_roundtrip"],
                risk,
            )
            pnl = unreal["unrealized_pnl_usdt"]
        net_r = (float(pnl) / risk) if risk > 0 else 0.0
        trigger = body.exit_trigger or "TP_FRONT_RUN"
        if trade["status"] == "OPEN":
            conn.execute(
                """
                UPDATE trade_ledger SET
                    status = 'CLOSED', closed_at = ?, exit_price = ?, exit_trigger = ?,
                    realized_pnl_usdt = ?, realized_net_r = ?,
                    okx_pos_id = COALESCE(?, okx_pos_id),
                    review_note = COALESCE(?, review_note)
                WHERE id = ?
                """,
                (
                    now_iso(),
                    exit_price,
                    trigger,
                    pnl,
                    net_r,
                    fill.get("okx_pos_id"),
                    body.review_note,
                    trade_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE trade_ledger SET
                    exit_price = ?, realized_pnl_usdt = ?, realized_net_r = ?,
                    okx_pos_id = COALESCE(?, okx_pos_id),
                    review_note = COALESCE(?, review_note)
                WHERE id = ?
                """,
                (
                    exit_price,
                    pnl,
                    net_r,
                    fill.get("okx_pos_id"),
                    body.review_note,
                    trade_id,
                ),
            )
        updated = row_to_dict(
            conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
        )
    return {"ok": True, "message": "已回填 OKX 真实结单", "fill": fill, "trade": updated}


@app.get("/api/analytics")
def api_analytics():
    with get_conn() as conn:
        rows = rows_to_dicts(
            conn.execute("SELECT * FROM trade_ledger ORDER BY id ASC").fetchall()
        )
    return build_analytics(rows)


@app.get("/api/export/csv")
def api_export_csv():
    with get_conn() as conn:
        rows = rows_to_dicts(
            conn.execute("SELECT * FROM trade_ledger ORDER BY id ASC").fetchall()
        )
    content = trades_to_csv(rows)
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="trades_v45.csv"'},
    )


@app.get("/api/export/xlsx")
def api_export_xlsx():
    with get_conn() as conn:
        rows = rows_to_dicts(
            conn.execute("SELECT * FROM trade_ledger ORDER BY id ASC").fetchall()
        )
    content = trades_to_xlsx(rows)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="trades_v45.xlsx"'},
    )


def run():
    import uvicorn

    host = os.getenv("APP_HOST", "127.0.0.1")
    port = int(os.getenv("APP_PORT", "8000"))
    uvicorn.run("main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    run()
