from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Dict, List, Optional
import json
from loguru import logger

from app.config import load_settings
from app.db import get_read_conn, execute_write
from app.api.auth import require_auth
from app.repository.settings_repo import SettingsRepository
from app.security import AESCipher
from app.services.rules import normalize_interval_thresholds
from app.services.price_window import (
    format_price_window_label,
    normalize_price_alert_config,
    price_rule_key,
)


router = APIRouter()
config = load_settings()


class IntervalThresholdItem(BaseModel):
    enabled: bool = True
    neg: Optional[float] = None
    pos: Optional[float] = None


class PriceAlertRuleItem(BaseModel):
    id: str = "r1"
    mode: str = "rolling"  # "rolling" | "daily"
    window_minutes: int = 30
    enabled: bool = True
    up_threshold: Optional[float] = None
    down_threshold: Optional[float] = None
    cooldown_minutes: int = 5


class PriceAlertConfigItem(BaseModel):
    enabled: bool = False
    rules: Optional[List[PriceAlertRuleItem]] = None
    window_minutes: int = 30
    up_threshold: Optional[float] = None
    down_threshold: Optional[float] = None
    cooldown_minutes: int = 5


class SettingsResponse(BaseModel):
    neg_threshold: float
    pos_threshold: Optional[float]
    interval_thresholds: Dict[str, IntervalThresholdItem]
    price_alert_config: PriceAlertConfigItem
    recovery_ratio: float
    tg_enabled: bool
    tg_chat_id: Optional[str]
    tg_bot_token_masked: Optional[str]
    flashduty_enabled: bool
    flashduty_key_masked: Optional[str]
    fd_ok_delay_sec: int
    dnd_enabled: bool
    dnd_start: str
    dnd_end: str
    sync_interval_sec: int


class SettingsUpdate(BaseModel):
    neg_threshold: Optional[float] = None
    pos_threshold: Optional[float] = None
    interval_thresholds: Optional[Dict[str, IntervalThresholdItem]] = None
    price_alert_config: Optional[PriceAlertConfigItem] = None
    recovery_ratio: Optional[float] = None
    tg_enabled: Optional[bool] = None
    tg_bot_token: Optional[str] = None
    tg_chat_id: Optional[str] = None
    flashduty_enabled: Optional[bool] = None
    flashduty_key: Optional[str] = None
    flashduty_integration_key: Optional[str] = None
    fd_ok_delay_sec: Optional[int] = None
    dnd_enabled: Optional[bool] = None
    dnd_start: Optional[str] = None
    dnd_end: Optional[str] = None
    sync_interval_sec: Optional[int] = None


@router.get("/settings", response_model=SettingsResponse)
async def get_settings(username: str = Depends(require_auth)):
    """
    Get global settings with sensitive fields masked.
    """
    cipher = AESCipher(config.MASTER_KEY_PATH)
    
    with get_read_conn(config.DB_PATH) as conn:
        settings = SettingsRepository.get(conn)
    
    if not settings:
        raise HTTPException(status_code=500, detail="Settings not initialized")
    
    # Mask sensitive fields
    tg_token_masked = None
    if settings.get("tg_bot_token_enc"):
        try:
            token = cipher.decrypt(settings["tg_bot_token_enc"], settings["tg_bot_token_nonce"])
            tg_token_masked = token[:10] + "..." if len(token) > 10 else "***"
        except Exception as e:
            logger.warning(f"Failed to decrypt TG token: {e}")
    
    fd_key_masked = None
    if settings.get("flashduty_key_enc"):
        try:
            key = cipher.decrypt(settings["flashduty_key_enc"], settings["flashduty_key_nonce"])
            fd_key_masked = key[:10] + "..." if len(key) > 10 else "***"
        except Exception as e:
            logger.warning(f"Failed to decrypt FD key: {e}")
    
    interval_thresholds = normalize_interval_thresholds(
        settings.get("interval_thresholds"),
        fallback_neg=settings["neg_threshold"],
        fallback_pos=settings.get("pos_threshold"),
    )
    price_alert_config = normalize_price_alert_config(settings.get("price_alert_config"))

    return {
        "neg_threshold": settings["neg_threshold"],
        "pos_threshold": settings.get("pos_threshold"),
        "interval_thresholds": interval_thresholds,
        "price_alert_config": price_alert_config,
        "recovery_ratio": settings["recovery_ratio"],
        "tg_enabled": bool(settings["tg_enabled"]),
        "tg_chat_id": settings.get("tg_chat_id"),
        "tg_bot_token_masked": tg_token_masked,
        "flashduty_enabled": bool(settings["flashduty_enabled"]),
        "flashduty_key_masked": fd_key_masked,
        "fd_ok_delay_sec": settings["fd_ok_delay_sec"],
        "dnd_enabled": bool(settings["dnd_enabled"]),
        "dnd_start": settings["dnd_start"],
        "dnd_end": settings["dnd_end"],
        "sync_interval_sec": settings["sync_interval_sec"]
    }


