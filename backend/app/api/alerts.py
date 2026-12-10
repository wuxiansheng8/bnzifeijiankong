from fastapi import APIRouter, Depends, Query

from app.config import load_settings
from app.db import get_read_conn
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
