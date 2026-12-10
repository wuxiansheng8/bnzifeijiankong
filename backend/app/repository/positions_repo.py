import sqlite3
import time
from typing import List
from loguru import logger
import app.db as db_module


class PositionsRepository:
    """Repository for position snapshots"""
    
    @staticmethod
    def upsert_positions(account_id: str, positions: List[dict]):
        """
        Replace all positions for an account (覆盖式).
        First delete all existing, then insert new.
        """
        # Delete existing positions for this account
        db_module.write_connection.execute(
            "DELETE FROM position_latest WHERE account_id = ?",
            (account_id,)
        )
        
        if not positions:
            db_module.write_connection.commit()
            return
        
        # Insert new positions
        now = int(time.time() * 1000)
        
        for pos in positions:
            db_module.write_connection.execute("""
                INSERT INTO position_latest (
                    account_id, symbol, position_side, position_amt,
                    entry_price, mark_price, liquidation_price,
                    unrealized_pnl, leverage, margin_type,
                    isolated_wallet, notional, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                account_id, pos["symbol"], pos["position_side"], 
                pos["position_amt"], pos["entry_price"], pos["mark_price"],
                pos.get("liquidation_price"), pos["unrealized_pnl"],
                pos["leverage"], pos["margin_type"],
                pos.get("isolated_wallet", 0), pos["notional"], now
            ))
        
        db_module.write_connection.commit()
    
    @staticmethod
    def get_all_positions(conn: sqlite3.Connection) -> List[dict]:
        """Get all current positions across all accounts"""
        cursor = conn.execute("""
            SELECT * FROM position_latest
            ORDER BY account_id, symbol
        """)
        
        return [dict(row) for row in cursor.fetchall()]
    
    @staticmethod
    def get_positions_by_account(conn: sqlite3.Connection, 
                                 account_id: str) -> List[dict]:
        """Get positions for a specific account"""
        cursor = conn.execute("""
            SELECT * FROM position_latest
            WHERE account_id = ?
            ORDER BY symbol
        """, (account_id,))
        
        return [dict(row) for row in cursor.fetchall()]
