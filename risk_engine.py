"""Pure risk / session / sizing helpers for OKX V4.5."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, getcontext
from typing import Any, Optional
from zoneinfo import ZoneInfo

getcontext().prec = 50

SHANGHAI = ZoneInfo("Asia/Shanghai")
LIQUIDATION_BUFFER = Decimal("0.003")
SUGGESTED_LEVERAGE_CAP = Decimal("10")

SYMBOL_SPECS = {
    "BTC-USDT-SWAP": {
        "ctVal": Decimal("0.01"),
        "lotSz": Decimal("1"),
        "minSz": Decimal("1"),
        "tickSz": Decimal("0.1"),
    },
    "ETH-USDT-SWAP": {
        "ctVal": Decimal("0.1"),
        "lotSz": Decimal("1"),
        "minSz": Decimal("1"),
        "tickSz": Decimal("0.01"),
    },
    "SOL-USDT-SWAP": {
        "ctVal": Decimal("1"),
        "lotSz": Decimal("1"),
        "minSz": Decimal("1"),
        "tickSz": Decimal("0.01"),
    },
}

SETUP_A = "SETUP_A_PULLBACK"
SETUP_B1 = "SETUP_B1_WITH_BIAS"
SETUP_B2 = "SETUP_B2_COUNTER_BIAS"
SETUP_B_FAKEOUT = "SETUP_B_FAKEOUT"
NON_STANDARD = "NON_STANDARD"
OTHER = "OTHER"

EXIT_TRIGGERS = (
    "TP_FRONT_RUN",
    "TRAILING_MAJOR_HL_LH",
    "HARD_STOP_LOSS",
    "TIME_STOP_6_8_BARS",
    "VOLUME_FALSIFICATION",
    "MACRO_EVENT_HEDGE",
    "EMOTIONAL_MANUAL",
)

# BREAKEVEN_RUNNER 仍用于部分平仓内部记账，不出现在结单七选一里
EXIT_TRIGGER_CN = {
    "TP_FRONT_RUN": "目标止盈",
    "TRAILING_MAJOR_HL_LH": "移动止损",
    "HARD_STOP_LOSS": "硬止损触发",
    "TIME_STOP_6_8_BARS": "时间止损",
    "VOLUME_FALSIFICATION": "反向放量吞没证伪",
    "MACRO_EVENT_HEDGE": "宏观事件避险",
    "EMOTIONAL_MANUAL": "情绪违规平仓",
    "BREAKEVEN_RUNNER": "支线保本",
}

SETUP_CN = {
    SETUP_A: "剧本A 回调续势",
    SETUP_B1: "剧本B1 顺偏向假突破",
    SETUP_B2: "剧本B2 逆偏向假突破",
    SETUP_B_FAKEOUT: "剧本B 假突破(旧)",
    NON_STANDARD: "非标准",
    OTHER: "其他",
}

SESSION_CN = {
    "EU_US": "欧美主攻",
    "ASIA": "亚盘观察",
    "LOW_LIQ": "低流动性",
    "TRANSITION": "过渡时段",
}

DIRECTION_CN = {"LONG": "做多", "SHORT": "做空"}
COMPLIANCE_CN = {"COMPLIANT": "合规", "VIOLATION": "违规"}
STATUS_CN = {"OPEN": "持仓中", "CLOSED": "已平仓"}
MODE_CN = {"READ_ONLY": "只读", "DEMO": "模拟盘", "LIVE": "实盘"}
H4_CYCLE_CN = {
    "STRONG_TREND": "单边强突破",
    "NARROW_CHANNEL": "窄通道",
    "WIDE_CHANNEL": "宽通道",
    "TRADING_RANGE": "震荡区间",
}
H4_BIAS_CN = {"BULL": "偏多", "BEAR": "偏空", "NEUTRAL": "中性"}


def D(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None:
        raise ValueError("数值不能为空")
    return Decimal(str(value))


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI)


def now_iso() -> str:
    return now_shanghai().isoformat(timespec="seconds")


def today_shanghai() -> str:
    return now_shanghai().date().isoformat()


def to_shanghai(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=SHANGHAI)
    return dt.astimezone(SHANGHAI)


def parse_shanghai_time(value: Optional[str]) -> Optional[datetime]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=SHANGHAI)
        except ValueError:
            return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return to_shanghai(parsed)


def shanghai_calendar_date(value: Optional[str]) -> Optional[str]:
    moment = parse_shanghai_time(value)
    if moment is None and value:
        text = str(value).strip()
        if len(text) >= 10:
            return text[:10]
    return moment.date().isoformat() if moment else None


def normalize_setup(setup_type: Optional[str]) -> str:
    if not setup_type:
        return NON_STANDARD
    if setup_type == OTHER:
        return NON_STANDARD
    return setup_type


def session_state(now: Optional[datetime] = None, is_dst: int | bool = 0) -> dict:
    """Return liquidity session tag for Asia/Shanghai clock."""
    current = to_shanghai(now or now_shanghai())
    dst = bool(int(is_dst))
    weekday = current.weekday()  # Mon=0 ... Sun=6
    minutes = current.hour * 60 + current.minute

    # Weekend low-liquidity window: Sat 08:00 through Sun 20:00
    weekend_low = (weekday == 5 and minutes >= 8 * 60) or (weekday == 6 and minutes < 20 * 60)
    if weekend_low:
        return {
            "session_tag": "LOW_LIQ",
            "session_label": SESSION_CN["LOW_LIQ"],
            "session_detail": "周末低流动性窗口",
        }

    # Overnight deep low-liq: 02:30/01:30 - 08:00 weekdays and similar gaps
    us_end = (2 * 60 + 30) if not dst else (1 * 60 + 30)
    us_start = (21 * 60 + 30) if not dst else (20 * 60 + 30)

    # EU session weekdays 15:00-18:00
    if weekday <= 4 and 15 * 60 <= minutes < 18 * 60:
        return {
            "session_tag": "EU_US",
            "session_label": SESSION_CN["EU_US"],
            "session_detail": "欧盘主攻",
        }

    # US evening weekdays
    if weekday <= 4 and minutes >= us_start:
        return {
            "session_tag": "EU_US",
            "session_label": SESSION_CN["EU_US"],
            "session_detail": "美盘主攻",
        }

    # US tail into next calendar morning (Tue-Sat before us_end)
    if weekday in (1, 2, 3, 4, 5) and minutes < us_end:
        return {
            "session_tag": "EU_US",
            "session_label": SESSION_CN["EU_US"],
            "session_detail": "美盘主攻",
        }

    # Asia observation weekdays 08:00-11:00
    if weekday <= 4 and 8 * 60 <= minutes < 11 * 60:
        return {
            "session_tag": "ASIA",
            "session_label": SESSION_CN["ASIA"],
            "session_detail": "亚盘观察",
        }

    # Explicit deep overnight low liquidity after US close until Asia open
    if weekday <= 4 and us_end <= minutes < 8 * 60:
        return {
            "session_tag": "LOW_LIQ",
            "session_label": SESSION_CN["LOW_LIQ"],
            "session_detail": "凌晨低流动性窗口",
        }

    # Monday early morning before Asia (after Sunday night) is transition/low
    if weekday == 0 and minutes < 8 * 60:
        return {
            "session_tag": "LOW_LIQ",
            "session_label": SESSION_CN["LOW_LIQ"],
            "session_detail": "周一凌晨低流动性窗口",
        }

    return {
        "session_tag": "TRANSITION",
        "session_label": SESSION_CN["TRANSITION"],
        "session_detail": "常规过渡时段",
    }


def daily_breaker_state(
    closed_trades: list,
    equity_usdt: Any,
    daily_loss_limit_pct: Any,
    trade_date: Optional[str] = None,
) -> dict:
    day = trade_date or today_shanghai()
    equity = D(equity_usdt)
    limit_pct = D(daily_loss_limit_pct)
    limit_usdt = equity * limit_pct
    loss_usdt = Decimal("0")
    closed_today = 0
    pnl_today = Decimal("0")
    net_r_today = Decimal("0")
    for trade in closed_trades:
        if shanghai_calendar_date(trade.get("closed_at") or trade.get("trade_date")) != day:
            continue
        closed_today += 1
        pnl = trade.get("realized_pnl_usdt")
        if pnl is None:
            pnl = trade.get("actual_pnl_usdt")
        if pnl is not None:
            pnl_d = D(pnl)
            pnl_today += pnl_d
            if pnl_d < 0:
                loss_usdt += abs(pnl_d)
        r_val = trade.get("realized_net_r")
        if r_val is None:
            r_val = trade.get("actual_r")
        if r_val is not None:
            net_r_today += D(r_val)
    triggered = limit_usdt > 0 and loss_usdt >= limit_usdt
    return {
        "trade_date": day,
        "closed_today": closed_today,
        "realized_pnl_usdt": float(pnl_today),
        "realized_net_r": float(net_r_today),
        "daily_loss_usdt": float(loss_usdt),
        "daily_loss_limit_usdt": float(limit_usdt),
        "daily_breaker": triggered,
        "daily_breaker_reason": (
            f"当日已实现亏损 {float(loss_usdt):.2f} USDT 已达到日熔断额度 {float(limit_usdt):.2f} USDT"
            if triggered
            else ""
        ),
    }


def violation_lockout_state(rows: list, now: Optional[datetime] = None) -> dict:
    """rows should be the latest ledger rows ordered newest-first (limit 2)."""
    current = to_shanghai(now or now_shanghai())
    if len(rows) < 2 or any(row.get("compliance_status") != "VIOLATION" for row in rows[:2]):
        return {
            "violation_lockout": False,
            "lockout_until": None,
            "lockout_remaining_minutes": 0,
            "lockout_reason": "",
        }
    moments = []
    for row in rows[:2]:
        moment = parse_shanghai_time(row.get("closed_at")) or parse_shanghai_time(row.get("created_at"))
        if moment is not None:
            moments.append(moment)
    if not moments:
        return {
            "violation_lockout": False,
            "lockout_until": None,
            "lockout_remaining_minutes": 0,
            "lockout_reason": "",
        }
    latest = max(moments)
    if current - latest >= timedelta(hours=24):
        return {
            "violation_lockout": False,
            "lockout_until": None,
            "lockout_remaining_minutes": 0,
            "lockout_reason": "",
        }
    until = latest + timedelta(hours=24)
    remaining = (until - current).total_seconds() / 60.0
    return {
        "violation_lockout": True,
        "lockout_until": until.isoformat(timespec="seconds"),
        "lockout_remaining_minutes": float(remaining),
        "lockout_reason": f"最近连续 2 笔违规，停盘至 {until.isoformat(timespec='minutes')}（上海时间）",
    }


def resolve_instrument_spec(symbol: str, live_spec: Optional[dict] = None) -> dict:
    base = dict(SYMBOL_SPECS.get(symbol, SYMBOL_SPECS["BTC-USDT-SWAP"]))
    if live_spec:
        for key in ("ctVal", "lotSz", "minSz", "tickSz"):
            if live_spec.get(key) is not None:
                base[key] = D(live_spec[key])
    return base


def planned_risk_usdt(
    equity_usdt: Any,
    risk_mode: str,
    risk_pct: Any,
    risk_fixed_usdt: Any,
    risk_value: Optional[Any] = None,
) -> Decimal:
    mode = (risk_mode or "PERCENT").upper()
    if risk_value is not None:
        value = D(risk_value)
        if mode == "FIXED_USDT":
            return value
        return D(equity_usdt) * value
    if mode == "FIXED_USDT":
        return D(risk_fixed_usdt)
    return D(equity_usdt) * D(risk_pct)


def _floor_to_lot(raw: Decimal, lot_sz: Decimal) -> Decimal:
    if lot_sz <= 0:
        return Decimal("0")
    lots = (raw / lot_sz).to_integral_value(rounding=ROUND_DOWN)
    return lots * lot_sz


def _quantize_price(price: Decimal, tick: Decimal) -> float:
    if tick <= 0:
        return float(price)
    steps = (price / tick).to_integral_value(rounding=ROUND_HALF_UP)
    return float(steps * tick)


@dataclass
class SizingResult:
    ok: bool
    message: str
    symbol: str
    direction: str
    setup_type: str
    entry_price: float
    sl_price: float
    tp_price: float
    planned_risk_usdt: float
    actual_risk_usdt: float
    contracts_sz: float
    coin_qty: float
    ct_val: float
    lot_sz: float
    min_sz: float
    tick_sz: float
    notional_usdt: float
    notional_cny: float
    stop_distance: float
    stop_distance_pct: float
    fee_roundtrip_usdt: float
    fee_to_risk_pct: float
    fee_warning: str
    max_safe_leverage: float
    suggested_leverage: float
    estimated_margin_usdt: float
    net_rr: float
    rr_threshold: float
    rr_ok: bool
    compliance_forced_violation: bool
    main_contracts_sz: float
    runner_contracts_sz: float
    runner_breakeven_price: float
    target_1r: float
    target_1_5r: float
    target_2r: float
    target_3r: float
    main_ratio: float

    def to_dict(self) -> dict:
        return asdict(self)


def rr_threshold_for(setup_type: str, strong_trend_relax_rr: bool = False) -> Decimal:
    setup = normalize_setup(setup_type)
    if setup == SETUP_A:
        return Decimal("1.0") if strong_trend_relax_rr else Decimal("1.5")
    if setup == SETUP_B1:
        return Decimal("2.0")
    if setup in (SETUP_B2, SETUP_B_FAKEOUT):
        return Decimal("1.5")
    return Decimal("0")


def compute_position_size(
    *,
    symbol: str,
    direction: str,
    setup_type: str,
    entry_price: Any,
    sl_price: Any,
    tp_price: Any,
    equity_usdt: Any,
    usd_cny_rate: Any,
    risk_mode: str = "PERCENT",
    risk_pct: Any = "0.005",
    risk_fixed_usdt: Any = "50",
    risk_value: Optional[Any] = None,
    fee_rate_roundtrip: Any = "0.001",
    default_mmr: Any = "0.005",
    main_ratio: Any = "0.75",
    strong_trend_relax_rr: bool = False,
    live_spec: Optional[dict] = None,
) -> SizingResult:
    direction = direction.upper()
    setup = normalize_setup(setup_type)
    entry = D(entry_price)
    sl = D(sl_price)
    tp = D(tp_price)
    fee_rate = D(fee_rate_roundtrip)
    mmr = D(default_mmr)
    ratio = D(main_ratio)
    cny = D(usd_cny_rate)
    spec = resolve_instrument_spec(symbol, live_spec)
    ct_val = D(spec["ctVal"])
    lot_sz = D(spec["lotSz"])
    min_sz = D(spec["minSz"])
    tick_sz = D(spec["tickSz"])

    if entry <= 0 or sl <= 0 or tp <= 0:
        raise ValueError("价格必须大于 0")
    if direction == "LONG":
        if not (sl < entry < tp):
            raise ValueError("做多要求 止损 < 入场 < 止盈")
    elif direction == "SHORT":
        if not (tp < entry < sl):
            raise ValueError("做空要求 止盈 < 入场 < 止损")
    else:
        raise ValueError("方向仅支持 LONG 或 SHORT")

    stop_distance = abs(entry - sl)
    if stop_distance <= 0:
        raise ValueError("止损距离不能为 0")

    planned = planned_risk_usdt(equity_usdt, risk_mode, risk_pct, risk_fixed_usdt, risk_value)
    if planned <= 0:
        raise ValueError("计划风险额必须大于 0")

    # Per-contract risk including round-trip fee on notional of one contract.
    fee_per_contract = entry * ct_val * fee_rate
    risk_per_contract = stop_distance * ct_val + fee_per_contract
    if risk_per_contract <= 0:
        raise ValueError("单张风险计算异常")

    raw_contracts = planned / risk_per_contract
    contracts = _floor_to_lot(raw_contracts, lot_sz)

    message = ""
    ok = True
    if contracts < min_sz:
        ok = False
        contracts = Decimal("0")
        message = (
            f"按计划风险 {float(planned):.4f} USDT 计算后不足最小张数 {float(min_sz)}，"
            "请放大风险额或收窄止损距离"
        )

    coin_qty = contracts * ct_val
    notional = coin_qty * entry
    actual_risk = contracts * risk_per_contract
    fee_roundtrip = notional * fee_rate
    fee_to_risk = (fee_roundtrip / actual_risk * Decimal("100")) if actual_risk > 0 else Decimal("0")
    fee_warning = ""
    if actual_risk > 0 and fee_to_risk > Decimal("15"):
        fee_warning = "双边磨损占 1R 超过 15%，止损过窄，请谨慎"

    # Net RR after round-trip fee on the move to TP.
    reward_per_contract = abs(tp - entry) * ct_val - fee_per_contract
    if actual_risk > 0 and contracts > 0:
        net_rr = (contracts * reward_per_contract) / actual_risk
    else:
        net_rr = Decimal("0")

    threshold = rr_threshold_for(setup, strong_trend_relax_rr)
    forced_violation = setup in (NON_STANDARD, OTHER, SETUP_B_FAKEOUT) and setup != SETUP_B_FAKEOUT
    # NON_STANDARD/OTHER force violation; SETUP_B_FAKEOUT treated like B2 for RR but mark legacy
    if setup in (NON_STANDARD, OTHER):
        forced_violation = True
        rr_ok = True  # allow calc, force violation flag elsewhere
    else:
        forced_violation = False
        rr_ok = net_rr >= threshold if threshold > 0 else True

    # Max safe isolated leverage: liquidation strictly beyond SL with MMR buffer.
    d = stop_distance / entry
    denom = d + mmr + LIQUIDATION_BUFFER
    if denom <= 0:
        max_safe = Decimal("0")
    else:
        max_safe = (Decimal("1") / denom).to_integral_value(rounding=ROUND_DOWN)
    suggested = min(max_safe, SUGGESTED_LEVERAGE_CAP)
    if suggested < 1 and max_safe >= 1:
        suggested = Decimal("1")
    margin = (notional / suggested) if suggested > 0 else Decimal("0")

    # Split contracts
    if setup == SETUP_B2 or setup == SETUP_B_FAKEOUT:
        main_contracts = contracts
        runner_contracts = Decimal("0")
        runner_be = Decimal("0")
        used_ratio = Decimal("1")
    else:
        used_ratio = ratio
        main_contracts = _floor_to_lot(contracts * ratio, lot_sz)
        if main_contracts > contracts:
            main_contracts = contracts
        runner_contracts = contracts - main_contracts
        be_buffer = fee_rate * Decimal("1.5")
        if direction == "LONG":
            runner_be = entry * (Decimal("1") + be_buffer)
        else:
            runner_be = entry * (Decimal("1") - be_buffer)

    def target_price(r_mult: Decimal) -> float:
        # Price that yields approx r_mult * actual_risk after fee for full size.
        # Per contract net move needed: r_mult * risk_per_contract + fee_per_contract
        if contracts <= 0:
            move = stop_distance * r_mult + entry * fee_rate
        else:
            move = (actual_risk * r_mult) / (contracts * ct_val) + entry * fee_rate
        if direction == "LONG":
            return _quantize_price(entry + move, tick_sz)
        return _quantize_price(entry - move, tick_sz)

    if not ok:
        rr_ok = False

    if ok and setup not in (NON_STANDARD, OTHER) and not rr_ok:
        message = (
            f"扣磨损后净盈亏比 {float(net_rr):.3f}R 未达到门槛 {float(threshold)}R"
        )

    return SizingResult(
        ok=ok and (rr_ok or setup in (NON_STANDARD, OTHER)),
        message=message,
        symbol=symbol,
        direction=direction,
        setup_type=setup,
        entry_price=float(entry),
        sl_price=float(sl),
        tp_price=float(tp),
        planned_risk_usdt=float(planned),
        actual_risk_usdt=float(actual_risk),
        contracts_sz=float(contracts),
        coin_qty=float(coin_qty),
        ct_val=float(ct_val),
        lot_sz=float(lot_sz),
        min_sz=float(min_sz),
        tick_sz=float(tick_sz),
        notional_usdt=float(notional),
        notional_cny=float(notional * cny),
        stop_distance=float(stop_distance),
        stop_distance_pct=float(stop_distance / entry * Decimal("100")),
        fee_roundtrip_usdt=float(fee_roundtrip),
        fee_to_risk_pct=float(fee_to_risk),
        fee_warning=fee_warning,
        max_safe_leverage=float(max_safe),
        suggested_leverage=float(suggested),
        estimated_margin_usdt=float(margin),
        net_rr=float(net_rr),
        rr_threshold=float(threshold),
        rr_ok=bool(rr_ok),
        compliance_forced_violation=bool(forced_violation),
        main_contracts_sz=float(main_contracts),
        runner_contracts_sz=float(runner_contracts),
        runner_breakeven_price=float(runner_be),
        target_1r=target_price(Decimal("1")),
        target_1_5r=target_price(Decimal("1.5")),
        target_2r=target_price(Decimal("2")),
        target_3r=target_price(Decimal("3")),
        main_ratio=float(used_ratio),
    )


def validate_move_sl(direction: str, current_sl: Any, new_sl: Any) -> None:
    direction = direction.upper()
    cur = D(current_sl)
    nxt = D(new_sl)
    if direction == "LONG":
        if nxt <= cur:
            raise ValueError("做多移动止损只允许上移，严禁外扩或持平")
    elif direction == "SHORT":
        if nxt >= cur:
            raise ValueError("做空移动止损只允许下移，严禁外扩或持平")
    else:
        raise ValueError("方向仅支持 LONG 或 SHORT")


def forbid_wash_compliance(old_status: str, new_status: Optional[str]) -> None:
    if old_status == "VIOLATION" and new_status == "COMPLIANT":
        raise ValueError("禁止将违规单洗白为合规")


def compute_unrealized(
    direction: str,
    entry_price: Any,
    mark_price: Any,
    contracts_sz: Any,
    ct_val: Any,
    fee_rate_roundtrip: Any,
    actual_risk_usdt: Any,
) -> dict:
    entry = D(entry_price)
    mark = D(mark_price)
    contracts = D(contracts_sz or 0)
    ct = D(ct_val or 0)
    fee_rate = D(fee_rate_roundtrip)
    risk = D(actual_risk_usdt or 0)
    coin = contracts * ct
    if direction.upper() == "LONG":
        gross = (mark - entry) * coin
    else:
        gross = (entry - mark) * coin
    notional_entry = entry * coin
    fee = notional_entry * fee_rate
    pnl = gross - fee
    net_r = (pnl / risk) if risk > 0 else Decimal("0")
    return {
        "mark_price": float(mark),
        "unrealized_pnl_usdt": float(pnl),
        "unrealized_net_r": float(net_r),
        "gross_pnl_usdt": float(gross),
        "fee_estimate_usdt": float(fee),
    }


def attach_unrealized_cny(unreal: dict, usd_cny_rate: Any) -> dict:
    rate = D(usd_cny_rate or 0)
    out = dict(unreal)
    out["unrealized_pnl_cny"] = float(D(unreal["unrealized_pnl_usdt"]) * rate)
    return out


def sl_at_or_beyond_breakeven(direction: str, current_sl: Any, breakeven: Any) -> bool:
    """True when stop already protects capital (at/inside breakeven zone)."""
    sl = D(current_sl)
    be = D(breakeven)
    if direction.upper() == "LONG":
        return sl >= be
    return sl <= be


def bars_since(created_at: str, bar_minutes: int = 15, now: Optional[datetime] = None) -> int:
    start = parse_shanghai_time(created_at)
    if start is None:
        return 0
    current = to_shanghai(now or now_shanghai())
    delta = current - start
    minutes = max(0.0, delta.total_seconds() / 60.0)
    return int(minutes // bar_minutes)


def rule_lights(
    position: dict,
    mark_price: Any,
    bars: int,
    unrealized_net_r: Any = None,
) -> list:
    """Four Chinese discipline rule lights for open positions."""
    direction = str(position.get("direction") or "LONG").upper()
    setup = normalize_setup(position.get("setup_type") or SETUP_A)
    entry = D(position.get("entry_price"))
    sl = D(position.get("current_sl_price") or position.get("initial_sl_price"))
    be = D(position.get("runner_breakeven_price") or entry)
    mark = D(mark_price)
    main_done = int(position.get("main_tp_done") or 0)
    tp = position.get("tp_price")
    tp_d = D(tp) if tp not in (None, "") else None
    net_r = D(unrealized_net_r if unrealized_net_r is not None else 0)

    # 1) 时间止损灯
    time_active = bars >= 6 and net_r < D("0.3")
    if time_active:
        time_level = "red" if net_r < 0 else "yellow"
        time_ok = False
        time_detail = "走势停滞超时，按纪律评估提前离场"
    else:
        time_level = "gray"
        time_ok = True
        time_detail = f"已持仓约 {bars} 根 15 分钟 K 线；净浮盈 {float(net_r):.2f}R"

    # 2) 微观证伪灯（常驻提醒）
    micro_detail = (
        "若 15 分钟出现反向 ≥1.5×VMA20 放量实体彻底吞没入场信号 K，"
        "收盘立即手动砍仓，切勿硬扛至硬止损"
    )

    # 3) 1R 推损保护灯
    protected = sl_at_or_beyond_breakeven(direction, sl, be)
    protect_active = net_r >= D("1.0") and not protected
    if protect_active:
        protect_level = "green"
        protect_ok = False  # action needed
        protect_detail = "已达 1R，建议收紧止损保护本金"
    elif protected and net_r >= D("1.0"):
        protect_level = "green"
        protect_ok = True
        protect_detail = "已达 1R，且止损已在保本/盈利区"
    else:
        protect_level = "gray"
        protect_ok = True
        protect_detail = "尚未达到 1R 推损条件"

    # 4) 主线止盈与保本灯
    price_hit_tp = False
    if tp_d is not None:
        if direction == "LONG":
            price_hit_tp = mark >= tp_d
        else:
            price_hit_tp = mark <= tp_d
    r_hit = net_r >= D("1.5")
    main_active = (not main_done) and (price_hit_tp or r_hit)
    if main_done:
        main_level = "green"
        main_ok = True
        main_detail = "主线已兑现"
    elif main_active:
        main_level = "green"
        main_ok = False
        if setup == SETUP_B2:
            main_detail = "剧本 B2 中轨全平，不留支线"
        else:
            main_detail = "主线已达标：请执行主线止盈并将支线止损推至含费保本价"
    else:
        main_level = "gray"
        main_ok = True
        main_detail = "主线尚未触及止盈或 1.5R/2R 目标"

    return [
        {
            "id": "TIME_STOP",
            "name": "时间止损灯",
            "level": time_level,
            "active": bool(time_active),
            "ok": time_ok,
            "detail": time_detail,
        },
        {
            "id": "MICRO_FALSIFY",
            "name": "微观证伪灯",
            "level": "yellow",
            "active": True,
            "ok": False,
            "detail": micro_detail,
        },
        {
            "id": "PROTECT_1R",
            "name": "1R 推损保护灯",
            "level": protect_level,
            "active": bool(protect_active),
            "ok": protect_ok,
            "detail": protect_detail,
        },
        {
            "id": "MAIN_TP_BE",
            "name": "主线止盈与保本灯",
            "level": main_level,
            "active": bool(main_active),
            "ok": main_ok,
            "detail": main_detail,
        },
    ]


# Four-layer gate check definitions for step2
GATE_LAYERS = [
    {
        "layer": 1,
        "name": "背景与时段",
        "items": [
            {"id": "L1_SESSION", "text": "当前处于可交易流动性时段"},
            {"id": "L1_H4_CONTEXT", "text": "4H 背景与剧本匹配且无硬限制冲突"},
            {"id": "L1_NO_MACRO", "text": "无即将公布的高危宏观事件"},
        ],
    },
    {
        "layer": 2,
        "name": "结构与触发",
        "items": [
            {"id": "L2_LEVEL", "text": "关键价位/POC/HVN/LVN 逻辑成立"},
            {"id": "L2_TRIGGER", "text": "入场触发形态清晰可执行"},
            {"id": "L2_INVALIDATION", "text": "证伪条件明确"},
        ],
    },
    {
        "layer": 3,
        "name": "量价与资金流",
        "items": [
            {"id": "L3_VOLUME", "text": "量价配合支持方向"},
            {"id": "L3_OI_CVD", "text": "持仓量/CVD 未明显背离"},
        ],
    },
    {
        "layer": 4,
        "name": "仓位与风控",
        "items": [
            {"id": "L4_RR", "text": "扣费后净盈亏比可达到剧本门槛"},
            {"id": "L4_RISK", "text": "单笔风险与日熔断额度可承接"},
            {"id": "L4_STOP", "text": "保护止损位置不可协商"},
        ],
    },
]

REQUIRED_GATE_IDS = [item["id"] for layer in GATE_LAYERS for item in layer["items"]]


def summarize_gate_checks(gate_checks: dict, clx_bonus: bool = False) -> str:
    checked = []
    for layer in GATE_LAYERS:
        for item in layer["items"]:
            if gate_checks.get(item["id"]):
                checked.append(item["text"])
    summary = "；".join(checked) if checked else "未勾选开单理由"
    if clx_bonus:
        summary += "；CLX 高潮量加分"
    return summary


def validate_gate_or_violation(
    *,
    h4_cycle: Optional[str],
    setup_type: str,
    gate_checks: dict,
    block_b1_in_strong_trend: bool = True,
    violation_override: bool = False,
    violation_reason: str = "",
) -> dict:
    setup = normalize_setup(setup_type)
    blockers = []

    if h4_cycle in ("STRONG_TREND", "NARROW_CHANNEL"):
        if setup == SETUP_B2:
            blockers.append("4H 为单边强突破或窄通道时硬锁剧本 B2")
        if block_b1_in_strong_trend and setup == SETUP_B1 and h4_cycle == "STRONG_TREND":
            blockers.append("4H 单边强突破时按配置同步禁用剧本 B1")
        if block_b1_in_strong_trend and setup == SETUP_B1 and h4_cycle == "NARROW_CHANNEL":
            blockers.append("4H 窄通道时按配置同步禁用剧本 B1")

    missing = [gid for gid in REQUIRED_GATE_IDS if not gate_checks.get(gid)]
    if missing and not violation_override:
        blockers.append("四层开单理由必勾项未勾满：" + "、".join(missing))

    if blockers and not violation_override:
        return {
            "ok": False,
            "compliance_status": "COMPLIANT",
            "blockers": blockers,
            "message": "；".join(blockers),
        }

    if blockers and violation_override:
        reason = (violation_reason or "").strip()
        if not reason:
            return {
                "ok": False,
                "compliance_status": "VIOLATION",
                "blockers": blockers,
                "message": "违规报备必须填写非空的违规原因",
            }
        return {
            "ok": True,
            "compliance_status": "VIOLATION",
            "blockers": blockers,
            "message": "已走违规报备通道：" + reason,
            "violation_reason": reason,
        }

    if setup in (NON_STANDARD, OTHER):
        return {
            "ok": True,
            "compliance_status": "VIOLATION",
            "blockers": ["非标准剧本强制标记违规"],
            "message": "非标准剧本允许继续，但永久标记违规",
            "violation_reason": "非标准剧本",
        }

    return {
        "ok": True,
        "compliance_status": "COMPLIANT",
        "blockers": [],
        "message": "门禁通过",
        "violation_reason": "",
    }
