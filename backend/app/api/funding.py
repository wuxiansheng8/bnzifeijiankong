import asyncio
import time
from typing import Any, Dict, List, Tuple
from fastapi import APIRouter, Depends, Query
from loguru import logger

from app.config import load_settings
from app.db import get_read_conn
from app.api.auth import require_auth
from app.repository.funding_repo import FundingRepository
from app.services.binance.rest import BinanceAPIError, BinanceRESTClient


router = APIRouter()
config = load_settings()

# Lightweight 30s TTL cache (max 64 entries) for on-demand kline taker flow queries
_FLOW_CACHE_TTL_SEC = 30.0
_FLOW_CACHE_MAX = 64
_flow_cache: Dict[Tuple[str, str, int, int], Tuple[float, Dict[str, Any]]] = {}


def parse_taker_flow_klines(raw: list) -> Dict[str, Any]:
    """
    Parse Binance Spot (/api/v3/klines) or Futures (/fapi/v1/klines) candle arrays.
    Index 0: open time (ms)
    Index 1..4: open, high, low, close
    Index 7: quote asset volume (total USDT volume)
    Index 10: taker buy quote asset volume (active buy USDT volume)
    """
    items: List[Dict[str, float | int]] = []
    total_buy = 0.0
    total_sell = 0.0

    for k in raw or []:
        if not isinstance(k, (list, tuple)) or len(k) < 11:
            continue
        ts = int(k[0])
        open_p = float(k[1])
        high_p = float(k[2])
        low_p = float(k[3])
        close_p = float(k[4])
        quote_vol = float(k[7])
        buy_vol = float(k[10])
        sell_vol = max(0.0, quote_vol - buy_vol)
        net_vol = buy_vol - sell_vol
        total_buy += buy_vol
        total_sell += sell_vol
        items.append({
            "ts": ts,
            "o": open_p,
            "h": high_p,
            "l": low_p,
            "c": close_p,
            "buy": round(buy_vol, 2),
            "sell": round(sell_vol, 2),
            "net": round(net_vol, 2),
        })

    return {
        "available": len(items) > 0,
        "items": items,
        "summary": {
            "buy": round(total_buy, 2),
            "sell": round(total_sell, 2),
            "net": round(total_buy - total_sell, 2),
        },
    }


def _empty_flow_section(reason: str = "", error: str = "") -> Dict[str, Any]:
    res: Dict[str, Any] = {
        "available": False,
        "items": [],
        "summary": {"buy": 0.0, "sell": 0.0, "net": 0.0},
    }
    if reason:
        res["reason"] = reason
    if error:
        res["error"] = error
    return res


@router.get("/funding/history")
async def get_funding_history(
    symbol: str = Query(...),
    hours: int = Query(48, ge=1, le=720),  # Default 48 hours, max 30 days
    username: str = Depends(require_auth),
):
    """
    Get funding rate + mark price history for a symbol.
    Used for ECharts 48h / 7d trend charts.
    """
    with get_read_conn(config.DB_PATH) as conn:
        history = FundingRepository.get_history(conn, symbol, hours)

    # 契约见开发文档 §8.2 / 前端：{items:[{ts, rate, mark}]}
    items = [{"ts": row["ts"], "rate": row["rate"], "mark": row.get("mark")} for row in history]
    return {"items": items}


@router.get("/funding/taker-flow")
async def get_taker_flow(
    symbol: str = Query(...),
    hours: int = Query(48, ge=1, le=720),
    username: str = Depends(require_auth),
):
    """
    On-demand Binance Futures & Spot active taker buy/sell flow (in USDT).
    Uses public kline endpoints (Futures Weight 1, Spot Weight 2) with 30s TTL cache.
    """
    sym = symbol.strip().upper()
    if hours <= 48:
        interval = "5m"
        limit = max(1, min(1000, hours * 12))  # 48h => 576 candles (1 request)
    elif hours <= 240:
        interval = "15m"
        limit = max(1, min(1000, hours * 4))   # 7d => 672 candles (1 request)
    else:
        interval = "1h"
        limit = max(1, min(1000, hours))       # up to 720h => 720 candles (1 request)

    cache_key = (sym, interval, limit, hours)
    now = time.monotonic()
    cached = _flow_cache.get(cache_key)
    if cached and (now - cached[0]) < _FLOW_CACHE_TTL_SEC:
        return cached[1]

    client = BinanceRESTClient()
    try:
        fut_res, spot_res = await asyncio.gather(
            client.get_futures_klines(sym, interval=interval, limit=limit),
            client.get_spot_klines(sym, interval=interval, limit=limit),
            return_exceptions=True,
        )
    finally:
        await client.close()

    if isinstance(fut_res, Exception):
        logger.warning(f"Futures klines fetch failed for {sym}: {fut_res}")
        futures_section = _empty_flow_section(error=f"合约数据拉取失败：{fut_res}")
    else:
        futures_section = parse_taker_flow_klines(fut_res)

    if isinstance(spot_res, BinanceAPIError) and spot_res.code == -1121:
        spot_section = _empty_flow_section(reason="币安现货无此交易对")
    elif isinstance(spot_res, Exception):
        logger.warning(f"Spot klines fetch failed for {sym}: {spot_res}")
        spot_section = _empty_flow_section(error=f"现货数据拉取失败：{spot_res}")
    else:
        spot_section = parse_taker_flow_klines(spot_res)

    payload: Dict[str, Any] = {
        "symbol": sym,
        "hours": hours,
        "interval": interval,
        "futures": futures_section,
        "spot": spot_section,
    }

    if len(_flow_cache) >= _FLOW_CACHE_MAX:
        oldest_key = min(_flow_cache.items(), key=lambda kv: kv[1][0])[0]
        _flow_cache.pop(oldest_key, None)
    _flow_cache[cache_key] = (now, payload)
    return payload
