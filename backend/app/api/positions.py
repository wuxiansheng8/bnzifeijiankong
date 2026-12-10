from fastapi import APIRouter, Depends, Query
from typing import Optional

from app.config import load_settings
from app.db import get_read_conn
from app.api.auth import require_auth
from app.repository.positions_repo import PositionsRepository
from app.repository.account_balance_repo import AccountBalanceRepository
from app.repository.trades_repo import TradesRepository
from app.repository.accounts_repo import AccountsRepository


router = APIRouter()
config = load_settings()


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
            "total_margin_balance": balance.get("total_margin_balance", 0.0),
            "available_balance": balance.get("available_balance", 0.0),
            "total_unrealized_profit": balance.get("total_unrealized_profit", 0.0),
            "positions": acc_positions
        })

    return {
        "updated_at": latest_sync,
        "accounts": result_accounts
    }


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
