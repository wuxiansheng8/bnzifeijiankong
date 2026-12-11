from fastapi import APIRouter, Depends
from typing import List, Dict

from app.config import load_settings
from app.db import get_read_conn
from app.api.auth import require_auth
from app.services.registry import registry
from app.repository.alerts_repo import AlertsRepository


router = APIRouter()
config = load_settings()


@router.get("/overview")
async def get_overview(username: str = Depends(require_auth)):
    """
    Get overview: breached alerts + market rates by interval + WS status.
    
    Breached alerts = alert_state.status='breached' (current cycle, not yet recovered)
    """
    with get_read_conn(config.DB_PATH) as conn:
        # Get currently breached alerts
        breached_rows = AlertsRepository.get_breached_alerts(conn)
    
    # Get market rates grouped by interval
    rates_1h = []
    rates_4h = []
    rates_8h = []
    
    all_rates = registry.get_all()

    # 将 alert_state 原始行与 registry 实时行情拼接，补齐前端约定的 rate / mark / interval_hours / next_funding_time
    triggered = []
    for row in breached_rows:
        sym = row["symbol"]
        live = all_rates.get(sym)
        rate_val = live["rate"] if live and live.get("rate") is not None else row.get("last_rate", 0.0)
        mark_val = live["mark"] if live and live.get("mark") is not None else 0.0
        interval_val = live["interval_hours"] if live and live.get("interval_hours") is not None else 8
        next_ft = live["funding_time"] if live and live.get("funding_time") is not None else row.get("funding_time", 0)
        triggered.append({
            "symbol": sym,
            "rate": float(rate_val),
            "mark": float(mark_val),
            "interval_hours": int(interval_val),
            "next_funding_time": int(next_ft),
            "funding_time": int(row.get("funding_time", next_ft)),
            "kind": row.get("kind"),
            "status": row.get("status"),
            "fired_at": row.get("fired_at"),
            "ok_sent": row.get("ok_sent", 0),
        })
    
    for symbol, data in all_rates.items():
        rate_data = {
            "symbol": symbol,
            "rate": data["rate"],
            "mark": data["mark"],
            "next_funding_time": data["funding_time"],
            "interval_hours": data["interval_hours"]
        }
        
        interval = data.get("interval_hours", 8)
        if interval == 1:
            rates_1h.append(rate_data)
        elif interval == 4:
            rates_4h.append(rate_data)
        else:  # 8 or default
            rates_8h.append(rate_data)
    
    # Sort by rate (most extreme first)
    rates_1h.sort(key=lambda x: abs(x["rate"]), reverse=True)
    rates_4h.sort(key=lambda x: abs(x["rate"]), reverse=True)
    rates_8h.sort(key=lambda x: abs(x["rate"]), reverse=True)
    
    # Get WS status
    ws_status = {
        "funding_ws": "disconnected" if registry.is_stale() else "connected",
        "stale": registry.is_stale()
    }

    # 契约见开发文档 §8.2：triggered / byInterval / status
    return {
        "triggered": triggered,
        "byInterval": {"1": rates_1h, "4": rates_4h, "8": rates_8h},
        "status": ws_status
    }
