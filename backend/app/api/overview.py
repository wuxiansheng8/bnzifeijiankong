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
        breached = AlertsRepository.get_breached_alerts(conn)
    
    # Get market rates grouped by interval
    rates_1h = []
    rates_4h = []
    rates_8h = []
    
    all_rates = registry.get_all()
    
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
        "triggered": breached,
        "byInterval": {"1": rates_1h, "4": rates_4h, "8": rates_8h},
        "status": ws_status
    }