@router.put("/settings")
async def update_settings(req: SettingsUpdate, username: str = Depends(require_auth)):
    """
    Update global settings.
    Encrypts sensitive fields before storage.
    """
    cipher = AESCipher(config.MASTER_KEY_PATH)
    
    updates = {}
    
    # Simple fields - use model_fields_set to detect explicit submission
    if "neg_threshold" in req.model_fields_set and req.neg_threshold is not None:
        updates["neg_threshold"] = req.neg_threshold
    if "pos_threshold" in req.model_fields_set:
        updates["pos_threshold"] = req.pos_threshold  # Allow None to disable
    if "interval_thresholds" in req.model_fields_set and req.interval_thresholds is not None:
        normalized = normalize_interval_thresholds(
            {k: v.model_dump() for k, v in req.interval_thresholds.items()}
        )
        updates["interval_thresholds"] = json.dumps(normalized)
        # interval_thresholds 为唯一权威配置源；此处同步 8h 到旧列仅用于兼容历史 schema（neg_threshold 为 NOT NULL，留空时保留旧值）
        cfg_8h = normalized.get("8")
        if cfg_8h:
            if cfg_8h.get("neg") is not None:
                updates["neg_threshold"] = cfg_8h["neg"]
            updates["pos_threshold"] = cfg_8h.get("pos")
    if "price_alert_config" in req.model_fields_set and req.price_alert_config is not None:
        if req.price_alert_config.rules:
            seen_keys: set[str] = set()
            for r_item in req.price_alert_config.rules:
                r_mode = "daily" if (r_item.mode or "").strip().lower() == "daily" else "rolling"
                r_win = 0 if r_mode == "daily" else max(1, min(1440, int(r_item.window_minutes)))
                r_key = price_rule_key(r_mode, r_win)
                if r_key in seen_keys:
                    dup_label = format_price_window_label(r_win, r_mode)
                    raise HTTPException(
                        status_code=400,
                        detail=f"价格异动规则存在重复的观察窗口（{dup_label}），请合并或修改",
                    )
                seen_keys.add(r_key)
        raw_price_dump = req.price_alert_config.model_dump(exclude_unset=True)
        raw_price_dump.setdefault("enabled", req.price_alert_config.enabled)
        if req.price_alert_config.rules is not None:
            raw_price_dump["rules"] = [
                {
                    "id": item.id,
                    "mode": item.mode,
                    "window_minutes": item.window_minutes,
                    "enabled": item.enabled,
                    "up_threshold": item.up_threshold,
                    "down_threshold": item.down_threshold,
                    "cooldown_minutes": item.cooldown_minutes,
                }
                for item in req.price_alert_config.rules
            ]
        normalized_price = normalize_price_alert_config(raw_price_dump)
        updates["price_alert_config"] = json.dumps(normalized_price)
    if "recovery_ratio" in req.model_fields_set:
        updates["recovery_ratio"] = req.recovery_ratio
    if "tg_enabled" in req.model_fields_set:
        updates["tg_enabled"] = 1 if req.tg_enabled else 0
    if "tg_chat_id" in req.model_fields_set:
        updates["tg_chat_id"] = req.tg_chat_id
    if "flashduty_enabled" in req.model_fields_set:
        updates["flashduty_enabled"] = 1 if req.flashduty_enabled else 0
    if "fd_ok_delay_sec" in req.model_fields_set:
        updates["fd_ok_delay_sec"] = req.fd_ok_delay_sec
    if "dnd_enabled" in req.model_fields_set:
        updates["dnd_enabled"] = 1 if req.dnd_enabled else 0
    if "dnd_start" in req.model_fields_set:
        updates["dnd_start"] = req.dnd_start
    if "dnd_end" in req.model_fields_set:
        updates["dnd_end"] = req.dnd_end
    if "sync_interval_sec" in req.model_fields_set:
        updates["sync_interval_sec"] = req.sync_interval_sec
    
    # Encrypted fields
    if req.tg_bot_token is not None:
        enc, nonce = cipher.encrypt(req.tg_bot_token)
        updates["tg_bot_token_enc"] = enc
        updates["tg_bot_token_nonce"] = nonce
    
    raw_fd_key = req.flashduty_key if req.flashduty_key is not None else req.flashduty_integration_key
    if raw_fd_key is not None:
        # Support pasting full webhook URL, extract key
        key = raw_fd_key
        if "integration_key=" in key:
            key = key.split("integration_key=")[1].split("&")[0]
        
        enc, nonce = cipher.encrypt(key)
        updates["flashduty_key_enc"] = enc
        updates["flashduty_key_nonce"] = nonce
    
    if updates:
        await execute_write(SettingsRepository.update, updates)
    
    return {"success": True}


