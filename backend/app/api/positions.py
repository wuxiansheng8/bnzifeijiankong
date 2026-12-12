from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from typing import Optional
import json
import httpx
from loguru import logger

from app.config import load_settings
from app.db import get_read_conn
from app.logging_setup import audit_logger
from app.api.auth import require_auth
from app.repository.positions_repo import PositionsRepository
from app.repository.account_balance_repo import AccountBalanceRepository
from app.repository.trades_repo import TradesRepository
from app.repository.accounts_repo import AccountsRepository
from app.services.binance.rest import BinanceAPIError
from app.services.position_closer import close_position_market


router = APIRouter()
config = load_settings()


class ClosePositionRequest(BaseModel):
    account_id: str
    symbol: str
    position_side: str = "BOTH"
    cancel_open_orders: bool = True


def _account_can_trade(raw_permissions: object) -> bool:
    if not raw_permissions:
        return False
    if isinstance(raw_permissions, str):
        try:
            raw_permissions = json.loads(raw_permissions)
        except Exception:
            return False
    if isinstance(raw_permissions, dict):
        if raw_permissions.get("enableWithdrawals", False):
            return False
        return bool(raw_permissions.get("enableFutures", False))
    return False


@router.get("/positions")
async def get_positions(username: str = Depends(require_auth)):
    """
    Get multi-account positions summary.
    Returns: accounts with balances + positions, last sync time.
    """
    with get_read_conn(config.DB_PATH) as conn:
        # Get all accounts
        accounts = AccountsRepository.list_all(conn)
        
        # Get all balances
        balances = {b["account_id"]: b for b in AccountBalanceRepository.get_all_balances(conn)}
        
        # Get all positions
        positions = PositionsRepository.get_all_positions(conn)
        
        # Group positions by account
        positions_by_account = {}
        for pos in positions:
            acc_id = pos["account_id"]
            if acc_id not in positions_by_account:
                positions_by_account[acc_id] = []
            positions_by_account[acc_id].append(pos)
    
    # Build response (契约见开发文档 §8.2：updated_at + accounts[])
    result_accounts = []
    latest_sync = 0

    for acc in accounts:
        if not acc["enabled"]:
            continue

        acc_id = acc["id"]
        balance = balances.get(acc_id) or {}
        acc_positions = positions_by_account.get(acc_id, [])
        last_sync = acc.get("last_sync_at") or 0
        if last_sync and last_sync > latest_sync:
            latest_sync = last_sync

        result_accounts.append({
            "id": acc_id,
            "label": acc["label"],
            "last_sync_at": acc.get("last_sync_at"),
            "can_trade": _account_can_trade(acc.get("permissions")),
            "total_margin_balance": balance.get("total_margin_balance", 0.0),
            "available_balance": balance.get("available_balance", 0.0),
            "total_unrealized_profit": balance.get("total_unrealized_profit", 0.0),
            "positions": acc_positions
        })

    return {
        "updated_at": latest_sync,
        "accounts": result_accounts
    }


@router.post("/positions/close")
async def close_position(req: ClosePositionRequest, username: str = Depends(require_auth)):
    """
    Close a single futures position at MARKET price.
    Re-queries Binance for live positionAmt and handles One-Way / Hedge modes safely.
    """
    with get_read_conn(config.DB_PATH) as conn:
        account = AccountsRepository.get_by_id(conn, req.account_id)

    if not account:
        raise HTTPException(status_code=404, detail="账户不存在")

    if not _account_can_trade(account.get("permissions")):
        raise HTTPException(
            status_code=403,
            detail="该账户未检测到可用的合约交易权限，请先到「全局设置」点击该账户的「检测」确认已开启合约且关闭提现",
        )

    try:
        return await close_position_market(
            account=account,
            symbol=req.symbol,
            position_side=req.position_side,
            cancel_open_orders=req.cancel_open_orders,
            operator=username,
        )
    except LookupError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except httpx.TimeoutException as e:
        audit_logger.warning(
            f"CLOSE_POSITION status=UNKNOWN_TIMEOUT operator={username} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={req.symbol} positionSide={req.position_side} err={e}"
        )
        raise HTTPException(
            status_code=504,
            detail="平仓请求超时，订单可能已成交，请立即刷新页面或到币安 App 确认持仓",
        )
    except BinanceAPIError as e:
        audit_logger.warning(
            f"CLOSE_POSITION status=REJECTED operator={username} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={req.symbol} positionSide={req.position_side} code={e.code} msg={e.msg}"
        )
        if e.code == -2015:
            detail = f"币安拒绝下单（-2015）：请确认该 API Key 已开启「允许合约」并已绑定本服务器 IP 白名单（{e.msg}）"
        else:
            detail = f"币安平仓失败 ({e.code})：{e.msg}" if e.code is not None else f"币安平仓失败：{e.msg}"
        raise HTTPException(status_code=400, detail=detail)
    except Exception as e:
        logger.error(f"Close position unexpected error: {e}")
        raise HTTPException(status_code=500, detail=f"平仓请求异常：{str(e)}")


@router.get("/trades")
async def get_trades(
    account_id: Optional[str] = Query(None),
    limit: int = Query(50, le=200),
    username: str = Depends(require_auth)
):
    """
    Get recent trades, optionally filtered by account.
    """
    with get_read_conn(config.DB_PATH) as conn:
        trades = TradesRepository.get_trades(conn, account_id, limit)

    return {"items": trades, "total": len(trades)}
