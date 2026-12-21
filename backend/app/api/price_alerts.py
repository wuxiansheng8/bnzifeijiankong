"""
REST API endpoints for Price Anomaly Monitoring page.
Supports:
- Rolling windows (5m / 15m / 30m / 1h via in-memory PriceWindowStore; 4h / 12h / 24h via
  indexed SQLite funding_history snapshot slice with 10s TTL cache -> 0 extra RAM).
- 5-day 08:00 (UTC+8) daily comparison matrix (`mode=daily`), aligned to Binance 1D candle open.
"""

from datetime import datetime, timedelta, timezone
import time
from typing import Any, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, Query

from app.api.auth import require_auth
from app.config import load_settings
from app.db import execute_write, get_read_conn
from app.repository.funding_repo import FundingRepository
from app.repository.price_alerts_repo import PriceAlertsRepository
from app.repository.settings_repo import SettingsRepository
from app.services.price_window import normalize_price_alert_config, price_window_store
from app.services.registry import registry

router = APIRouter()
config = load_settings()

BJT = timezone(timedelta(hours=8))
DAILY_DAYS = 5

# Short TTL caches to avoid repeated SQLite scans during 5s frontend polling
_ROLLING_DB_CACHE_TTL_SEC = 10.0
_rolling_db_cache: Dict[int, Tuple[float, Dict[str, float]]] = {}

_DAILY_CACHE_TTL_SEC = 60.0
_daily_anchor_cache: Optional[Tuple[int, float, List[Dict[str, Any]], List[Dict[str, float]]]] = None


def compute_daily_anchors_bjt(now_ms: int, days: int = DAILY_DAYS) -> List[Tuple[str, int]]:
    """
    Compute `days` consecutive 08:00 (UTC+8) anchor timestamps ending at the most recent 08:00 <= now.
    - Before 08:00 BJT (e.g. 12-22 02:39): anchor_0 is 12-21 08:00 -> col 0 is "今日(08:00)",
      col 1 is "12-20" (12-21 08:00 vs 12-20 08:00), ..., col 4 is "12-17".
    - At/after 08:00 BJT (e.g. 12-22 14:00): anchor_0 is 12-22 08:00 -> col 0 is "今日(08:00)",
      col 1 is "12-21" (12-22 08:00 vs 12-21 08:00), ..., col 4 is "12-18".
    Returns [(label, anchor_ts_ms), ...] of length `days`.
    """
    now_bjt = datetime.fromtimestamp(now_ms / 1000.0, tz=BJT)
    today_8am = now_bjt.replace(hour=8, minute=0, second=0, microsecond=0)
    anchor_0 = today_8am if now_bjt >= today_8am else (today_8am - timedelta(days=1))

    anchors: List[Tuple[str, int]] = []
    for k in range(days):
        dt = anchor_0 - timedelta(days=k)
        label = "今日(08:00)" if k == 0 else dt.strftime("%m-%d")
        anchors.append((label, int(dt.timestamp() * 1000)))
    return anchors


def _get_rolling_db_snapshot(conn, window_minutes: int, now_ms: int) -> Dict[str, float]:
    now_mono = time.monotonic()
    cached = _rolling_db_cache.get(window_minutes)
    if cached and (now_mono - cached[0]) < _ROLLING_DB_CACHE_TTL_SEC:
        return cached[1]
    target_ts = now_ms - window_minutes * 60 * 1000
    snap = FundingRepository.get_mark_snapshot_near(conn, target_ts)
    _rolling_db_cache[window_minutes] = (now_mono, snap)
    return snap


def _get_daily_anchor_snapshots(
    conn, now_ms: int, days: int = DAILY_DAYS
) -> Tuple[List[Dict[str, Any]], List[Dict[str, float]]]:
    global _daily_anchor_cache
    anchors = compute_daily_anchors_bjt(now_ms, days=days)
    anchor_0_ts = anchors[0][1]
    now_mono = time.monotonic()

    if (
        _daily_anchor_cache is not None
        and _daily_anchor_cache[0] == anchor_0_ts
        and (now_mono - _daily_anchor_cache[1]) < _DAILY_CACHE_TTL_SEC
    ):
        return _daily_anchor_cache[2], _daily_anchor_cache[3]

    columns = [
        {"key": f"d{idx}", "label": label, "anchor_ts": ts}
        for idx, (label, ts) in enumerate(anchors)
    ]
    snaps = [FundingRepository.get_mark_snapshot_near(conn, ts) for _, ts in anchors]
    _daily_anchor_cache = (anchor_0_ts, now_mono, columns, snaps)
    return columns, snaps


def _calc_pct(curr: Optional[float], prev: Optional[float]) -> Optional[float]:
    if curr is None or prev is None or curr <= 0 or prev <= 0:
        return None
    return round(((curr - prev) / prev) * 100.0, 4)


