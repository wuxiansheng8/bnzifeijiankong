from fastapi import APIRouter, Depends, Query
from typing import Optional

from app.config import load_settings
from app.api.auth import require_auth
from app.logging_setup import get_recent_logs, log_buffer, log_buffer_lock


router = APIRouter()
config = load_settings()


@router.get("/logs")
async def get_logs(
    level: Optional[str] = Query(None),
    module: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    limit: int = Query(200, le=1000),
    offset: int = Query(0, ge=0),
    before_ts: Optional[int] = Query(None),
    username: str = Depends(require_auth)
):
    """
    Get logs with filtering and pagination.
    Returns items/total/has_more.
    
    Uses memory ring buffer (2000 entries) for fast access.
    """
    # Get logs from memory buffer
    with log_buffer_lock:
        all_logs = list(reversed(list(log_buffer)))  # Newest first
    
    # Apply filters
    filtered = []
    for log in all_logs:
        # Level filter
        if level and log["level"] != level.upper():
            continue
        
        # Module filter
        if module and module.lower() not in log["module"].lower():
            continue
        
        # Text search
        if q and q.lower() not in log["message"].lower():
            continue
        
        # Timestamp filter (for pagination continuity)
        if before_ts and log["ts"] >= before_ts:
            continue
        
        filtered.append(log)
    
    total = len(filtered)
    
    # Paginate
    items = filtered[offset:offset + limit]
    has_more = (offset + limit) < total
    
    return {
        "items": items,
        "total": total,
        "has_more": has_more
    }
