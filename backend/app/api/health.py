from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from typing import Optional

from app.config import load_settings
from app.db import get_read_conn
from app.api.auth import require_auth
from app.services.registry import registry


router = APIRouter()
config = load_settings()


class HealthResponse(BaseModel):
    status: str


class VersionResponse(BaseModel):
    version: str
    build: str


@router.get("/health")
async def health_check():
    """
    Health check endpoint (always returns 200 if process is alive).
    No authentication required.
    """
    return {"status": "ok"}


@router.get("/ready")
async def ready_check():
    """
    Readiness check with 3 states:
    - ready: DB + market WS connected
    - degraded: DB ok but market WS disconnected (200 status)
    - 503: DB error
    
    No authentication required.
    """
    try:
        # Check database
        with get_read_conn(config.DB_PATH) as conn:
            cursor = conn.execute("SELECT 1")
            cursor.fetchone()
        
        # Check market registry status
        reg_status = registry.get_status()
        
        if registry.is_stale():
            return {
                "status": "degraded",
                "market_ws": "connecting",
                "message": "Market data temporarily unavailable"
            }
        
        return {"status": "ready"}
    
    except Exception as e:
        # Database error —— 必须用 JSONResponse 才能真正返回 503；
        # 直接 return dict, 503 会被 FastAPI 当作 body 序列化成 200 + 数组。
        logger_error = str(e)
        return JSONResponse(status_code=503, content={"status": "unavailable", "error": logger_error})


@router.get("/version")
async def get_version():
    """
    Get version information.
    Returns VERSION and GIT_SHA for frontend verification.
    No authentication required.
    """
    return {
        "version": config.VERSION,
        "build": config.GIT_SHA
    }
