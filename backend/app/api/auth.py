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

# Rate limiting: 5 attempts per 15 minutes per username
login_attempts = defaultdict(list)


class LoginRequest(BaseModel):
    username: str
    password: str


class PasswordChangeRequest(BaseModel):
    old_password: str
    new_password: str


def check_rate_limit(username: str) -> bool:
    """Check if login attempts exceeded (5 per 15 minutes)"""
    now = time()
    cutoff = now - 900  # 15 minutes
    
    # Clean old attempts
    login_attempts[username] = [t for t in login_attempts[username] if t > cutoff]
    
    if len(login_attempts[username]) >= 5:
        return False
    
    login_attempts[username].append(now)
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
    
    # Validate new password (8-72 bytes for bcrypt)
    if len(req.new_password) < 8 or len(req.new_password) > 72:
        raise HTTPException(status_code=400, detail="Password must be 8-72 characters")
    
    # Hash new password
    new_hash = hash_password(req.new_password)
    
    # Update in database
    import time
    db_module.write_connection.execute(
        "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = 1",
        (new_hash, int(time.time() * 1000))
    )
    db_module.write_connection.commit()
    
    logger.info(f"Password changed for user: {username}")
    
    return {"success": True}
