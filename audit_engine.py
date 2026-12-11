"""OKX 只读实盘稽核：校准净值、野单抓捕、强平价与保证金模式检查。

绝不发单、改单或平仓；仅在配置了 API Key 时可触发私有只读接口。
"""

from __future__ import annotations

from typing import Any, Optional

from okx_client import OkxClient, OkxClientError
from risk_engine import NON_STANDARD, now_iso, session_state, today_shanghai


ROGUE_VIOLATION_REASON = "交易所实盘稽核抓捕野单"


def require_credentials(client: OkxClient) -> None:
    if not client.credentials_ready():
        raise OkxClientError(
            "未配置 OKX API 密钥，无法执行只读稽核。请在 .env 中填写 OKX_API_KEY / OKX_SECRET_KEY / OKX_PASSPHRASE 后重试（本系统默认只读，不会自动下单）。",
            400,
        )


async def sync_equity_from_okx(client: OkxClient, conn) -> dict:
    """读取交易所 USDT 净值并写回 account_config.equity_usdt。"""
    require_credentials(client)
    equity = await client.get_usdt_equity()
    before = conn.execute("SELECT equity_usdt FROM account_config WHERE id = 1").fetchone()
    old = float(before["equity_usdt"]) if before else None
    conn.execute(
        "UPDATE account_config SET equity_usdt = ?, updated_at = ? WHERE id = 1",
        (float(equity), now_iso()),
    )
    return {
        "ok": True,
        "message": "已用 OKX 账户 USDT 净值校准本地净值",
        "equity_usdt_before": old,
        "equity_usdt_after": float(equity),
    }


def _pos_side_to_direction(pos_side: str, pos: float) -> Optional[str]:
    side = (pos_side or "").lower()
    if side in ("long", "short"):
        return side.upper()
    # net mode: pos > 0 long, pos < 0 short
    if pos > 0:
        return "LONG"
    if pos < 0:
        return "SHORT"
    return None


def normalize_exchange_position(row: dict) -> Optional[dict]:
    try:
        pos = float(row.get("pos") or 0)
    except (TypeError, ValueError):
        pos = 0.0
    if abs(pos) <= 0:
        return None
    symbol = row.get("instId") or ""
    direction = _pos_side_to_direction(row.get("posSide") or "", pos)
    if not direction or not symbol:
        return None
    mgn_mode = (row.get("mgnMode") or "").lower() or "unknown"
    try:
        avg_px = float(row.get("avgPx") or 0) or None
    except (TypeError, ValueError):
        avg_px = None
    try:
        liq_px = float(row.get("liqPx") or 0) if row.get("liqPx") not in (None, "") else None
    except (TypeError, ValueError):
        liq_px = None
    try:
        mark_px = float(row.get("markPx") or 0) if row.get("markPx") not in (None, "") else None
    except (TypeError, ValueError):
        mark_px = None
    try:
        upl = float(row.get("upl") or 0) if row.get("upl") not in (None, "") else None
    except (TypeError, ValueError):
        upl = None
    return {
        "symbol": symbol,
        "direction": direction,
        "contracts_sz": abs(pos),
        "mgn_mode": mgn_mode,
        "avg_px": avg_px,
        "liq_px": liq_px,
        "mark_px": mark_px,
        "upl": upl,
        "okx_pos_id": str(row.get("posId") or "") or None,
        "lever": row.get("lever"),
        "raw": row,
    }


def match_local_trade(local_opens: list[dict], exchange_pos: dict) -> Optional[dict]:
    pos_id = exchange_pos.get("okx_pos_id")
    if pos_id:
        for t in local_opens:
            if str(t.get("okx_pos_id") or "") == pos_id:
                return t
    for t in local_opens:
        if t.get("symbol") == exchange_pos["symbol"] and t.get("direction") == exchange_pos["direction"]:
            return t
    return None


def liquidation_breach(direction: str, logical_sl: Optional[float], liq_px: Optional[float]) -> bool:
    """强平价是否先于逻辑止损触发。"""
    if logical_sl is None or liq_px is None:
        return False
    if direction == "LONG":
        # 做多：强平应低于止损；若强平价高于止损，则先被强平
        return liq_px > logical_sl
    # 做空：强平应高于止损；若强平价低于止损，则先被强平
    return liq_px < logical_sl


