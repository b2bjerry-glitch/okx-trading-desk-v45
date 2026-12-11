"""OKX v5 async client with READ_ONLY / DEMO / LIVE guards."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from dotenv import load_dotenv

from risk_engine import SYMBOL_SPECS

load_dotenv()

OKX_BASE = os.getenv("OKX_BASE_URL", "https://www.okx.com")


class OkxClientError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class OkxClient:
    def __init__(
        self,
        mode: str = "READ_ONLY",
        api_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        passphrase: Optional[str] = None,
        allow_live: Optional[bool] = None,
        timeout: float = 8.0,
    ):
        self.mode = (mode or "READ_ONLY").upper()
        self.api_key = api_key if api_key is not None else os.getenv("OKX_API_KEY", "")
        self.secret_key = secret_key if secret_key is not None else os.getenv("OKX_SECRET_KEY", "")
        self.passphrase = passphrase if passphrase is not None else os.getenv("OKX_PASSPHRASE", "")
        env_allow = os.getenv("OKX_ALLOW_LIVE", "false").strip().lower() in ("1", "true", "yes")
        self.allow_live = env_allow if allow_live is None else bool(allow_live)
        self.timeout = timeout

    def _fallback_spec(self, symbol: str) -> dict:
        base = SYMBOL_SPECS.get(symbol, SYMBOL_SPECS["BTC-USDT-SWAP"])
        return {
            "symbol": symbol,
            "ctVal": float(base["ctVal"]),
            "lotSz": float(base["lotSz"]),
            "minSz": float(base["minSz"]),
            "tickSz": float(base["tickSz"]),
            "degraded": True,
            "message": "行情接口不可用，已降级为本地兜底合约规格",
        }

    async def _public_get(self, path: str, params: Optional[dict] = None) -> dict:
        url = f"{OKX_BASE}{path}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.get(url, params=params or {})
            resp.raise_for_status()
            return resp.json()

    def _sign(self, timestamp: str, method: str, path: str, body: str = "") -> str:
        message = f"{timestamp}{method.upper()}{path}{body}"
        digest = hmac.new(
            self.secret_key.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).digest()
        return base64.b64encode(digest).decode("utf-8")

    def _private_headers(self, method: str, path: str, body: str = "") -> dict:
        if not (self.api_key and self.secret_key and self.passphrase):
            raise OkxClientError("缺少 OKX API 密钥配置，无法调用私有接口", 403)
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        sign = self._sign(timestamp, method, path, body)
        headers = {
            "OK-ACCESS-KEY": self.api_key,
            "OK-ACCESS-SIGN": sign,
            "OK-ACCESS-TIMESTAMP": timestamp,
            "OK-ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
        }
        if self.mode == "DEMO":
            headers["x-simulated-trading"] = "1"
        return headers

    def _ensure_trading_allowed(self, live_confirm_symbol: Optional[str], symbol: str) -> None:
        if self.mode == "READ_ONLY":
            raise OkxClientError("当前为只读模式，禁止发单、改单或平仓", 403)
        if self.mode == "LIVE":
            if not self.allow_live:
                raise OkxClientError("环境变量未允许实盘（OKX_ALLOW_LIVE!=true）", 403)
            if not live_confirm_symbol or live_confirm_symbol != symbol:
                raise OkxClientError(
                    f"实盘操作必须传入匹配的 live_confirm_symbol（期望 {symbol}）",
                    403,
                )
        elif self.mode != "DEMO":
            raise OkxClientError(f"未知运行模式：{self.mode}", 403)

    def credentials_ready(self) -> bool:
        return bool(self.api_key and self.secret_key and self.passphrase)

    async def _private_read(self, method: str, path: str, params: Optional[dict] = None) -> dict:
        """Private read-only request. Allowed in READ_ONLY / DEMO / LIVE when keys exist."""
        if not self.credentials_ready():
            raise OkxClientError(
                "未配置 OKX API 密钥，无法调用私有只读接口",
                400,
            )
        query = ""
        if params:
            from urllib.parse import urlencode
            query = "?" + urlencode({k: v for k, v in params.items() if v is not None})
        request_path = f"{path}{query}"
        headers = self._private_headers(method, request_path if method.upper() == "GET" else path, "")
        # For GET signing, OKX expects timestamp+METHOD+requestPath(+body)
        # Rebuild sign with full request path
        timestamp = headers["OK-ACCESS-TIMESTAMP"]
        sign = self._sign(timestamp, method, request_path if method.upper() == "GET" else path, "")
        headers["OK-ACCESS-SIGN"] = sign
        url = f"{OKX_BASE}{path}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            if method.upper() == "GET":
                resp = await client.get(url, headers=headers, params=params or {})
            else:
                resp = await client.request(method.upper(), url, headers=headers)
            data = resp.json()
            if str(data.get("code", "0")) != "0":
                raise OkxClientError(data.get("msg") or "OKX 私有只读接口返回错误", 400)
            return data

    async def get_usdt_equity(self) -> float:
        data = await self._private_read("GET", "/api/v5/account/balance")
        rows = data.get("data") or []
        if not rows:
            raise OkxClientError("OKX 账户余额为空", 400)
        details = rows[0].get("details") or []
        for d in details:
            if str(d.get("ccy") or "").upper() == "USDT":
                # eq = equity
                for key in ("eq", "cashBal", "availBal"):
                    if d.get(key) not in (None, ""):
                        return float(d[key])
        # fallback totalEq
        if rows[0].get("totalEq") not in (None, ""):
            return float(rows[0]["totalEq"])
        raise OkxClientError("未找到 USDT 净值字段", 400)

    async def get_swap_positions(self) -> list:
        data = await self._private_read(
            "GET",
            "/api/v5/account/positions",
            {"instType": "SWAP"},
        )
        return list(data.get("data") or [])

    async def get_positions_history(self, symbol: Optional[str] = None) -> list:
        params: dict[str, Any] = {"instType": "SWAP"}
        if symbol:
            params["instId"] = symbol
        data = await self._private_read(
            "GET",
            "/api/v5/account/positions-history",
            params,
        )
        return list(data.get("data") or [])

    async def get_ticker(self, symbol: str) -> dict:
        try:
            data = await self._public_get("/api/v5/market/ticker", {"instId": symbol})
            row = (data.get("data") or [None])[0] or {}
            return {
                "symbol": symbol,
                "last_price": float(row.get("last") or 0),
                "ask_px": float(row.get("askPx") or 0) if row.get("askPx") else None,
                "bid_px": float(row.get("bidPx") or 0) if row.get("bidPx") else None,
                "degraded": False,
                "message": "",
            }
        except Exception:
            fb = self._fallback_spec(symbol)
            fb.update({"last_price": None, "ask_px": None, "bid_px": None})
            return fb

    async def get_funding_rate(self, symbol: str) -> dict:
        try:
            data = await self._public_get("/api/v5/public/funding-rate", {"instId": symbol})
            row = (data.get("data") or [None])[0] or {}
            return {
                "symbol": symbol,
                "funding_rate": float(row.get("fundingRate") or 0),
                "degraded": False,
                "message": "",
            }
        except Exception:
            return {
                "symbol": symbol,
                "funding_rate": None,
                "degraded": True,
                "message": "资金费率接口不可用",
            }

    async def get_open_interest(self, symbol: str) -> dict:
        try:
            data = await self._public_get("/api/v5/public/open-interest", {"instId": symbol})
            row = (data.get("data") or [None])[0] or {}
            return {
                "symbol": symbol,
                "open_interest": float(row.get("oi") or row.get("oiCcy") or 0),
                "degraded": False,
                "message": "",
            }
        except Exception:
            return {
                "symbol": symbol,
                "open_interest": None,
                "degraded": True,
                "message": "持仓量接口不可用",
            }

    async def get_instrument(self, symbol: str) -> dict:
        try:
            data = await self._public_get(
                "/api/v5/public/instruments",
                {"instType": "SWAP", "instId": symbol},
            )
            row = (data.get("data") or [None])[0] or {}
            if not row:
                return self._fallback_spec(symbol)
            return {
                "symbol": symbol,
                "ctVal": float(row.get("ctVal") or 0),
                "lotSz": float(row.get("lotSz") or 1),
                "minSz": float(row.get("minSz") or 1),
                "tickSz": float(row.get("tickSz") or 0.01),
                "degraded": False,
                "message": "",
            }
        except Exception:
            return self._fallback_spec(symbol)


    async def get_position_mode(self) -> str:
        """读取账户持仓模式：net_mode（单向）或 long_short_mode（双向）。"""
        data = await self._private_read("GET", "/api/v5/account/config")
        rows = data.get("data") or []
        if not rows:
            raise OkxClientError("无法读取 OKX 账户持仓模式", 400)
        mode = str(rows[0].get("posMode") or "net_mode").strip() or "net_mode"
        if mode not in ("net_mode", "long_short_mode"):
            # 兜底：未知值按单向处理，同时保留原始值便于排查
            return mode
        return mode

    @staticmethod
    def resolve_pos_side(direction: str, pos_mode: str) -> str:
        """按账户持仓模式生成下单所需的 posSide，避免 51000。"""
        mode = (pos_mode or "net_mode").strip()
        if mode == "long_short_mode":
            return "long" if str(direction).upper() == "LONG" else "short"
        return "net"

    async def get_market_bundle(self, symbol: str) -> dict:
        ticker = await self.get_ticker(symbol)
        funding = await self.get_funding_rate(symbol)
        oi = await self.get_open_interest(symbol)
        inst = await self.get_instrument(symbol)
        degraded = any(
            [
                ticker.get("degraded"),
                funding.get("degraded"),
                oi.get("degraded"),
                inst.get("degraded"),
            ]
        )
        messages = [
            m
            for m in [
                ticker.get("message"),
                funding.get("message"),
                oi.get("message"),
                inst.get("message"),
            ]
            if m
        ]
        return {
            "symbol": symbol,
            "last_price": ticker.get("last_price"),
            "funding_rate": funding.get("funding_rate"),
            "open_interest": oi.get("open_interest"),
            "ctVal": inst.get("ctVal"),
            "lotSz": inst.get("lotSz"),
            "minSz": inst.get("minSz"),
            "tickSz": inst.get("tickSz"),
            "degraded": degraded,
            "message": "；".join(messages),
        }

    async def _private_request(
        self,
        method: str,
        path: str,
        body: Optional[dict] = None,
        *,
        symbol: str,
        live_confirm_symbol: Optional[str] = None,
    ) -> dict:
        self._ensure_trading_allowed(live_confirm_symbol, symbol)
        payload = json.dumps(body or {}, separators=(",", ":"), ensure_ascii=False)
        headers = self._private_headers(method, path, payload if method.upper() != "GET" else "")
        url = f"{OKX_BASE}{path}"
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            if method.upper() == "GET":
                resp = await client.get(url, headers=headers, params=body or {})
            else:
                resp = await client.request(method.upper(), url, headers=headers, content=payload)
            data = resp.json()
            if str(data.get("code", "0")) != "0":
                raise OkxClientError(data.get("msg") or "OKX 私有接口返回错误", 400)
            return data

    async def set_leverage(
        self,
        symbol: str,
        leverage: float,
        *,
        live_confirm_symbol: Optional[str] = None,
        mgn_mode: str = "isolated",
        pos_side: Optional[str] = None,
    ) -> dict:
        body = {
            "instId": symbol,
            "lever": str(int(leverage)),
            "mgnMode": mgn_mode,
        }
        # 双向持仓模式下设置杠杆必须带 posSide
        if pos_side and pos_side != "net":
            body["posSide"] = pos_side
        return await self._private_request(
            "POST",
            "/api/v5/account/set-leverage",
            body,
            symbol=symbol,
            live_confirm_symbol=live_confirm_symbol,
        )

    async def place_order_with_sl(
        self,
        *,
        symbol: str,
        direction: str,
        contracts_sz: float,
        entry_price: Optional[float],
        sl_price: float,
        order_type: str = "market",
        leverage: float = 5,
        live_confirm_symbol: Optional[str] = None,
        pos_mode: Optional[str] = None,
    ) -> dict:
        mode = pos_mode or await self.get_position_mode()
        pos_side = self.resolve_pos_side(direction, mode)
        await self.set_leverage(
            symbol,
            leverage,
            live_confirm_symbol=live_confirm_symbol,
            pos_side=pos_side,
        )
        side = "buy" if direction.upper() == "LONG" else "sell"
        body: dict[str, Any] = {
            "instId": symbol,
            "tdMode": "isolated",
            "side": side,
            "ordType": order_type,
            "sz": str(contracts_sz),
            "attachAlgoOrds": [
                {
                    "slTriggerPx": str(sl_price),
                    "slOrdPx": "-1",
                    "tpslMode": "full",
                }
            ],
        }
        # 单向持仓不传 posSide；双向持仓必须传 long/short
        if pos_side and pos_side != "net":
            body["posSide"] = pos_side
        if order_type != "market" and entry_price is not None:
            body["px"] = str(entry_price)
        return await self._private_request(
            "POST",
            "/api/v5/trade/order",
            body,
            symbol=symbol,
            live_confirm_symbol=live_confirm_symbol,
        )

    async def amend_algo_sl(
        self,
        *,
        symbol: str,
        algo_id: str,
        new_sl_price: float,
        live_confirm_symbol: Optional[str] = None,
    ) -> dict:
        body = {
            "instId": symbol,
            "algoId": algo_id,
            "newSlTriggerPx": str(new_sl_price),
            "newSlOrdPx": "-1",
        }
        return await self._private_request(
            "POST",
            "/api/v5/trade/amend-algos",
            body,
            symbol=symbol,
            live_confirm_symbol=live_confirm_symbol,
        )

    async def close_position(
        self,
        *,
        symbol: str,
        direction: str,
        contracts_sz: float,
        live_confirm_symbol: Optional[str] = None,
        pos_mode: Optional[str] = None,
    ) -> dict:
        mode = pos_mode or await self.get_position_mode()
        pos_side = self.resolve_pos_side(direction, mode)
        side = "sell" if direction.upper() == "LONG" else "buy"
        body = {
            "instId": symbol,
            "tdMode": "isolated",
            "side": side,
            "ordType": "market",
            "sz": str(contracts_sz),
            "reduceOnly": True,
        }
        # 单向持仓不传 posSide；双向持仓必须传 long/short
        if pos_side and pos_side != "net":
            body["posSide"] = pos_side
        return await self._private_request(
            "POST",
            "/api/v5/trade/order",
            body,
            symbol=symbol,
            live_confirm_symbol=live_confirm_symbol,
        )

    async def partial_close(
        self,
        *,
        symbol: str,
        direction: str,
        contracts_sz: float,
        live_confirm_symbol: Optional[str] = None,
    ) -> dict:
        return await self.close_position(
            symbol=symbol,
            direction=direction,
            contracts_sz=contracts_sz,
            live_confirm_symbol=live_confirm_symbol,
        )
