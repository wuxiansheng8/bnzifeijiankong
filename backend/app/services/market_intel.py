"""
6-exchange 30-minute (24h = 48 candles) public market intelligence collector.

Concurrently fetches public 30m K-lines (zero API keys required) from:
  1. Binance (Futures + Spot, including exact taker buy/sell net flow)
  2. OKX (Spot + USDT-SWAP)
  3. Bybit (Spot + Linear Futures)
  4. Upbit (KRW / USDT Spot, converted to USD via live KRW-USDT rate; no futures)
  5. Bitget (Spot + USDT-FUTURES)
  6. Gate (Spot + USDT Futures)

Outputs:
  - Per-exchange 24h & recent-2h volume summary (strictly sliced by real wall-clock timestamps
    so sparse-trading exchanges like Upbit never mix multi-day candles into 2h/24h windows).
  - Strict 3-state distinction: listed ("ok") vs confirmed "unlisted" vs temporary "error".
  - Compact 30-minute timeline (recent 12 buckets = 6h + peak anomaly buckets in 24h) for AI analysis.
"""

import asyncio
import time
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Tuple
import httpx
from loguru import logger

from app.services.registry import registry
from app.services.price_window import price_window_store

BJT = timezone(timedelta(hours=8))
FETCH_TIMEOUT_SEC = 5.0
KLINE_LIMIT = 48  # 48 * 30m = 24 hours

# (status: "ok" | "unlisted" | "error", data_dict_or_none, error_reason_or_none)
ChannelResult = Tuple[str, Optional[Dict[str, Any]], Optional[str]]


def normalize_symbol_parts(symbol: str) -> Tuple[str, str]:
    """
    Extract (futures_symbol, base_asset) from a Binance USDT perpetual symbol.
    Handles 1000-prefixed meme contracts (e.g. 1000PEPEUSDT -> base='PEPE').
    """
    sym = symbol.strip().upper()
    raw_base = sym[:-4] if sym.endswith("USDT") else sym
    spot_base = raw_base
    for prefix in ("1000000", "10000", "1000"):
        if raw_base.startswith(prefix) and len(raw_base) > len(prefix):
            spot_base = raw_base[len(prefix):]
            break
    return sym, spot_base


