from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
import json

from app.config import load_settings
from app.db import get_read_conn, execute_write
from app.api.auth import require_auth
from app.repository.accounts_repo import AccountsRepository
from app.security import AESCipher, mask_api_key


router = APIRouter()
config = load_settings()


class AccountCreate(BaseModel):
    label: str
    api_key: str
    api_secret: str


class AccountUpdate(BaseModel):
    label: Optional[str] = None
    api_key: Optional[str] = None
    api_secret: Optional[str] = None
    enabled: Optional[bool] = None


class AccountTestRequest(BaseModel):
    api_key: str
    api_secret: str


@router.get("/accounts")
async def list_accounts(username: str = Depends(require_auth)):
    """List all accounts (without decrypted keys)"""
    with get_read_conn(config.DB_PATH) as conn:
        accounts = AccountsRepository.list_all(conn)
    
    # Parse permissions JSON
    for acc in accounts:
        if acc.get("permissions"):
            try:
                acc["permissions"] = json.loads(acc["permissions"])
            except:
                acc["permissions"] = None
    
    return {"items": accounts}


@router.post("/accounts")
async def create_account(req: AccountCreate, username: str = Depends(require_auth)):
    """
    Create new account with encrypted credentials.
    """
    cipher = AESCipher(config.MASTER_KEY_PATH)
    
    # Encrypt credentials
    api_key_enc, api_key_nonce = cipher.encrypt(req.api_key)
    api_secret_enc, api_secret_nonce = cipher.encrypt(req.api_secret)
    api_key_mask = mask_api_key(req.api_key)
    
    account_id = await execute_write(
        AccountsRepository.create,
        label=req.label,
        api_key_enc=api_key_enc,
        api_key_nonce=api_key_nonce,
        api_secret_enc=api_secret_enc,
        api_secret_nonce=api_secret_nonce,
        api_key_mask=api_key_mask
    )
    
    return {"success": True, "id": account_id}


@router.put("/accounts/{account_id}")
async def update_account(
    account_id: str,
    req: AccountUpdate,
    username: str = Depends(require_auth)
):
    """Update account"""
    cipher = AESCipher(config.MASTER_KEY_PATH)
    
    updates = {}
    
    if req.label is not None:
        updates["label"] = req.label
    
    if req.enabled is not None:
        updates["enabled"] = 1 if req.enabled else 0
    
    if req.api_key is not None:
        api_key_enc, api_key_nonce = cipher.encrypt(req.api_key)
        updates["api_key_enc"] = api_key_enc
        updates["api_key_nonce"] = api_key_nonce
        updates["api_key_mask"] = mask_api_key(req.api_key)
    
    if req.api_secret is not None:
        api_secret_enc, api_secret_nonce = cipher.encrypt(req.api_secret)
        updates["api_secret_enc"] = api_secret_enc
        updates["api_secret_nonce"] = api_secret_nonce
    
    success = await execute_write(AccountsRepository.update, account_id, updates)
    
    if not success:
        raise HTTPException(status_code=404, detail="Account not found")
    
    return {"success": True}


@router.delete("/accounts/{account_id}")
async def delete_account(account_id: str, username: str = Depends(require_auth)):
    """Delete account (cascade deletes positions/trades)"""
    success = await execute_write(AccountsRepository.delete, account_id)
    
    if not success:
        raise HTTPException(status_code=404, detail="Account not found")
    
    return {"success": True}


@router.post("/accounts/test")
async def test_account(req: AccountTestRequest, username: str = Depends(require_auth)):
    """
    Test Binance API key permissions without saving.
    
    Per §11.2 criteria:
    - enableReading: true (required)
    - enableFutures: true (required)
    - enableWithdrawals: false (must NOT be true)
    - Warnings: ipRestrict, other permissions
    """
    from app.services.binance.rest import BinanceRESTClient
    
    client = BinanceRESTClient(req.api_key, req.api_secret)
    
    try:
        await client.align_clock()
        
        result = {
            "success": False,
            "permissions": {},
            "errors": [],
            "warnings": []
        }
        
        # Try primary method: /sapi/v1/account/apiRestrictions
        try:
            restrictions = await client.get_api_restrictions()
            
            enable_reading = restrictions.get("enableReading", False)
            enable_futures = restrictions.get("enableFutures", False)
            enable_withdrawals = restrictions.get("enableWithdrawals", False)
            ip_restrict = restrictions.get("ipRestrict", False)
            
            result["permissions"] = restrictions
            
            # Hard blocks (§11.2)
            if not enable_reading:
                result["errors"].append("Missing required permission: enableReading")
            
            if not enable_futures:
                result["errors"].append("Missing required permission: enableFutures")
            
            if enable_withdrawals:
                result["errors"].append("CRITICAL: Withdrawal permission is enabled (must be disabled)")
            
            # Warnings
            if enable_futures and not enable_withdrawals:
                result["warnings"].append("Futures permission enabled - ensure withdrawals are disabled and IP is restricted")
            
            if not ip_restrict:
                result["warnings"].append("Strongly recommended: Bind VPS IP whitelist")
            
            if restrictions.get("enableSpotAndMarginTrading"):
                result["warnings"].append("Consider disabling spot/margin trading permission")
            
            result["success"] = len(result["errors"]) == 0
        
        except Exception as e:
            # Fallback: Try futures endpoints directly (-2015 for sub-accounts)
            if "-2015" in str(e) or "sub-account" in str(e).lower():
                try:
                    await client.get_position_risk()
                    await client.get_account()
                    
                    result["success"] = True
                    result["warnings"].append(
                        "Cannot auto-verify withdrawal status (sub-account key). "
                        "Please manually confirm withdrawals are disabled in Binance."
                    )
                    result["permissions"] = {"method": "fallback", "futures_readable": True}
                
                except Exception as fallback_err:
                    result["errors"].append(f"Futures API test failed: {str(fallback_err)}")
            else:
                result["errors"].append(f"Permission check failed: {str(e)}")
        
        # 契约见开发文档 §8.2：扁平化给前端（valid + 各权限布尔 + messages）
        perms = result.get("permissions") or {}
        return {
            "valid": result["success"],
            "enableReading": bool(perms.get("enableReading", False)),
            "enableFutures": bool(perms.get("enableFutures", False)),
            "enableWithdrawals": bool(perms.get("enableWithdrawals", False)),
            "enableSpotAndMarginTrading": bool(perms.get("enableSpotAndMarginTrading", False)),
            "ipRestrict": bool(perms.get("ipRestrict", False)),
            "messages": list(result["errors"]) + list(result["warnings"]),
        }
    
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await client.close()