@router.get("/price-alerts/overview")
async def get_price_alerts_overview(
    window: Optional[int] = Query(None, ge=1, le=1440),
    mode: str = Query("rolling"),
    username: str = Depends(require_auth),
):
    """
    Get price anomaly overview:
    - triggered: currently active triggered price alerts (enriched with live price)
    - items: all USDT perpetual symbols with mark price & change_pct over requested window,
      or 5-day 08:00 daily_changes when mode="daily"
    - config: current price_alert_config
    - window_minutes: active rolling window
    - mode: "rolling" | "daily"
    - daily_columns: [{key, label, anchor_ts}] when mode="daily"
    """
    norm_mode = "daily" if isinstance(mode, str) and mode.strip().lower() == "daily" else "rolling"

    with get_read_conn(config.DB_PATH) as conn:
        settings = SettingsRepository.get(conn)
        p_cfg = normalize_price_alert_config(settings.get("price_alert_config") if settings else None)
        triggered_rows = PriceAlertsRepository.get_triggered(conn)

        active_window = window if window is not None else int(p_cfg["window_minutes"])
        now_ms = int(time.time() * 1000)

        daily_columns: Optional[List[Dict[str, Any]]] = None
        daily_snaps: List[Dict[str, float]] = []
        rolling_db_snap: Optional[Dict[str, float]] = None

        if norm_mode == "daily":
            daily_columns, daily_snaps = _get_daily_anchor_snapshots(conn, now_ms, days=DAILY_DAYS)
        else:
            # For windows exceeding in-memory retention (e.g. 4h / 12h / 24h), use indexed DB snapshot slice
            mem_max_min = max(1, price_window_store.retention_ms // 60_000 - 10)
            if active_window > mem_max_min:
                rolling_db_snap = _get_rolling_db_snapshot(conn, active_window, now_ms)

    all_rates = registry.get_all()

    triggered = []
    for row in triggered_rows:
        sym = row["symbol"]
        live = all_rates.get(sym)
        live_mark = live["mark"] if live and live.get("mark") else row["trigger_price"]
        base_price = row["base_price"]
        live_change = (
            ((live_mark - base_price) / base_price) * 100.0
            if base_price and base_price > 0
            else row["change_pct"]
        )
        triggered.append({
            "symbol": sym,
            "direction": row["direction"],
            "window_minutes": row["window_minutes"],
            "base_price": base_price,
            "trigger_price": row["trigger_price"],
            "current_price": live_mark,
            "change_pct": row["change_pct"],
            "live_change_pct": live_change,
            "threshold": row["threshold"],
            "fired_at": row["fired_at"],
        })

    items = []
    if norm_mode == "daily":
        for sym, data in all_rates.items():
            mark = data.get("mark", 0.0)
            anchor_prices = [snap.get(sym) for snap in daily_snaps]
            # col 0: live mark vs anchor_0 (most recent 08:00)
            # col k (k>=1): anchor_{k-1} vs anchor_k (each day vs its own previous day)
            daily_changes: List[Optional[float]] = [
                _calc_pct(mark if mark > 0 else None, anchor_prices[0])
            ]
            for k in range(1, len(anchor_prices)):
                daily_changes.append(_calc_pct(anchor_prices[k - 1], anchor_prices[k]))

            items.append({
                "symbol": sym,
                "mark": mark,
                "rate": data.get("rate", 0.0),
                "interval_hours": data.get("interval_hours", 8),
                "base_price": anchor_prices[0],
                "change_pct": daily_changes[0],
                "daily_changes": daily_changes,
            })
    else:
        for sym, data in all_rates.items():
            mark = data.get("mark", 0.0)
            if rolling_db_snap is not None:
                bp = rolling_db_snap.get(sym)
                pct = _calc_pct(mark if mark > 0 else None, bp)
                base_p = bp
            else:
                change = (
                    price_window_store.get_change(sym, mark, active_window, now_ms=now_ms)
                    if mark > 0
                    else None
                )
                base_p = change["base_price"] if change else None
                pct = change["change_pct"] if change else None

            items.append({
                "symbol": sym,
                "mark": mark,
                "rate": data.get("rate", 0.0),
                "interval_hours": data.get("interval_hours", 8),
                "base_price": base_p,
                "change_pct": pct,
            })

    # Default sort: largest gain first (items without enough history go to bottom)
    items.sort(
        key=lambda x: (x["change_pct"] is not None, x["change_pct"] if x["change_pct"] is not None else -1e9),
        reverse=True,
    )

    resp: Dict[str, Any] = {
        "triggered": triggered,
        "items": items,
        "config": p_cfg,
        "window_minutes": active_window,
        "mode": norm_mode,
        "updated_at": now_ms,
    }
    if daily_columns is not None:
        resp["daily_columns"] = daily_columns
    return resp


@router.delete("/price-alerts/triggered")
async def clear_price_triggered(username: str = Depends(require_auth)):
    """Clear all currently displayed triggered price alerts."""
    dismissed = await execute_write(PriceAlertsRepository.dismiss_all)
    return {"success": True, "dismissed": dismissed}


@router.delete("/price-alerts/triggered/{symbol}")
async def dismiss_price_triggered(
    symbol: str,
    direction: Optional[str] = Query(None),
    username: str = Depends(require_auth),
):
    """Dismiss a single triggered price alert from the active card."""
    dismissed = await execute_write(PriceAlertsRepository.dismiss_one, symbol.upper(), direction)
    return {"success": True, "dismissed": dismissed}
