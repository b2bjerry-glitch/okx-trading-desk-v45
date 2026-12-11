"""Analytics and Chinese CSV/XLSX export for OKX V4.5."""

from __future__ import annotations

import csv
from io import BytesIO, StringIO
from typing import Iterable, Optional

from openpyxl import Workbook

from risk_engine import (
    COMPLIANCE_CN,
    DIRECTION_CN,
    EXIT_TRIGGER_CN,
    MODE_CN,
    SESSION_CN,
    SETUP_CN,
    STATUS_CN,
    normalize_setup,
)


def _f(value) -> Optional[float]:
    if value is None or value == "":
        return None
    return float(value)


def summarize_trades(trades: list) -> dict:
    trade_count = len(trades)
    win_count = 0
    loss_count = 0
    total_pnl = 0.0
    all_rs = []
    compliant = 0
    for trade in trades:
        pnl = _f(trade.get("realized_pnl_usdt"))
        actual_r = _f(trade.get("realized_net_r"))
        if pnl is not None:
            total_pnl += pnl
            if pnl > 0:
                win_count += 1
            elif pnl < 0:
                loss_count += 1
        if actual_r is not None:
            all_rs.append(actual_r)
        if trade.get("compliance_status") == "COMPLIANT":
            compliant += 1
    avg_r = sum(all_rs) / len(all_rs) if all_rs else None
    win_rate = (win_count / trade_count) if trade_count else None
    expectancy = avg_r  # 以平均净 R 作为期望值口径
    return {
        "trade_count": trade_count,
        "win_count": win_count,
        "loss_count": loss_count,
        "win_rate": win_rate,
        "total_pnl_usdt": total_pnl,
        "avg_net_r": avg_r,
        "expectancy_r": expectancy,
        "sum_net_r": sum(all_rs) if all_rs else 0.0,
        "compliant_count": compliant,
        "violation_count": trade_count - compliant,
        "compliance_rate": (compliant / trade_count) if trade_count else None,
        "violation_rate": ((trade_count - compliant) / trade_count) if trade_count else None,
    }


def group_stats(trades: list, key: str) -> list:
    buckets: dict[str, list] = {}
    for trade in trades:
        raw = trade.get(key)
        if key == "setup_type":
            raw = normalize_setup(raw)
        label = "" if raw is None else str(raw)
        buckets.setdefault(label, []).append(trade)
    rows = []
    for bucket_key, items in sorted(buckets.items(), key=lambda x: x[0]):
        summary = summarize_trades(items)
        rows.append({"key": bucket_key, **summary})
    return rows


def keyed_slices(trades: list, key: str, keys: Iterable[str]) -> list:
    index = {str(k): [] for k in keys}
    for trade in trades:
        raw = trade.get(key)
        if key == "setup_type":
            raw = normalize_setup(raw)
        label = "" if raw is None else str(raw)
        if label not in index:
            index[label] = []
        index[label].append(trade)
    rows = []
    for bucket_key in list(keys) + [k for k in index.keys() if k not in set(keys)]:
        summary = summarize_trades(index.get(bucket_key, []))
        rows.append({"key": bucket_key, "label": _label_for(key, bucket_key), **summary})
    return rows


def _label_for(field: str, key: str) -> str:
    if not key:
        return "未记录"
    maps = {
        "setup_type": SETUP_CN,
        "session_tag": SESSION_CN,
        "direction": DIRECTION_CN,
        "exit_trigger": EXIT_TRIGGER_CN,
        "compliance_status": COMPLIANCE_CN,
        "status": STATUS_CN,
        "execution_mode": MODE_CN,
    }
    return maps.get(field, {}).get(key, key)


def equity_curve(closed_trades: list) -> list:
    ordered = sorted(
        closed_trades,
        key=lambda t: (
            t.get("closed_at") or t.get("created_at") or "",
            t.get("id") or 0,
        ),
    )
    curve = []
    cumulative = 0.0
    for trade in ordered:
        r_val = _f(trade.get("realized_net_r")) or 0.0
        cumulative += r_val
        curve.append(
            {
                "trade_id": trade.get("id"),
                "closed_at": trade.get("closed_at"),
                "symbol": trade.get("symbol"),
                "realized_net_r": r_val,
                "cumulative_net_r": cumulative,
            }
        )
    return curve


