from fastapi import APIRouter, Depends, Query

from app.config import load_settings
from app.db import get_read_conn
from app.api.auth import require_auth
from app.repository.funding_repo import FundingRepository


router = APIRouter()
config = load_settings()


@router.get("/funding/history")
async def get_funding_history(
    symbol: str = Query(...),
    hours: int = Query(168, le=720),  # Default 7 days, max 30 days
    username: str = Depends(require_auth)
):
    """
    Get funding rate history for a symbol.
    Used for ECharts 7-day trend chart.
    """
    with get_read_conn(config.DB_PATH) as conn:
        history = FundingRepository.get_history(conn, symbol, hours)

    # 契约见开发文档 §8.2 / 前端：{items:[{ts, rate, mark}]}
    items = [{"ts": row["ts"], "rate": row["rate"], "mark": row.get("mark")} for row in history]
    return {"items": items}
