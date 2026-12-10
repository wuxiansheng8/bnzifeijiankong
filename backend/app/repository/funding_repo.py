import sqlite3
import time
from typing import List, Optional
from loguru import logger
import app.db as db_module


class FundingRepository:
    """Repository for funding rate history"""
    
    @staticmethod
    def insert_snapshot(symbol: str, rate: float, interval_hours: int, ts: int):
        """Insert funding rate snapshot"""
        db_module.write_connection.execute("""
            INSERT INTO funding_history (symbol, rate, interval_hours, ts)
            VALUES (?, ?, ?, ?)
        """, (symbol, rate, interval_hours, ts))
        
        db_module.write_connection.commit()
    
    @staticmethod
    def bulk_insert_snapshots(snapshots: List[dict]):
        """Bulk insert funding rate snapshots"""
        if not snapshots:
            return
        
        db_module.write_connection.executemany("""
            INSERT INTO funding_history (symbol, rate, interval_hours, ts)
            VALUES (:symbol, :rate, :interval_hours, :ts)
        """, snapshots)
        
        db_module.write_connection.commit()
        logger.info(f"Inserted {len(snapshots)} funding snapshots")
    
    @staticmethod
    def get_history(conn: sqlite3.Connection, symbol: str, 
                   hours: int = 168) -> List[dict]:
        """
        Get funding rate history for a symbol (default 7 days)
        """
        cutoff_ts = int(time.time() * 1000) - (hours * 3600 * 1000)
        
        cursor = conn.execute("""
            SELECT symbol, rate, interval_hours, ts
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
