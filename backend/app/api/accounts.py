from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Any, Dict, Optional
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
    permissions: Optional[Dict[str, Any]] = None


class AccountUpdate(BaseModel):
    label: Optional[str] = None
    api_key: Optional[str] = None
    api_secret: Optional[str] = None
    enabled: Optional[bool] = None
    permissions: Optional[Dict[str, Any]] = None


class AccountTestRequest(BaseModel):
    api_key: str
    api_secret: str


@router.get("/accounts")
async def list_accounts(username: str = Depends(require_auth)):
    """List all accounts (without decrypted keys)"""
    with get_read_conn(config.DB_PATH) as conn:
        accounts = AccountsRepository.list_all(conn)
    
    # Parse permissions JSON and normalize enabled to bool (SQLite stores 0/1)
    for acc in accounts:
        acc["enabled"] = bool(acc.get("enabled", 0))
        if acc.get("permissions"):
            try:
                acc["permissions"] = json.loads(acc["permissions"])
            except Exception:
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
    
    permissions_json = json.dumps(req.permissions) if req.permissions is not None else None

    account_id = await execute_write(
        AccountsRepository.create,
        label=req.label,
        api_key_enc=api_key_enc,
        api_key_nonce=api_key_nonce,
        api_secret_enc=api_secret_enc,
        api_secret_nonce=api_secret_nonce,
        api_key_mask=api_key_mask,
        permissions=permissions_json,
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

    if req.permissions is not None:
        updates["permissions"] = json.dumps(req.permissions)
    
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


async def _run_account_permission_test(api_key: str, api_secret: str) -> Dict[str, Any]:
    """
    Test Binance API key permissions against /sapi/v1/account/apiRestrictions
    with sub-account fallback to /fapi/v3/positionRisk + /fapi/v3/account.
    """
    from app.services.binance.rest import BinanceRESTClient

    client = BinanceRESTClient(api_key, api_secret)

    try:
        await client.align_clock()

        result: Dict[str, Any] = {
            "success": False,
            "permissions": {},
            "errors": [],
            "warnings": [],
        }

        # Try primary method: /sapi/v1/account/apiRestrictions
        try:
            restrictions = await client.get_api_restrictions()

            enable_reading = bool(restrictions.get("enableReading", False))
            enable_futures = bool(restrictions.get("enableFutures", False))
            enable_withdrawals = bool(restrictions.get("enableWithdrawals", False))
            ip_restrict = bool(restrictions.get("ipRestrict", False))

            result["permissions"] = restrictions

            # Hard blocks (§11.2)
            if not enable_reading:
                result["errors"].append("缺少查询权限 (enableReading)")

            if not enable_futures:
                result["errors"].append("缺少合约权限 (enableFutures)")

            if enable_withdrawals:
                result["errors"].append("严重风险：提现权限已开启，禁止保存")

            # Warnings
            if enable_futures and not enable_withdrawals:
                result["warnings"].append("合约权限已开启（读取持仓必需），请确认已关闭提现并绑定 IP 白名单")

            if not ip_restrict:
                result["warnings"].append("强烈建议绑定服务器 IP 白名单")

            if restrictions.get("enableSpotAndMarginTrading"):
                result["warnings"].append("建议关闭现货/杠杆交易权限")

            result["success"] = len(result["errors"]) == 0

        except Exception as e:
            # Fallback: Try futures endpoints directly (-2015 for sub-accounts)
            if "-2015" in str(e) or "sub-account" in str(e).lower():
                try:
                    await client.get_position_risk()
                    await client.get_account()

                    result["success"] = True
                    result["warnings"].append(
                        "子账户 Key 无法自动校验提现开关，但合约读取正常；请手动确认已在币安关闭提现权限。"
                    )
                    result["permissions"] = {
                        "method": "fallback",
                        "enableReading": True,
                        "enableFutures": True,
                        "enableWithdrawals": False,
                        "enableSpotAndMarginTrading": False,
                        "ipRestrict": True,
                    }
                except Exception as fallback_err:
                    result["errors"].append(f"合约接口检测失败：{str(fallback_err)}")
            else:
                result["errors"].append(f"权限检测失败：{str(e)}")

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
    finally:
        await client.close()


@router.post("/accounts/test")
async def test_account(req: AccountTestRequest, username: str = Depends(require_auth)):
    """Test Binance API key permissions without saving."""
    try:
        return await _run_account_permission_test(req.api_key, req.api_secret)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/accounts/{account_id}/test")
async def test_saved_account(account_id: str, username: str = Depends(require_auth)):
    """Re-test an existing saved account using its encrypted credentials and persist permissions."""
    with get_read_conn(config.DB_PATH) as conn:
        account = AccountsRepository.get_by_id(conn, account_id)

    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    try:
        cipher = AESCipher(config.MASTER_KEY_PATH)
        api_key = cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
        api_secret = cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])

        test_result = await _run_account_permission_test(api_key, api_secret)
        await execute_write(
            AccountsRepository.update,
            account_id,
            {"permissions": json.dumps(test_result)},
        )
        return test_result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
