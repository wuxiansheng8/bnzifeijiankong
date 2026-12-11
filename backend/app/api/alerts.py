from fastapi import APIRouter, Depends, Query
from typing import Optional

from app.config import load_settings
from app.db import get_read_conn, execute_write
from app.api.auth import require_auth
from app.repository.alerts_repo import AlertsRepository


router = APIRouter()
config = load_settings()


@router.get("/alerts")
async def get_alerts(
    limit: int = Query(100, le=500),
    offset: int = Query(0, ge=0),
    username: str = Depends(require_auth)
):
    """
    Get alert history with pagination.
    Returns items (with alert_type) and total count.
    """
    with get_read_conn(config.DB_PATH) as conn:
        items, total = AlertsRepository.get_alerts(conn, limit, offset)
    
    return {
        "items": items,
        "total": total
    }


@router.delete("/alerts/triggered")
async def clear_triggered_alerts(username: str = Depends(require_auth)):
    """
    Dismiss all currently breached alerts from the overview card.
    Keeps cycle deduplication so evaluator does not re-trigger in the same funding cycle.
    """
    count = await execute_write(AlertsRepository.dismiss_all_breached)
    return {"success": True, "dismissed": count}


@router.delete("/alerts/triggered/{symbol}")
async def dismiss_triggered_alert(
    symbol: str,
    kind: Optional[str] = Query(None),
    funding_time: Optional[int] = Query(None),
    username: str = Depends(require_auth)
):
    """
    Dismiss a single triggered alert from the overview card.
    """
    count = await execute_write(
        AlertsRepository.dismiss_alert_state,
        symbol.upper(),
        kind,
        funding_time,
    )
    return {"success": True, "dismissed": count}