async def audit_exchange_positions(client: OkxClient, local_opens: list[dict]) -> dict:
    require_credentials(client)
    raw_rows = await client.get_swap_positions()
    exchange_positions = []
    for row in raw_rows:
        norm = normalize_exchange_position(row)
        if norm:
            exchange_positions.append(norm)

    matched_local_ids = set()
    alerts = []
    matched = []
    rogues = []

    for ep in exchange_positions:
        local = match_local_trade(local_opens, ep)
        item = {
            **{k: v for k, v in ep.items() if k != "raw"},
            "local_trade_id": local["id"] if local else None,
            "is_rogue": local is None,
            "is_cross_margin": ep["mgn_mode"] == "cross",
            "liquidation_breach": False,
            "alerts": [],
        }
        if ep["mgn_mode"] == "cross":
            item["alerts"].append(
                {
                    "level": "critical",
                    "code": "CROSS_MARGIN",
                    "message": f"{ep['symbol']} {ep['direction']} 为全仓模式，最高级警报：本系统要求逐仓",
                }
            )
            alerts.append(item["alerts"][-1])
        if local:
            matched_local_ids.add(local["id"])
            logical_sl = float(local.get("current_sl_price") or local.get("initial_sl_price") or 0) or None
            breach = liquidation_breach(ep["direction"], logical_sl, ep.get("liq_px"))
            item["liquidation_breach"] = breach
            item["local_sl_price"] = logical_sl
            if breach:
                item["alerts"].append(
                    {
                        "level": "critical",
                        "code": "LIQ_BEFORE_SL",
                        "message": (
                            f"{ep['symbol']} 交易所强平价 {ep.get('liq_px')} 先于本地逻辑止损 "
                            f"{logical_sl} 触发，存在强平风险"
                        ),
                    }
                )
                alerts.append(item["alerts"][-1])
            matched.append(item)
        else:
            item["alerts"].append(
                {
                    "level": "critical",
                    "code": "ROGUE",
                    "message": f"发现计划外野单：{ep['symbol']} {ep['direction']} {ep['contracts_sz']} 张",
                }
            )
            alerts.append(item["alerts"][-1])
            rogues.append(item)

    orphan_local = [t for t in local_opens if t["id"] not in matched_local_ids]
    return {
        "ok": True,
        "message": "只读稽核完成",
        "exchange_count": len(exchange_positions),
        "local_open_count": len(local_opens),
        "matched": matched,
        "rogues": rogues,
        "orphan_local": [
            {
                "id": t["id"],
                "symbol": t["symbol"],
                "direction": t["direction"],
                "contracts_sz": t.get("contracts_sz"),
            }
            for t in orphan_local
        ],
        "alerts": alerts,
        "has_critical": any(a.get("level") == "critical" for a in alerts),
    }


