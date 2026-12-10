from fastapi import APIRouter, HTTPException, Response, Request, Depends
from pydantic import BaseModel
from typing import Optional
from collections import defaultdict
from time import time
from loguru import logger

from app.config import load_settings
from app.security import verify_password, create_jwt_token, verify_jwt_token, hash_password
from app.db import get_read_conn
import app.db as db_module


router = APIRouter()
config = load_settings()

# Rate limiting: 5 attempts per 15 minutes per username (ADR-010)
login_attempts: dict[str, list[float]] = defaultdict(list)
MAX_RATE_LIMIT_KEYS = 10000


class LoginRequest(BaseModel):
    username: str
    password: str


class PasswordChangeRequest(BaseModel):
    old_password: str
    new_password: str


def check_rate_limit(username: str) -> bool:
    """Check if login attempts exceeded (5 per 15 minutes per username)"""
    now = time()
    cutoff = now - 900  # 15 minutes

    # 定期淘汰过期用户名 key，避免暴力枚举随机用户名导致内存无限增长
    if len(login_attempts) >= MAX_RATE_LIMIT_KEYS:
        expired_keys = [
            k for k, ts_list in list(login_attempts.items())
            if not any(t > cutoff for t in ts_list)
        ]
        for k in expired_keys:
            del login_attempts[k]
        # 若仍超上限，淘汰最久未活跃的一半条目
        if len(login_attempts) >= MAX_RATE_LIMIT_KEYS:
            sorted_keys = sorted(
                login_attempts.keys(),
                key=lambda k: login_attempts[k][-1] if login_attempts[k] else 0.0,
            )
            for k in sorted_keys[: len(sorted_keys) // 2]:
                del login_attempts[k]

    recent = [t for t in login_attempts.get(username, []) if t > cutoff]
    if len(recent) >= 5:
        login_attempts[username] = recent
        return False

    recent.append(now)
    login_attempts[username] = recent
    return True


def get_current_user(request: Request) -> Optional[str]:
    """Extract and verify JWT from cookie"""
    token = request.cookies.get("session")
    if not token:
        return None
    
    payload = verify_jwt_token(token, config.JWT_SECRET)
    if not payload:
        return None
    
    return payload.get("sub")


def require_auth(request: Request) -> str:
    """Dependency to require authentication"""
    username = get_current_user(request)
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return username


@router.post("/login")
async def login(req: LoginRequest, response: Response):
    """
    Login with username/password, set HttpOnly cookie with JWT.
    Rate limited: 5 attempts per 15 minutes per username.
    """
    # Check rate limit
    if not check_rate_limit(req.username):
        raise HTTPException(status_code=429, detail="Too many login attempts, try again later")
    
    # Get user from database
    with get_read_conn(config.DB_PATH) as conn:
        cursor = conn.execute("SELECT username, password_hash FROM users WHERE id = 1")
        row = cursor.fetchone()
    
    if not row:
        raise HTTPException(status_code=500, detail="System not initialized")
    
    db_username = row[0]
    db_password_hash = row[1]
    
    # Verify username and password
    if req.username != db_username or not verify_password(req.password, db_password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    
    # Generate JWT token
    token = create_jwt_token(req.username, config.JWT_SECRET)
    
    # Set HttpOnly cookie
    response.set_cookie(
        key="session",
        value=token,
        httponly=True,
        samesite="lax",
        path="/",
        max_age=7 * 24 * 3600,  # 7 days
        secure=False  # Will be True in production with HTTPS
    )
    
    logger.info(f"User logged in: {req.username}")
    
    return {"success": True, "username": req.username}


@router.post("/logout")
async def logout(response: Response, username: str = Depends(require_auth)):
    """Logout by clearing session cookie"""
    response.delete_cookie(key="session", path="/")
    logger.info(f"User logged out: {username}")
    return {"success": True}


@router.put("/password")
async def change_password(req: PasswordChangeRequest, username: str = Depends(require_auth)):
    """
    Change administrator password.
    Requires current password verification.
    """
    # Verify old password
    with get_read_conn(config.DB_PATH) as conn:
        cursor = conn.execute("SELECT password_hash FROM users WHERE id = 1")
        row = cursor.fetchone()
    
    if not row:
        raise HTTPException(status_code=500, detail="System not initialized")
    
    if not verify_password(req.old_password, row[0]):
        raise HTTPException(status_code=401, detail="Invalid current password")
    
    # Validate new password (8-72 UTF-8 bytes for bcrypt, per ADR-010)
    pass_bytes = len(req.new_password.encode("utf-8"))
    if pass_bytes < 8 or pass_bytes > 72:
        raise HTTPException(status_code=400, detail="Password must be 8-72 bytes")
    
    # Hash new password
    new_hash = hash_password(req.new_password)
    
    # Update in database via serial write queue
    now_ms = int(time() * 1000)

    def _update_password():
        db_module.write_connection.execute(
            "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = 1",
            (new_hash, now_ms)
        )
        db_module.write_connection.commit()

    await db_module.execute_write(_update_password)
    
    logger.info(f"Password changed for user: {username}")
    
    return {"success": True}
