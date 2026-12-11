"""
REST API endpoints for Price Anomaly Monitoring page.
"""

import time
from typing import Optional
from fastapi import APIRouter, Depends, Query

from app.api.auth import require_auth
from app.config import load_settings
from app.db import execute_write, get_read_conn
from app.repository.price_alerts_repo import PriceAlertsRepository
from app.repository.settings_repo import SettingsRepository
from app.services.price_window import normalize_price_alert_config, price_window_store
from app.services.registry import registry

router = APIRouter()
config = load_settings()


@router.get("/price-alerts/overview")
async def get_price_alerts_overview(
    window: Optional[int] = Query(None, ge=1, le=1440),
    username: str = Depends(require_auth),
):
    """
    Get price anomaly overview:
    - triggered: currently active triggered price alerts (enriched with live price)
    - items: all USDT perpetual symbols with mark price & change_pct over requested window
    - config: current price_alert_config
    - window_minutes: active window used to compute items
    """
    with get_read_conn(config.DB_PATH) as conn:
        settings = SettingsRepository.get(conn)
        p_cfg = normalize_price_alert_config(settings.get("price_alert_config") if settings else None)
        triggered_rows = PriceAlertsRepository.get_triggered(conn)

    active_window = window if window is not None else int(p_cfg["window_minutes"])
    all_rates = registry.get_all()
    now_ms = int(time.time() * 1000)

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
    for sym, data in all_rates.items():
        mark = data.get("mark", 0.0)
        change = price_window_store.get_change(sym, mark, active_window, now_ms=now_ms) if mark > 0 else None
        items.append({
            "symbol": sym,
            "mark": mark,
            "rate": data.get("rate", 0.0),
            "interval_hours": data.get("interval_hours", 8),
            "base_price": change["base_price"] if change else None,
            "change_pct": change["change_pct"] if change else None,
        })

    # Default sort: largest gain first (items without enough history go to bottom)
    items.sort(
        key=lambda x: (x["change_pct"] is not None, x["change_pct"] if x["change_pct"] is not None else -1e9),
        reverse=True,
    )

    return {
        "triggered": triggered,
        "items": items,
        "config": p_cfg,
        "window_minutes": active_window,
        "updated_at": now_ms,
    }


@router.delete("/price-alerts/triggered")
async def clear_price_triggered(username: str = Depends(require_auth)):
    """Dismiss all currently triggered price anomaly alerts."""
    count = await execute_write(PriceAlertsRepository.dismiss_all)
    return {"success": True, "dismissed": count}


@router.delete("/price-alerts/triggered/{symbol}")
async def dismiss_price_triggered(
    symbol: str,
    direction: Optional[str] = Query(None),
    username: str = Depends(require_auth),
):
    """Dismiss a single triggered price anomaly alert."""
    count = await execute_write(PriceAlertsRepository.dismiss_one, symbol.upper(), direction)
    return {"success": True, "dismissed": count}
