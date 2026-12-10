import sqlite3
import time
from typing import List
from loguru import logger
import app.db as db_module


class TradesRepository:
    """Repository for trade history"""
    
    @staticmethod
    def bulk_upsert_trades(account_id: str, trades: List[dict]):
        """
        Bulk insert or ignore trades (UNIQUE constraint on account_id, trade_id)
        """
        if not trades:
            return
        
        inserted = 0
        for trade in trades:
            try:
                db_module.write_connection.execute("""
                    INSERT OR IGNORE INTO trade_history (
                        account_id, trade_id, symbol, side, position_side,
                        price, qty, quote_qty, realized_pnl, 
                        commission, trade_time
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    account_id, trade["trade_id"], trade["symbol"],
                    trade["side"], trade["position_side"], trade["price"],
                    trade["qty"], trade["quote_qty"], trade["realized_pnl"],
                    trade["commission"], trade["trade_time"]
                ))
                inserted += 1
            except Exception as e:
                logger.warning(f"Failed to insert trade {trade['trade_id']}: {e}")
        
        db_module.write_connection.commit()
        
        if inserted > 0:
            logger.info(f"Inserted {inserted} new trades for account {account_id}")
    
    @staticmethod
    def get_trades(conn: sqlite3.Connection, account_id: str = None,
                   limit: int = 50) -> List[dict]:
        """
        Get recent trades, optionally filtered by account
        """
        if account_id:
            cursor = conn.execute("""
                SELECT * FROM trade_history
                WHERE account_id = ?
                ORDER BY trade_time DESC
                LIMIT ?
            """, (account_id, limit))
        else:
            cursor = conn.execute("""
                SELECT * FROM trade_history
                ORDER BY trade_time DESC
                LIMIT ?
            """, (limit,))
        
        return [dict(row) for row in cursor.fetchall()]
    
    @staticmethod
    def cleanup_old(days: int = 90):
        """Delete trades older than N days"""
        cutoff_ts = int(time.time() * 1000) - (days * 86400 * 1000)
        
        cursor = db_module.write_connection.execute(
            "DELETE FROM trade_history WHERE trade_time < ?",
            (cutoff_ts,)
        )
        db_module.write_connection.commit()
        
        if cursor.rowcount > 0:
            logger.info(f"Cleaned up {cursor.rowcount} old trades (>{days}d)")
