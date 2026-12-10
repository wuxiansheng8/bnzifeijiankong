import sqlite3
import time
from typing import List
from loguru import logger
import app.db as db_module


class AccountBalanceRepository:
    """Repository for account balance snapshots"""
    
    @staticmethod
    def upsert_balance(account_id: str, balance: dict):
        """Update or insert account balance snapshot"""
        now = int(time.time() * 1000)
        
        db_module.write_connection.execute("""
            INSERT OR REPLACE INTO account_latest (
                account_id, total_wallet_balance, total_unrealized_profit,
                available_balance, total_margin_balance, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
        """, (
            account_id, balance["total_wallet_balance"],
            balance["total_unrealized_profit"], balance["available_balance"],
            balance["total_margin_balance"], now
        ))
        
        db_module.write_connection.commit()
    
    @staticmethod
    def get_all_balances(conn: sqlite3.Connection) -> List[dict]:
        """Get all account balances"""
        cursor = conn.execute("""
            SELECT * FROM account_latest
            ORDER BY account_id
        """)
        
        return [dict(row) for row in cursor.fetchall()]
    
    @staticmethod
    def get_balance(conn: sqlite3.Connection, account_id: str) -> dict | None:
        """Get balance for a specific account"""
        cursor = conn.execute("""
            SELECT * FROM account_latest
            WHERE account_id = ?
        """, (account_id,))
        
        row = cursor.fetchone()
        return dict(row) if row else None