def build_analytics(all_rows: list) -> dict:
    closed = [t for t in all_rows if t.get("status") == "CLOSED"]
    open_rows = [t for t in all_rows if t.get("status") == "OPEN"]
    overall = summarize_trades(closed)
    by_setup = keyed_slices(
        closed,
        "setup_type",
        (
            "SETUP_A_PULLBACK",
            "SETUP_B1_WITH_BIAS",
            "SETUP_B2_COUNTER_BIAS",
            "NON_STANDARD",
            "SETUP_B_FAKEOUT",
        ),
    )
    b1 = next((row for row in by_setup if row["key"] == "SETUP_B1_WITH_BIAS"), summarize_trades([]))
    b2 = next((row for row in by_setup if row["key"] == "SETUP_B2_COUNTER_BIAS"), summarize_trades([]))

    with_clx = [t for t in closed if int(t.get("clx_bonus") or 0) == 1]
    without_clx = [t for t in closed if int(t.get("clx_bonus") or 0) != 1]

    progress_n = min(len(closed), 50)
    return {
        "progress_50": {
            "closed_count": len(closed),
            "target": 50,
            "remaining": max(0, 50 - len(closed)),
            "progress_ratio": progress_n / 50.0,
        },
        "total_trades": len(all_rows),
        "open_count": len(open_rows),
        "closed_count": len(closed),
        "overall": overall,
        "compliance_rate": overall.get("compliance_rate"),
        "violation_rate": overall.get("violation_rate"),
        "win_rate": overall.get("win_rate"),
        "avg_net_r": overall.get("avg_net_r"),
        "expectancy_r": overall.get("expectancy_r"),
        "b1_vs_b2": {
            "B1": b1,
            "B2": b2,
        },
        "clx_compare": {
            "with_clx": summarize_trades(with_clx),
            "without_clx": summarize_trades(without_clx),
        },
        "by_setup": by_setup,
        "by_session": keyed_slices(
            closed, "session_tag", ("EU_US", "ASIA", "LOW_LIQ", "TRANSITION")
        ),
        "by_direction": keyed_slices(closed, "direction", ("LONG", "SHORT")),
        "by_exit_trigger": keyed_slices(
            closed,
            "exit_trigger",
            (
                "TP_FRONT_RUN",
                "TRAILING_MAJOR_HL_LH",
                "TIME_STOP_6_8_BARS",
                "VOLUME_FALSIFICATION",
                "HARD_STOP_LOSS",
                "BREAKEVEN_RUNNER",
                "EMOTIONAL_MANUAL",
            ),
        ),
        "equity_curve": equity_curve(closed),
    }


EXPORT_HEADERS = [
    ("id", "编号"),
    ("created_at", "开仓时间"),
    ("closed_at", "平仓时间"),
    ("trade_date", "交易日"),
    ("execution_mode", "执行模式"),
    ("status", "状态"),
    ("symbol", "标的"),
    ("direction", "方向"),
    ("setup_type", "剧本"),
    ("session_tag", "时段"),
    ("entry_price", "入场价"),
    ("initial_sl_price", "初始止损"),
    ("current_sl_price", "当前止损"),
    ("tp_price", "止盈价"),
    ("leverage", "建议杠杆"),
    ("planned_risk_usdt", "计划风险USDT"),
    ("actual_risk_usdt", "实际风险USDT"),
    ("contracts_sz", "合约张数"),
    ("coin_qty", "折合币数"),
    ("notional_usdt", "名义价值USDT"),
    ("notional_cny", "名义价值人民币"),
    ("max_safe_leverage", "最大安全杠杆"),
    ("net_rr", "净盈亏比"),
    ("fee_to_risk_pct", "磨损占1R比例"),
    ("main_contracts_sz", "主线张数"),
    ("runner_contracts_sz", "支线张数"),
    ("runner_breakeven_price", "支线保本价"),
    ("clx_bonus", "CLX加分"),
    ("compliance_status", "合规状态"),
    ("violation_reason", "违规原因"),
    ("entry_rationale_summary", "开单理由摘要"),
    ("exit_price", "平仓价"),
    ("exit_trigger", "离场触发"),
    ("realized_pnl_usdt", "已实现盈亏USDT"),
    ("realized_net_r", "已实现净R"),
    ("mfe_r", "MFE_R"),
    ("mae_r", "MAE_R"),
    ("review_note", "复盘备注"),
]


def _cell_cn(field: str, value) -> str:
    if value is None:
        return ""
    if field == "clx_bonus":
        return "是" if int(value or 0) == 1 else "否"
    if field == "setup_type":
        return SETUP_CN.get(normalize_setup(str(value)), str(value))
    if field == "session_tag":
        return SESSION_CN.get(str(value), str(value))
    if field == "direction":
        return DIRECTION_CN.get(str(value), str(value))
    if field == "compliance_status":
        return COMPLIANCE_CN.get(str(value), str(value))
    if field == "status":
        return STATUS_CN.get(str(value), str(value))
    if field == "execution_mode":
        return MODE_CN.get(str(value), str(value))
    if field == "exit_trigger":
        if not value:
            return "未记录"
        return EXIT_TRIGGER_CN.get(str(value), str(value))
    return value


def trades_to_csv(rows: list) -> bytes:
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow([cn for _, cn in EXPORT_HEADERS])
    for row in rows:
        writer.writerow([_cell_cn(field, row.get(field)) for field, _ in EXPORT_HEADERS])
    # UTF-8-SIG for Excel
    return buffer.getvalue().encode("utf-8-sig")


def trades_to_xlsx(rows: list) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "交易台账"
    ws.append([cn for _, cn in EXPORT_HEADERS])
    for row in rows:
        ws.append([_cell_cn(field, row.get(field)) for field, _ in EXPORT_HEADERS])
    bio = BytesIO()
    wb.save(bio)
    return bio.getvalue()