@router.post("/settings/test-telegram")
async def test_telegram(username: str = Depends(require_auth)):
    """
    Send test Telegram message.
    """
    from app.services.notifier.telegram import TelegramNotifier
    
    cipher = AESCipher(config.MASTER_KEY_PATH)
    
    with get_read_conn(config.DB_PATH) as conn:
        settings = SettingsRepository.get(conn)
    
    if not settings or not settings.get("tg_bot_token_enc"):
        raise HTTPException(status_code=400, detail="Telegram not configured")
    
    notifier = None
    try:
        token = cipher.decrypt(settings["tg_bot_token_enc"], settings["tg_bot_token_nonce"])
        chat_id = settings.get("tg_chat_id")
        
        if not chat_id:
            raise HTTPException(status_code=400, detail="Chat ID not configured")
        
        notifier = TelegramNotifier(token, chat_id)
        result = await notifier.test()
        
        if result.success:
            return {"success": True, "ok": True, "message": "Telegram 测试消息已发送"}
        else:
            return {"success": False, "ok": False, "error": result.error}
    
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if notifier is not None:
            await notifier.close()


@router.post("/settings/test-flashduty")
async def test_flashduty(username: str = Depends(require_auth)):
    """
    Send test FlashDuty message.
    """
    from app.services.notifier.flashduty import FlashDutyNotifier
    
    cipher = AESCipher(config.MASTER_KEY_PATH)
    
    with get_read_conn(config.DB_PATH) as conn:
        settings = SettingsRepository.get(conn)
    
    if not settings or not settings.get("flashduty_key_enc"):
        raise HTTPException(status_code=400, detail="FlashDuty not configured")
    
    notifier = None
    try:
        key = cipher.decrypt(settings["flashduty_key_enc"], settings["flashduty_key_nonce"])
        
        notifier = FlashDutyNotifier(key)
        result = await notifier.test()
        
        if result.success:
            return {"success": True, "ok": True, "message": "FlashDuty 测试告警已发送"}
        else:
            return {"success": False, "ok": False, "error": result.error}
    
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if notifier is not None:
            await notifier.close()
