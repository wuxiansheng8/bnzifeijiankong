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
from app.services.accounts import get_active_accounts_sync
from app.services.binance.rest import BinanceAPIError
from app.services.position_closer import (
    UnknownExecutionError,
    account_can_trade,
    cancel_single_open_order,
    close_position_limit,
    close_position_market,
    list_open_orders_for_accounts,
)


router = APIRouter()
config = load_settings()


class ClosePositionRequest(BaseModel):
    account_id: str
    symbol: str
    position_side: str = "BOTH"
    order_type: str = "MARKET"  # "MARKET" | "LIMIT"
    price: Optional[str] = None
    cancel_open_orders: bool = True
    expected_direction: Optional[str] = None  # "LONG" | "SHORT" from UI confirm dialog


class CancelOpenOrderRequest(BaseModel):
    account_id: str
    symbol: str
    order_id: str
    source: str = "standard"  # "standard" | "algo"


_account_can_trade = account_can_trade


@router.get("/positions")
async def get_positions(
    refresh: bool = Query(False),
    username: str = Depends(require_auth),
):
    """
    Get multi-account positions summary.
    When refresh=true (manual UI refresh button), triggers an immediate live Binance sync first.
    Returns: accounts with balances + positions, last sync time.
    """
    if refresh:
        sync_svc = get_active_accounts_sync()
        if sync_svc is not None:
            try:
                await sync_svc.sync_now()
            except Exception as e:
                logger.warning(f"On-demand positions refresh error: {e}")

    with get_read_conn(config.DB_PATH) as conn:
        # Use get_enabled (ORDER BY created_at ASC) to match WS broadcast order and prevent UI jumping
        accounts = AccountsRepository.get_enabled(conn)
        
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
            "last_error": acc.get("last_error"),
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
    Close a single futures position at MARKET or LIMIT price.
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

    order_type = (req.order_type or "MARKET").strip().upper()
    if order_type not in ("MARKET", "LIMIT"):
        raise HTTPException(status_code=400, detail="不支持的平仓类型")

    try:
        if order_type == "LIMIT":
            if req.price is None or not str(req.price).strip():
                raise HTTPException(status_code=400, detail="限价平仓必须填写委托价格")
            return await close_position_limit(
                account=account,
                symbol=req.symbol,
                price=str(req.price).strip(),
                position_side=req.position_side,
                operator=username,
                expected_direction=req.expected_direction,
            )
        return await close_position_market(
            account=account,
            symbol=req.symbol,
            position_side=req.position_side,
            cancel_open_orders=req.cancel_open_orders,
            operator=username,
            expected_direction=req.expected_direction,
        )
    except HTTPException:
        raise
    except LookupError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except UnknownExecutionError as e:
        audit_logger.warning(
            f"CLOSE_POSITION orderType={order_type} status=UNKNOWN_EXECUTION operator={username} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={req.symbol} positionSide={req.position_side} err={e}"
        )
        raise HTTPException(status_code=504, detail=str(e))
    except httpx.TimeoutException as e:
        audit_logger.warning(
            f"CLOSE_POSITION orderType={order_type} status=UNKNOWN_TIMEOUT operator={username} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={req.symbol} positionSide={req.position_side} err={e}"
        )
        raise HTTPException(
            status_code=504,
            detail="平仓请求超时，订单可能已成交或已挂出，请立即刷新页面或到币安 App 确认",
        )
    except BinanceAPIError as e:
        if e.is_unknown_outcome:
            audit_logger.warning(
                f"CLOSE_POSITION orderType={order_type} status=UNKNOWN_EXECUTION operator={username} "
                f"account={account['label']} account_id={account['id']} "
                f"symbol={req.symbol} positionSide={req.position_side} code={e.code} msg={e.msg}"
            )
            raise HTTPException(
                status_code=504,
                detail=f"币安返回执行结果未知（{e}），订单可能已成交或已挂出，请立即刷新页面或到币安 App 确认",
            )
        audit_logger.warning(
            f"CLOSE_POSITION orderType={order_type} status=REJECTED operator={username} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={req.symbol} positionSide={req.position_side} code={e.code} msg={e.msg}"
        )
        if e.code == -2015:
            detail = f"币安拒绝下单（-2015）：请确认该 API Key 已开启「允许合约」并已绑定本服务器 IP 白名单（{e.msg}）"
        else:
            detail = f"币安下单失败 ({e.code})：{e.msg}" if e.code is not None else f"币安下单失败：{e.msg}"
        raise HTTPException(status_code=400, detail=detail)
    except Exception as e:
        logger.error(f"Close position unexpected error: {e}")
        raise HTTPException(status_code=500, detail=f"平仓请求异常：{str(e)}")