def _align_30m_ts(ts_ms: int) -> int:
    """Align any ms timestamp down to its 30-minute bucket start."""
    bucket = 30 * 60 * 1000
    return (int(ts_ms) // bucket) * bucket


def _fmt_bjt_hhmm(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=BJT).strftime("%m-%d %H:%M")


def _fmt_usd(val: float) -> str:
    abs_v = abs(val)
    sign = "-" if val < 0 else ""
    if abs_v >= 1_000_000_000:
        return f"{sign}${abs_v / 1_000_000_000:.2f}B"
    if abs_v >= 1_000_000:
        return f"{sign}${abs_v / 1_000_000:.2f}M"
    if abs_v >= 1_000:
        return f"{sign}${abs_v / 1_000:.1f}K"
    return f"{sign}${abs_v:.0f}"


def _summarize_candles(
    candles: List[Dict[str, float]], now_ms: Optional[int] = None
) -> Optional[Dict[str, Any]]:
    """
    Summarize a chronological list of 30m candles using STRICT wall-clock timestamp windows:
      - 24h window: [now_ms - 24h, now_ms]
      - 2h window:  [now_ms - 2h, now_ms]
      - Prior 22h:  [now_ms - 24h, now_ms - 2h) -> divided by 11 fixed 2h slots (missing buckets = 0 vol)
    This prevents sparse exchanges (e.g. Upbit) from inflating 2h/24h volumes with older candles.
    """
    if not candles:
        return None
    candles = sorted(candles, key=lambda x: x["ts"])
    ref_now = now_ms if now_ms is not None else int(time.time() * 1000)
    cutoff_24h = ref_now - (24 * 3600 * 1000)
    cutoff_2h = ref_now - (2 * 3600 * 1000)

    candles_24h = [c for c in candles if c["ts"] >= cutoff_24h]
    has_net = "net" in candles[0]

    if not candles_24h:
        # Pair exists on exchange, but zero trades in the last 24h
        return {
            "available": True,
            "vol_24h": 0.0,
            "vol_2h": 0.0,
            "spike_ratio": None,
            "change_24h": None,
            "last_price": candles[-1]["c"],
            "net_24h": 0.0 if has_net else None,
            "net_2h": 0.0 if has_net else None,
            "candles": [],
        }

    vol_24h = sum(c["vol"] for c in candles_24h)
    candles_2h = [c for c in candles_24h if c["ts"] >= cutoff_2h]
    prior_22h = [c for c in candles_24h if c["ts"] < cutoff_2h]

    vol_2h = sum(c["vol"] for c in candles_2h)
    # Fixed 11 two-hour slots across the preceding 22h (missing 30m candles = 0 volume)
    avg_2h_prior = sum(c["vol"] for c in prior_22h) / 11.0
    spike_ratio = round(vol_2h / avg_2h_prior, 2) if avg_2h_prior > 0 else None

    first_o = candles_24h[0]["o"]
    last_c = candles_24h[-1]["c"]
    change_24h = round(((last_c - first_o) / first_o) * 100, 2) if first_o > 0 else None

    net_24h = sum(c.get("net", 0.0) for c in candles_24h) if has_net else None
    net_2h = sum(c.get("net", 0.0) for c in candles_2h) if has_net else None

    return {
        "available": True,
        "vol_24h": round(vol_24h, 2),
        "vol_2h": round(vol_2h, 2),
        "spike_ratio": spike_ratio,
        "change_24h": change_24h,
        "last_price": last_c,
        "net_24h": round(net_24h, 2) if net_24h is not None else None,
        "net_2h": round(net_2h, 2) if net_2h is not None else None,
        "candles": candles_24h,
    }


def _err_reason(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "请求超时"
    return "网络异常"


async def _fetch_binance(
    client: httpx.AsyncClient, fut_sym: str, base: str
) -> Tuple[ChannelResult, ChannelResult]:
    async def _one(url: str, sym: str) -> ChannelResult:
        try:
            r = await client.get(url, params={"symbol": sym, "interval": "30m", "limit": KLINE_LIMIT})
            if r.status_code == 400:
                try:
                    body = r.json()
                    if isinstance(body, dict) and body.get("code") == -1121:
                        return ("unlisted", None, None)
                except Exception:
                    pass
                return ("error", None, "HTTP 400")
            if r.status_code >= 400:
                return ("error", None, f"HTTP {r.status_code}")
            raw = r.json()
            if not isinstance(raw, list) or not raw:
                return ("unlisted", None, None)
            candles = []
            for k in raw:
                if not isinstance(k, list) or len(k) < 11:
                    continue
                qvol = float(k[7])
                bvol = float(k[10])
                svol = max(0.0, qvol - bvol)
                candles.append({
                    "ts": _align_30m_ts(int(k[0])),
                    "o": float(k[1]),
                    "h": float(k[2]),
                    "l": float(k[3]),
                    "c": float(k[4]),
                    "vol": qvol,
                    "buy": bvol,
                    "sell": svol,
                    "net": bvol - svol,
                })
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    fut, spot = await asyncio.gather(
        _one("https://fapi.binance.com/fapi/v1/klines", fut_sym),
        _one("https://api.binance.com/api/v3/klines", f"{base}USDT"),
    )
    return spot, fut


async def _fetch_okx(
    client: httpx.AsyncClient, fut_sym: str, base: str
) -> Tuple[ChannelResult, ChannelResult]:
    async def _one(inst_id: str) -> ChannelResult:
        try:
            r = await client.get(
                "https://www.okx.com/api/v5/market/candles",
                params={"instId": inst_id, "bar": "30m", "limit": str(KLINE_LIMIT)},
            )
            if r.status_code >= 500 or r.status_code == 429:
                return ("error", None, f"HTTP {r.status_code}")
            body = r.json()
            code = str(body.get("code") or "")
            if code in ("51001", "51000"):
                return ("unlisted", None, None)
            if code != "0":
                return ("error", None, f"OKX {code}")
            rows = body.get("data") or []
            if not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                if len(k) < 8:
                    continue
                candles.append({
                    "ts": _align_30m_ts(int(k[0])),
                    "o": float(k[1]),
                    "c": float(k[4]),
                    "vol": float(k[7]),
                })
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    spot, fut = await asyncio.gather(
        _one(f"{base}-USDT"),
        _one(f"{base}-USDT-SWAP"),
    )
    return spot, fut


async def _fetch_bybit(
    client: httpx.AsyncClient, fut_sym: str, base: str
) -> Tuple[ChannelResult, ChannelResult]:
    async def _one(category: str, sym: str) -> ChannelResult:
        try:
            r = await client.get(
                "https://api.bybit.com/v5/market/kline",
                params={"category": category, "symbol": sym, "interval": "30", "limit": str(KLINE_LIMIT)},
            )
            if r.status_code >= 400:
                return ("error", None, f"HTTP {r.status_code}")
            body = r.json()
            ret_code = body.get("retCode")
            if ret_code == 10001:
                return ("unlisted", None, None)
            if ret_code != 0:
                return ("error", None, f"Bybit {ret_code}")
            rows = (body.get("result") or {}).get("list") or []
            if not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                if len(k) < 7:
                    continue
                candles.append({
                    "ts": _align_30m_ts(int(k[0])),
                    "o": float(k[1]),
                    "c": float(k[4]),
                    "vol": float(k[6]),
                })
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    spot_task = _one("spot", f"{base}USDT")
    fut = await _one("linear", fut_sym)
    if fut[0] == "unlisted" and fut_sym != f"{base}USDT":
        fut = await _one("linear", f"{base}USDT")
    spot = await spot_task
    return spot, fut


async def _fetch_upbit(
    client: httpx.AsyncClient, fut_sym: str, base: str
) -> Tuple[ChannelResult, ChannelResult]:
    """Upbit is Spot-only (KRW-BASE preferred, fallback USDT-BASE)."""
    krw_rate = 1400.0
    try:
        tr = await client.get("https://api.upbit.com/v1/ticker", params={"markets": "KRW-USDT"})
        if tr.status_code == 200:
            tdata = tr.json()
            if isinstance(tdata, list) and tdata and float(tdata[0].get("trade_price", 0)) > 0:
                krw_rate = float(tdata[0]["trade_price"])
    except Exception:
        pass

    async def _one(market: str, div_rate: float) -> ChannelResult:
        try:
            r = await client.get(
                "https://api.upbit.com/v1/candles/minutes/30",
                params={"market": market, "count": str(KLINE_LIMIT)},
            )
            if r.status_code == 404:
                return ("unlisted", None, None)
            if r.status_code >= 400:
                return ("error", None, f"HTTP {r.status_code}")
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                dt_str = k.get("candle_date_time_utc")
                if not dt_str:
                    continue
                dt = datetime.fromisoformat(dt_str).replace(tzinfo=timezone.utc)
                ts_ms = _align_30m_ts(int(dt.timestamp() * 1000))
                o = float(k.get("opening_price", 0)) / div_rate
                c = float(k.get("trade_price", 0)) / div_rate
                vol = float(k.get("candle_acc_trade_price", 0)) / div_rate
                candles.append({"ts": ts_ms, "o": o, "c": c, "vol": vol})
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    spot = await _one(f"KRW-{base}", krw_rate)
    if spot[0] == "unlisted":
        spot = await _one(f"USDT-{base}", 1.0)
    return spot, ("unlisted", None, None)


async def _fetch_bithumb(
    client: httpx.AsyncClient, fut_sym: str, base: str
) -> Tuple[ChannelResult, ChannelResult]:
    """Bithumb is Spot-only (v1 Open API `/v1/candles/minutes/30`, KRW-BASE preferred)."""
    krw_rate = 1400.0
    try:
        tr = await client.get("https://api.bithumb.com/v1/ticker", params={"markets": "KRW-USDT"})
        if tr.status_code == 200:
            tdata = tr.json()
            if isinstance(tdata, list) and tdata and float(tdata[0].get("trade_price", 0)) > 0:
                krw_rate = float(tdata[0]["trade_price"])
    except Exception:
        pass

    async def _one(market: str, div_rate: float) -> ChannelResult:
        try:
            r = await client.get(
                "https://api.bithumb.com/v1/candles/minutes/30",
                params={"market": market, "count": str(KLINE_LIMIT)},
            )
            if r.status_code == 404:
                return ("unlisted", None, None)
            if r.status_code == 400:
                text_l = r.text.lower()
                if "not_found" in text_l or "code" in text_l or "market" in text_l:
                    return ("unlisted", None, None)
                return ("error", None, "HTTP 400")
            if r.status_code >= 400:
                return ("error", None, f"HTTP {r.status_code}")
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                dt_str = k.get("candle_date_time_utc")
                if not dt_str:
                    continue
                dt = datetime.fromisoformat(dt_str).replace(tzinfo=timezone.utc)
                ts_ms = _align_30m_ts(int(dt.timestamp() * 1000))
                o = float(k.get("opening_price", 0)) / div_rate
                c = float(k.get("trade_price", 0)) / div_rate
                vol = float(k.get("candle_acc_trade_price", 0)) / div_rate
                candles.append({"ts": ts_ms, "o": o, "c": c, "vol": vol})
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    spot = await _one(f"KRW-{base}", krw_rate)
    return spot, ("unlisted", None, None)


async def _fetch_bitget(
    client: httpx.AsyncClient, fut_sym: str, base: str
) -> Tuple[ChannelResult, ChannelResult]:
    async def _spot() -> ChannelResult:
        try:
            r = await client.get(
                "https://api.bitget.com/api/v2/spot/market/candles",
                params={"symbol": f"{base}USDT", "granularity": "30min", "limit": str(KLINE_LIMIT)},
            )
            if r.status_code >= 500 or r.status_code == 429:
                return ("error", None, f"HTTP {r.status_code}")
            body = r.json()
            code = str(body.get("code") or "")
            if code in ("40034", "400172", "40017"):
                return ("unlisted", None, None)
            if code != "00000":
                return ("error", None, f"Bitget {code}")
            rows = body.get("data") or []
            if not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                if len(k) < 7:
                    continue
                candles.append({
                    "ts": _align_30m_ts(int(k[0])),
                    "o": float(k[1]),
                    "c": float(k[4]),
                    "vol": float(k[6]),
                })
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    async def _fut() -> ChannelResult:
        try:
            r = await client.get(
                "https://api.bitget.com/api/v2/mix/market/candles",
                params={
                    "symbol": f"{base}USDT",
                    "productType": "USDT-FUTURES",
                    "granularity": "30m",
                    "limit": str(KLINE_LIMIT),
                },
            )
            if r.status_code >= 500 or r.status_code == 429:
                return ("error", None, f"HTTP {r.status_code}")
            body = r.json()
            code = str(body.get("code") or "")
            if code in ("40034", "400172", "40017"):
                return ("unlisted", None, None)
            if code != "00000":
                return ("error", None, f"Bitget {code}")
            rows = body.get("data") or []
            if not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                if len(k) < 7:
                    continue
                candles.append({
                    "ts": _align_30m_ts(int(k[0])),
                    "o": float(k[1]),
                    "c": float(k[4]),
                    "vol": float(k[6]),
                })
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    spot, fut = await asyncio.gather(_spot(), _fut())
    return spot, fut


async def _fetch_gate(
    client: httpx.AsyncClient, fut_sym: str, base: str
) -> Tuple[ChannelResult, ChannelResult]:
    pair = f"{base}_USDT"

    async def _spot() -> ChannelResult:
        try:
            r = await client.get(
                "https://api.gateio.ws/api/v4/spot/candlesticks",
                params={"currency_pair": pair, "interval": "30m", "limit": str(KLINE_LIMIT)},
            )
            if r.status_code in (400, 404):
                text_u = r.text.upper()
                if "INVALID_CURRENCY_PAIR" in text_u or "NOT_FOUND" in text_u:
                    return ("unlisted", None, None)
                return ("error", None, f"HTTP {r.status_code}")
            if r.status_code >= 400:
                return ("error", None, f"HTTP {r.status_code}")
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                if len(k) < 6:
                    continue
                candles.append({
                    "ts": _align_30m_ts(int(k[0]) * 1000),
                    "o": float(k[5]),
                    "c": float(k[2]),
                    "vol": float(k[1]),
                })
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    async def _fut() -> ChannelResult:
        try:
            r = await client.get(
                "https://api.gateio.ws/api/v4/futures/usdt/candlesticks",
                params={"contract": pair, "interval": "30m", "limit": str(KLINE_LIMIT)},
            )
            if r.status_code in (400, 404):
                text_u = r.text.upper()
                if "CONTRACT_NOT_FOUND" in text_u or "NOT_FOUND" in text_u:
                    return ("unlisted", None, None)
                return ("error", None, f"HTTP {r.status_code}")
            if r.status_code >= 400:
                return ("error", None, f"HTTP {r.status_code}")
            rows = r.json()
            if not isinstance(rows, list) or not rows:
                return ("unlisted", None, None)
            candles = []
            for k in rows:
                if not isinstance(k, dict) or "t" not in k:
                    continue
                candles.append({
                    "ts": _align_30m_ts(int(k["t"]) * 1000),
                    "o": float(k.get("o", 0)),
                    "c": float(k.get("c", 0)),
                    "vol": float(k.get("sum", 0)),
                })
            summary = _summarize_candles(candles)
            return ("ok", summary, None) if summary else ("unlisted", None, None)
        except Exception as e:
            return ("error", None, _err_reason(e))

    spot, fut = await asyncio.gather(_spot(), _fut())
    return spot, fut


async def collect_market_intel(symbol: str, window_minutes: int = 60) -> Dict[str, Any]:
    """
    Concurrently gather 24h (48 x 30m) spot & futures market intel across 6 exchanges
    plus live Binance funding rate and sliding-window price change.
    Strictly distinguishes "ok", confirmed "unlisted", and temporary "error".
    """
    fut_sym, base = normalize_symbol_parts(symbol)

    reg = registry.get(fut_sym) or {}
    live_mark = reg.get("mark")
    live_rate = reg.get("rate")
    live_interval = reg.get("interval_hours")
    window_change_pct = None
    if isinstance(live_mark, (int, float)) and live_mark > 0:
        chg_info = price_window_store.get_change(fut_sym, float(live_mark), window_minutes)
        if chg_info and chg_info.get("change_pct") is not None:
            window_change_pct = round(float(chg_info["change_pct"]), 2)

    exchanges_meta = [
        ("binance", "币安 (Binance)", _fetch_binance),
        ("okx", "OKX", _fetch_okx),
        ("bybit", "Bybit", _fetch_bybit),
        ("upbit", "Upbit", _fetch_upbit),
        ("bithumb", "Bithumb", _fetch_bithumb),
        ("bitget", "Bitget", _fetch_bitget),
        ("gate", "Gate", _fetch_gate),
    ]

    async with httpx.AsyncClient(
        timeout=httpx.Timeout(FETCH_TIMEOUT_SEC),
        headers={"User-Agent": "BinanceFuturesMonitor/1.4"},
        follow_redirects=True,
    ) as client:
        results = await asyncio.gather(
            *[fn(client, fut_sym, base) for _, _, fn in exchanges_meta],
            return_exceptions=True,
        )

    listed_rows: List[Dict[str, Any]] = []
    unlisted: List[str] = []
    failed_exchanges: List[Dict[str, str]] = []
    timeline_map: Dict[int, Dict[str, Any]] = {}
    bn_fut_candles: List[Dict[str, float]] = []

    for (key, label, _), res in zip(exchanges_meta, results):
        if isinstance(res, Exception):
            logger.debug(f"Market intel fetch exception on {key} for {fut_sym}: {res}")
            failed_exchanges.append({"exchange": label, "reason": _err_reason(res)})
            continue

        (spot_status, spot_info, spot_err), (fut_status, fut_info, fut_err) = res

        if spot_status != "ok" and fut_status != "ok":
            if spot_status == "error" or fut_status == "error":
                reason = spot_err or fut_err or "请求失败"
                failed_exchanges.append({"exchange": label, "reason": reason})
            else:
                unlisted.append(label)
            continue

        spot_vol_24h = spot_info["vol_24h"] if spot_info else None
        fut_vol_24h = fut_info["vol_24h"] if fut_info else None
        spot_vol_2h = spot_info["vol_2h"] if spot_info else None
        fut_vol_2h = fut_info["vol_2h"] if fut_info else None
        total_24h = (spot_vol_24h or 0.0) + (fut_vol_24h or 0.0)
        fut_spot_ratio = (
            round(fut_vol_24h / spot_vol_24h, 2)
            if (fut_vol_24h is not None and spot_vol_24h is not None and spot_vol_24h > 0)
            else None
        )
        change_24h = (
            fut_info["change_24h"]
            if (fut_info and fut_info.get("change_24h") is not None)
            else (spot_info["change_24h"] if spot_info else None)
        )
        spike_2h = max(
            [
                v
                for v in (
                    spot_info["spike_ratio"] if spot_info else None,
                    fut_info["spike_ratio"] if fut_info else None,
                )
                if v is not None
            ],
            default=None,
        )

        listed_rows.append({
            "key": key,
            "exchange": label,
            "spot_status": spot_status,
            "fut_status": fut_status,
            "spot_error": spot_err,
            "fut_error": fut_err,
            "spot_vol_24h": spot_vol_24h,
            "fut_vol_24h": fut_vol_24h,
            "spot_vol_2h": spot_vol_2h,
            "fut_vol_2h": fut_vol_2h,
            "total_vol_24h": round(total_24h, 2),
            "fut_spot_ratio": fut_spot_ratio,
            "change_24h": change_24h,
            "spike_2h": spike_2h,
            "spot_net_24h": spot_info["net_24h"] if spot_info else None,
            "fut_net_24h": fut_info["net_24h"] if fut_info else None,
            "spot_net_2h": spot_info["net_2h"] if spot_info else None,
            "fut_net_2h": fut_info["net_2h"] if fut_info else None,
        })

        if spot_info:
            for c in spot_info["candles"]:
                slot = timeline_map.setdefault(c["ts"], {"ts": c["ts"], "exchanges": {}})
                slot["exchanges"].setdefault(key, {})["spot"] = c["vol"]
                if "net" in c:
                    slot["exchanges"][key]["spot_net"] = c["net"]
                if key == "binance" and "close" not in slot:
                    slot["close"] = c["c"]
        if fut_info:
            if key == "binance":
                bn_fut_candles = list(fut_info.get("candles") or [])
            for c in fut_info["candles"]:
                slot = timeline_map.setdefault(c["ts"], {"ts": c["ts"], "exchanges": {}})
                slot["exchanges"].setdefault(key, {})["fut"] = c["vol"]
                if "net" in c:
                    slot["exchanges"][key]["fut_net"] = c["net"]
                if key == "binance":
                    slot["open"] = c["o"]
                    if "h" in c:
                        slot["high"] = c["h"]
                    if "l" in c:
                        slot["low"] = c["l"]
                    slot["close"] = c["c"]
                    slot["pct"] = round(((c["c"] - c["o"]) / c["o"]) * 100, 2) if c["o"] > 0 else 0.0

    listed_rows.sort(key=lambda r: r["total_vol_24h"], reverse=True)

    top_spot_key = None
    top_fut_key = None
    spot_candidates = [r for r in listed_rows if r["spot_vol_24h"] is not None]
    fut_candidates = [r for r in listed_rows if r["fut_vol_24h"] is not None]
    if spot_candidates:
        top_spot_key = max(spot_candidates, key=lambda r: r["spot_vol_24h"])["key"]
    if fut_candidates:
        top_fut_key = max(fut_candidates, key=lambda r: r["fut_vol_24h"])["key"]

    for r in listed_rows:
        r["is_spot_leader"] = r["key"] == top_spot_key and len(spot_candidates) > 1
        r["is_fut_leader"] = r["key"] == top_fut_key and len(fut_candidates) > 1

    timeline = [timeline_map[ts] for ts in sorted(timeline_map.keys())][-KLINE_LIMIT:]
    bn_row = next((r for r in listed_rows if r["key"] == "binance"), None)

    # Compute key 30m price levels (24h/6h high/low, 24h VWAP, peak-volume bar range) for support/resistance
    price_levels: Optional[Dict[str, Any]] = None
    if bn_fut_candles:
        high_bar = max(bn_fut_candles, key=lambda c: c.get("h", c["c"]))
        low_bar = min(bn_fut_candles, key=lambda c: c.get("l", c["c"]))
        recent_6h = bn_fut_candles[-12:]
        high_6h = max(c.get("h", c["c"]) for c in recent_6h)
        low_6h = min(c.get("l", c["c"]) for c in recent_6h)
        peak_bar = max(bn_fut_candles, key=lambda c: c.get("vol", 0.0))
        tot_vol = sum(c.get("vol", 0.0) for c in bn_fut_candles)
        vwap_24h = (
            sum(((c.get("h", c["c"]) + c.get("l", c["c"]) + c["c"]) / 3.0) * c.get("vol", 0.0) for c in bn_fut_candles)
            / tot_vol
            if tot_vol > 0
            else None
        )
        price_levels = {
            "high_24h": high_bar.get("h", high_bar["c"]),
            "high_24h_ts": high_bar["ts"],
            "low_24h": low_bar.get("l", low_bar["c"]),
            "low_24h_ts": low_bar["ts"],
            "high_6h": high_6h,
            "low_6h": low_6h,
            "vwap_24h": vwap_24h,
            "peak_vol_ts": peak_bar["ts"],
            "peak_vol_low": peak_bar.get("l", peak_bar["c"]),
            "peak_vol_high": peak_bar.get("h", peak_bar["c"]),
            "peak_vol_close": peak_bar["c"],
            "peak_vol_usd": peak_bar.get("vol", 0.0),
        }

    return {
        "symbol": fut_sym,
        "base_asset": base,
        "collected_at": int(datetime.now(tz=timezone.utc).timestamp() * 1000),
        "window_minutes": window_minutes,
        "live": {
            "mark": live_mark,
            "rate": live_rate,
            "interval_hours": live_interval,
            "window_change_pct": window_change_pct,
            "bn_fut_net_24h": bn_row["fut_net_24h"] if bn_row else None,
            "bn_fut_net_2h": bn_row["fut_net_2h"] if bn_row else None,
            "bn_spot_net_24h": bn_row["spot_net_24h"] if bn_row else None,
            "bn_spot_net_2h": bn_row["spot_net_2h"] if bn_row else None,
        },
        "exchanges": listed_rows,
        "unlisted": unlisted,
        "failed_exchanges": failed_exchanges,
        "price_levels": price_levels,
        "timeline_30m": timeline,
    }


def format_intel_for_prompt(intel: Dict[str, Any]) -> str:
    """Format collected 6-exchange 30m intel into a compact, high-signal markdown prompt block."""
    now_bjt = datetime.now(tz=BJT).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    live = intel["live"]
    chg_pct_str = f"{live['window_change_pct']:+.2f}%" if live["window_change_pct"] is not None else "未知"
    rate_str = f"{live['rate']:.4f}%" if live["rate"] is not None else "未知"
    bn_fut_2h = _fmt_usd(live["bn_fut_net_2h"]) if live["bn_fut_net_2h"] is not None else "无"
    bn_fut_24h = _fmt_usd(live["bn_fut_net_24h"]) if live["bn_fut_net_24h"] is not None else "无"
    bn_spot_2h = _fmt_usd(live["bn_spot_net_2h"]) if live["bn_spot_net_2h"] is not None else "无现货"
    bn_spot_24h = _fmt_usd(live["bn_spot_net_24h"]) if live["bn_spot_net_24h"] is not None else "无现货"

    lines = [
        f"当前精确时间：{now_bjt}",
        f"分析标的：{intel['symbol']}（基础代币：{intel['base_asset']}）",
        "",
        "### 一、币安实时盘面快照",
        f"- 当前标记价：{live['mark'] if live['mark'] is not None else '未知'} USDT",
        f"- 近 {intel['window_minutes']} 分钟涨跌幅：{chg_pct_str}",
        f"- 当前资金费率：{rate_str}（结算周期：{live['interval_hours'] or '?'} 小时）",
        f"- 币安合约主动净流入：近 2h {bn_fut_2h} / 近 24h {bn_fut_24h}",
        f"- 币安现货主动净流入：近 2h {bn_spot_2h} / 近 24h {bn_spot_24h}",
        "",
        "### 二、七大交易所现货 / 合约成交汇总（严格按近 24h / 近 2h 时间戳截取）",
        "| 交易所 | 现货 24h / 近 2h | 合约 24h / 近 2h | 合约/现货比 | 近 2h 放量倍数 | 24h 涨跌 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]

    for row in intel["exchanges"]:
        if row["spot_vol_24h"] is not None:
            spot_str = f"{_fmt_usd(row['spot_vol_24h'])} / {_fmt_usd(row['spot_vol_2h'])}"
        elif row.get("spot_status") == "error":
            spot_str = f"取数失败({row.get('spot_error') or '异常'})"
        else:
            spot_str = "无现货"

        if row["fut_vol_24h"] is not None:
            fut_str = f"{_fmt_usd(row['fut_vol_24h'])} / {_fmt_usd(row['fut_vol_2h'])}"
        elif row.get("fut_status") == "error":
            fut_str = f"取数失败({row.get('fut_error') or '异常'})"
        else:
            fut_str = "无合约"

        ratio_str = f"{row['fut_spot_ratio']:.2f}x" if row["fut_spot_ratio"] is not None else "—"
        spike_str = f"{row['spike_2h']:.1f}x" if row["spike_2h"] is not None else "—"
        chg_str = f"{row['change_24h']:+.2f}%" if row["change_24h"] is not None else "—"
        lines.append(f"| {row['exchange']} | {spot_str} | {fut_str} | {ratio_str} | {spike_str} | {chg_str} |")

    if intel.get("unlisted"):
        lines.append(f"\n确认未上线该币的交易所：{', '.join(intel['unlisted'])}")
    if intel.get("failed_exchanges"):
        failed_str = "、".join(f"{f['exchange']}({f['reason']})" for f in intel["failed_exchanges"])
        lines.append(f"暂时取数失败（不代表未上线）：{failed_str}")

    pl = intel.get("price_levels")
    if isinstance(pl, dict):
        lines.append("")
        lines.append("### 关键价位参考（币安合约 30m K 线，用于判断支撑与压力位）")
        lines.append(
            f"- 近 24h 最高价：{pl['high_24h']:g}（{_fmt_bjt_hhmm(pl['high_24h_ts'])}） / "
            f"近 24h 最低价：{pl['low_24h']:g}（{_fmt_bjt_hhmm(pl['low_24h_ts'])}）"
        )
        lines.append(f"- 近 6h 区间：{pl['low_6h']:g} ~ {pl['high_6h']:g}")
        if pl.get("vwap_24h"):
            lines.append(f"- 近 24h 成交量加权均价 (VWAP)：{pl['vwap_24h']:.6g}")
        lines.append(
            f"- 24h 最大爆量 30m K 线（{_fmt_bjt_hhmm(pl['peak_vol_ts'])}，成交 {_fmt_usd(pl['peak_vol_usd'])}）："
            f"区间 {pl['peak_vol_low']:g} ~ {pl['peak_vol_high']:g}，收盘 {pl['peak_vol_close']:g}"
        )

    timeline = intel.get("timeline_30m") or []
    if timeline:
        recent_12 = timeline[-12:]
        earlier = timeline[:-12]

        def _slot_total(slot: Dict[str, Any]) -> float:
            tot = 0.0
            for ex_vals in slot.get("exchanges", {}).values():
                tot += float(ex_vals.get("spot", 0.0)) + float(ex_vals.get("fut", 0.0))
            return tot

        top_earlier = sorted(earlier, key=_slot_total, reverse=True)[:4]
        selected_ts = {s["ts"] for s in recent_12} | {s["ts"] for s in top_earlier}
        selected = [s for s in timeline if s["ts"] in selected_ts]

        lines.append("")
        lines.append("### 三、近 24 小时关键每 30 分钟分所量价明细（最近 6h 全量 + 更早 4 个爆量峰值）")
        lines.append("| 时间(UTC+8) | 币安30m涨跌(低~高/收) | 币安合约量(净流) | 币安现货量(净流) | 其他所现货/合约亮点 |")
        lines.append("| :--- | :--- | :--- | :--- | :--- |")
        for slot in selected:
            t_str = _fmt_bjt_hhmm(slot["ts"])
            if "pct" in slot:
                if "low" in slot and "high" in slot and "close" in slot:
                    pct_str = f"{slot['pct']:+.2f}%({slot['low']:g}~{slot['high']:g}/{slot['close']:g})"
                else:
                    pct_str = f"{slot['pct']:+.2f}%"
            else:
                pct_str = "—"
            exs = slot.get("exchanges", {})
            bn = exs.get("binance", {})
            bn_fut = (
                f"{_fmt_usd(bn['fut'])}({_fmt_usd(bn.get('fut_net', 0.0))})"
                if "fut" in bn
                else "—"
            )
            bn_spot = (
                f"{_fmt_usd(bn['spot'])}({_fmt_usd(bn.get('spot_net', 0.0))})"
                if "spot" in bn
                else "—"
            )
            others = []
            for k, name in (
                ("upbit", "Upbit"),
                ("bithumb", "Bithumb"),
                ("gate", "Gate"),
                ("okx", "OKX"),
                ("bybit", "Bybit"),
                ("bitget", "Bitget"),
            ):
                ev = exs.get(k)
                if not ev:
                    continue
                parts = []
                if ev.get("spot", 0) > 0:
                    parts.append(f"现{_fmt_usd(ev['spot'])}")
                if ev.get("fut", 0) > 0:
                    parts.append(f"合{_fmt_usd(ev['fut'])}")
                if parts:
                    others.append(f"{name}:{'/'.join(parts)}")
            other_str = "; ".join(others) if others else "—"
            lines.append(f"| {t_str} | {pct_str} | {bn_fut} | {bn_spot} | {other_str} |")

    return "\n".join(lines)