def import_rogue_trade(conn, rogue: dict, cfg: dict) -> dict:
    """将野单一键以 NON_STANDARD + VIOLATION 写入台账。"""
    symbol = rogue.get("symbol")
    direction = rogue.get("direction")
    if not symbol or direction not in ("LONG", "SHORT"):
        raise ValueError("野单缺少有效的标的或方向")
    contracts = float(rogue.get("contracts_sz") or 0)
    if contracts <= 0:
        raise ValueError("野单张数无效")
    entry = float(rogue.get("avg_px") or rogue.get("mark_px") or 0)
    if entry <= 0:
        raise ValueError("野单缺少可用均价，无法导入")
    # 占位止损：按入场价 1% 外侧，仅用于台账风控统计，不代表真实策略
    if direction == "LONG":
        sl = entry * 0.99
        tp = entry * 1.01
    else:
        sl = entry * 1.01
        tp = entry * 0.99
    ct_val = float(rogue.get("ct_val") or 0.01)
    coin = contracts * ct_val
    notional = coin * entry
    rate = float(cfg.get("usd_cny_rate") or 7.2)
    sess = session_state(None, cfg.get("is_dst") or 0)
    now = now_iso()
    cur = conn.execute(
        """
        INSERT INTO trade_ledger (
            created_at, trade_date, execution_mode, status, symbol, direction, setup_type,
            session_tag, entry_price, initial_sl_price, current_sl_price, tp_price,
            leverage, planned_risk_usdt, actual_risk_usdt, coin_qty, contracts_sz, ct_val,
            notional_usdt, notional_cny, max_safe_leverage, net_rr, fee_to_risk_pct,
            main_contracts_sz, runner_contracts_sz, runner_breakeven_price, main_tp_done,
            entry_rationale_summary, compliance_status, violation_reason,
            okx_pos_id, review_note
        ) VALUES (
            ?, ?, ?, 'OPEN', ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?, ?,
            ?, ?, ?, ?, ?,
            ?, ?, ?, 0,
            ?, 'VIOLATION', ?,
            ?, ?
        )
        """,
        (
            now,
            today_shanghai(),
            cfg.get("okx_mode") or "READ_ONLY",
            symbol,
            direction,
            NON_STANDARD,
            sess["session_tag"],
            entry,
            sl,
            sl,
            tp,
            float(rogue.get("lever") or 1) or 1,
            abs(entry - sl) * coin,
            abs(entry - sl) * coin,
            coin,
            contracts,
            ct_val,
            notional,
            notional * rate,
            1.0,
            0.0,
            0.0,
            contracts,
            0.0,
            entry,
            "交易所实盘稽核导入的计划外野单",
            ROGUE_VIOLATION_REASON,
            rogue.get("okx_pos_id"),
            "由只读稽核一键导入，永久标记违规，禁止洗白",
        ),
    )
    trade_id = cur.lastrowid
    row = conn.execute("SELECT * FROM trade_ledger WHERE id = ?", (trade_id,)).fetchone()
    return dict(row)


def dedupe_history_by_pos_id(rows: list[dict]) -> list[dict]:
    """按 posId 去重，保留 uTime/cTime 最新的一条。"""
    best: dict[str, dict] = {}
    no_id: list[dict] = []
    for row in rows:
        pid = str(row.get("posId") or "").strip()
        if not pid:
            no_id.append(row)
            continue
        ts = int(row.get("uTime") or row.get("cTime") or 0)
        prev = best.get(pid)
        prev_ts = int((prev or {}).get("uTime") or (prev or {}).get("cTime") or 0)
        if prev is None or ts >= prev_ts:
            best[pid] = row
    return list(best.values()) + no_id


async def fetch_close_fill_for_trade(client: OkxClient, trade: dict) -> dict:
    """按 okx_pos_id 拉取历史仓位，回填平仓均价与真实净盈亏。"""
    require_credentials(client)
    pos_id = str(trade.get("okx_pos_id") or "").strip()
    rows = await client.get_positions_history(symbol=trade.get("symbol"))
    deduped = dedupe_history_by_pos_id(rows)
    matched = None
    if pos_id:
        for row in deduped:
            if str(row.get("posId") or "") == pos_id:
                matched = row
                break
    if matched is None and trade.get("symbol"):
        # 回退：同标的同方向最近一条已平仓
        direction = trade.get("direction")
        for row in deduped:
            norm_dir = _pos_side_to_direction(row.get("direction") or row.get("posSide") or "", float(row.get("closeTotalPos") or row.get("openMaxPos") or 1))
            if row.get("instId") == trade["symbol"] and (norm_dir == direction or direction is None):
                matched = row
                break
    if matched is None:
        raise OkxClientError("未在 OKX 历史仓位中找到可匹配的结单记录", 404)

    try:
        exit_price = float(matched.get("closeAvgPx") or matched.get("closePx") or 0) or None
    except (TypeError, ValueError):
        exit_price = None
    try:
        # realizedPnl 通常已扣费；优先用它
        realized = float(matched.get("realizedPnl") or matched.get("pnl") or 0)
    except (TypeError, ValueError):
        realized = None
    return {
        "ok": True,
        "okx_pos_id": str(matched.get("posId") or pos_id or "") or None,
        "exit_price": exit_price,
        "realized_pnl_usdt": realized,
        "raw": matched,
        "deduped_count": len(deduped),
        "message": "已按仓位编号去重并匹配到历史结单",
    }