@router.get("/open-orders")
async def get_open_orders(
    account_id: Optional[str] = Query(None),
    username: str = Depends(require_auth),
):
    """
    On-demand query of current open orders (standard + conditional/algo) across enabled accounts.
    Not polled in the 3s background sync loop to conserve Binance REST weight.
    """
    with get_read_conn(config.DB_PATH) as conn:
        enabled_accounts = AccountsRepository.get_enabled(conn)

    if account_id:
        enabled_accounts = [a for a in enabled_accounts if a["id"] == account_id]

    items, errors = await list_open_orders_for_accounts(enabled_accounts)
    return {
        "items": items,
        "total": len(items),
        "partial": len(errors) > 0,
        "errors": errors,
    }


@router.post("/open-orders/cancel")
async def cancel_open_order(req: CancelOpenOrderRequest, username: str = Depends(require_auth)):
    """Cancel a single standard or conditional/algo open order."""
    with get_read_conn(config.DB_PATH) as conn:
        account = AccountsRepository.get_by_id(conn, req.account_id)

    if not account:
        raise HTTPException(status_code=404, detail="账户不存在")

    if not _account_can_trade(account.get("permissions")):
        raise HTTPException(
            status_code=403,
            detail="该账户未开启合约权限，无法撤单；请先在全局设置检测权限，或直接到币安 App 操作",
        )

    try:
        return await cancel_single_open_order(
            account=account,
            symbol=req.symbol,
            order_id=req.order_id,
            source=req.source,
            operator=username,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except httpx.TimeoutException as e:
        audit_logger.warning(
            f"CANCEL_ORDER status=UNKNOWN_TIMEOUT operator={username} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={req.symbol} orderId={req.order_id} err={e}"
        )
        raise HTTPException(
            status_code=504,
            detail="撤单请求超时，挂单可能已撤销，请立即刷新页面或到币安 App 确认",
        )
    except BinanceAPIError as e:
        if e.is_unknown_outcome:
            audit_logger.warning(
                f"CANCEL_ORDER status=UNKNOWN_EXECUTION operator={username} "
                f"account={account['label']} account_id={account['id']} "
                f"symbol={req.symbol} orderId={req.order_id} code={e.code} msg={e.msg}"
            )
            raise HTTPException(
                status_code=504,
                detail=f"币安返回撤单结果未知（{e}），挂单可能已撤销，请立即刷新页面或到币安 App 确认",
            )
        audit_logger.warning(
            f"CANCEL_ORDER status=REJECTED operator={username} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={req.symbol} orderId={req.order_id} code={e.code} msg={e.msg}"
        )
        if e.code == -2015:
            detail = f"币安拒绝撤单（-2015）：请确认该 API Key 已开启「允许合约」并已绑定本服务器 IP 白名单（{e.msg}）"
        else:
            detail = f"撤单失败 ({e.code})：{e.msg}" if e.code is not None else f"撤单失败：{e.msg}"
        raise HTTPException(status_code=400, detail=detail)
    except Exception as e:
        logger.error(f"Cancel open order unexpected error: {e}")
        raise HTTPException(status_code=500, detail=f"撤单请求异常：{str(e)}")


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
