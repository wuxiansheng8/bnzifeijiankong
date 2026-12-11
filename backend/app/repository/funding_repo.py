import sqlite3
import time
from typing import List, Optional
from loguru import logger
import app.db as db_module


class FundingRepository:
    """Repository for funding rate history"""
    
    @staticmethod
    def insert_snapshot(symbol: str, rate: float, interval_hours: int, ts: int,
                        mark: Optional[float] = None):
        """Insert funding rate & mark price snapshot"""
        db_module.write_connection.execute("""
            INSERT INTO funding_history (symbol, rate, mark, interval_hours, ts)
            VALUES (?, ?, ?, ?, ?)
        """, (symbol, rate, mark, interval_hours, ts))
        
        db_module.write_connection.commit()
    
    @staticmethod
    def bulk_insert_snapshots(snapshots: List[dict]):
        """Bulk insert funding rate & mark price snapshots"""
        if not snapshots:
            return

        normalized = [
            {
                "symbol": s["symbol"],
                "rate": s["rate"],
                "mark": s.get("mark"),
                "interval_hours": s["interval_hours"],
                "ts": s["ts"],
            }
            for s in snapshots
        ]
        
        db_module.write_connection.executemany("""
            INSERT INTO funding_history (symbol, rate, mark, interval_hours, ts)
            VALUES (:symbol, :rate, :mark, :interval_hours, :ts)
        """, normalized)
        
        db_module.write_connection.commit()
        logger.info(f"Inserted {len(normalized)} funding snapshots")
    
    @staticmethod
    def get_history(conn: sqlite3.Connection, symbol: str, 
                   hours: int = 168) -> List[dict]:
        """
        Get funding rate & mark price history for a symbol (default 7 days)
        """
        cutoff_ts = int(time.time() * 1000) - (hours * 3600 * 1000)
        
        cursor = conn.execute("""
            SELECT symbol, rate, mark, interval_hours, ts
            FROM funding_history
            WHERE symbol = ? AND ts >= ?
            ORDER BY ts ASC
        """, (symbol, cutoff_ts))
        
        return [dict(row) for row in cursor.fetchall()]
    
    @staticmethod
    def cleanup_old(days: int = 7):
        """Delete funding history older than N days"""
        cutoff_ts = int(time.time() * 1000) - (days * 86400 * 1000)
        
        cursor = db_module.write_connection.execute(
            "DELETE FROM funding_history WHERE ts < ?",
            (cutoff_ts,)
        )
        db_module.write_connection.commit()
        
        if cursor.rowcount > 0:
            logger.info(f"Cleaned up {cursor.rowcount} old funding records (>{days}d)")
