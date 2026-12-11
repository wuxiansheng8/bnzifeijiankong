import sqlite3
import time
from typing import List, Optional
from loguru import logger
import app.db as db_module


class AlertsRepository:
    """Repository for alerts and alert state management"""
    
    @staticmethod
    def insert_alert(symbol: str, rate: float, interval_hours: int,
                    threshold: float, kind: str, alert_type: str,
                    channels: str, funding_time: int, created_at: int,
                    auto_commit: bool = True):
        """Insert alert history record (commit controlled by caller)"""
        db_module.write_connection.execute("""
            INSERT INTO alerts (
                symbol, rate, interval_hours, threshold, kind, 
                alert_type, channels, funding_time, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (symbol, rate, interval_hours, threshold, kind, 
              alert_type, channels, funding_time, created_at))
        
        if auto_commit:
            db_module.write_connection.commit()
    
    @staticmethod
    def get_alerts(conn: sqlite3.Connection, limit: int = 100, 
                   offset: int = 0) -> tuple[List[dict], int]:
        """
        Get alerts history with pagination.
        Returns (items, total)
        """
        # Get total count
        cursor = conn.execute("SELECT COUNT(*) FROM alerts")
        total = cursor.fetchone()[0]
        
        # Get paginated results
        cursor = conn.execute("""
            SELECT symbol, rate, interval_hours, threshold, kind,
                   alert_type, channels, funding_time, created_at
            FROM alerts
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
        """, (limit, offset))
        
        items = [dict(row) for row in cursor.fetchall()]
        
        return items, total
    
    @staticmethod
    def cleanup_old(days: int = 90):
        """Delete alerts older than N days"""
        cutoff_ts = int(time.time() * 1000) - (days * 86400 * 1000)
        
        cursor = db_module.write_connection.execute(
            "DELETE FROM alerts WHERE created_at < ?",
            (cutoff_ts,)
        )
        db_module.write_connection.commit()
        
        if cursor.rowcount > 0:
            logger.info(f"Cleaned up {cursor.rowcount} old alerts (>{days}d)")
    
    # Alert state management
    
    @staticmethod
    def get_alert_state(conn: sqlite3.Connection, symbol: str, 
                       kind: str, funding_time: int) -> Optional[dict]:
        """Get alert state for deduplication"""
        cursor = conn.execute("""
            SELECT * FROM alert_state
            WHERE symbol = ? AND kind = ? AND funding_time = ?
        """, (symbol, kind, funding_time))
        
        row = cursor.fetchone()
        return dict(row) if row else None
    
    @staticmethod
    def insert_alert_state(symbol: str, kind: str, funding_time: int,
                          fired_at: int, last_rate: float, auto_commit: bool = True):
        """Insert new alert state (breach detected, commit controlled by caller)"""
        now = int(time.time() * 1000)
        
        db_module.write_connection.execute("""
            INSERT INTO alert_state (
                symbol, kind, funding_time, status, fired_at, 
                last_rate, ok_sent, updated_at
            ) VALUES (?, ?, ?, 'breached', ?, ?, 0, ?)
        """, (symbol, kind, funding_time, fired_at, last_rate, now))
        
        if auto_commit:
            db_module.write_connection.commit()
    
    @staticmethod
    def update_alert_state_recovered(symbol: str, kind: str, 
                                    funding_time: int, recovered_at: int,
                                    last_rate: float, auto_commit: bool = True):
        """Mark alert state as recovered (commit controlled by caller)"""
        now = int(time.time() * 1000)
        
        db_module.write_connection.execute("""
            UPDATE alert_state
            SET status = 'recovered', recovered_at = ?, 
                last_rate = ?, updated_at = ?
            WHERE symbol = ? AND kind = ? AND funding_time = ?
        """, (recovered_at, last_rate, now, symbol, kind, funding_time))
        
        if auto_commit:
            db_module.write_connection.commit()
    
    @staticmethod
    def mark_ok_sent(symbol: str, kind: str, funding_time: int) -> bool:
        """
        Atomic CAS: Mark ok_sent=1 if currently 0.
        Returns True if updated (rowcount==1), False if already sent.
        This prevents duplicate FlashDuty Ok messages.
        """
        cursor = db_module.write_connection.execute("""
            UPDATE alert_state
            SET ok_sent = 1, updated_at = ?
            WHERE symbol = ? AND kind = ? AND funding_time = ? AND ok_sent = 0
        """, (int(time.time() * 1000), symbol, kind, funding_time))
        
        db_module.write_connection.commit()
        
        return cursor.rowcount == 1
    
    @staticmethod
    def get_breached_alerts(conn: sqlite3.Connection) -> List[dict]:
        """Get all currently active breached alerts (for overview display; excludes expired cycles)."""
        now_ms = int(time.time() * 1000)
        cursor = conn.execute("""
            SELECT * FROM alert_state
            WHERE status = 'breached' AND funding_time > ?
            ORDER BY fired_at DESC
        """, (now_ms,))
        
        return [dict(row) for row in cursor.fetchall()]

    @staticmethod
    def get_all_states(conn: sqlite3.Connection, recovered_days: int = 7) -> List[dict]:
        """
        Get all active breached alerts plus recent recovered/dismissed states (within N days)
        for in-memory deduplication in evaluator loop.
        """
        cutoff_ts = int(time.time() * 1000) - (recovered_days * 86400 * 1000)
        cursor = conn.execute("""
            SELECT * FROM alert_state
            WHERE status = 'breached'
               OR (status IN ('recovered', 'dismissed', 'expired') AND updated_at >= ?)
        """, (cutoff_ts,))
        
        return [dict(row) for row in cursor.fetchall()]

    @staticmethod
    def expire_stale_breached(grace_sec: int = 60) -> int:
        """
        Mark breached alert_state rows whose funding_time has passed by at least grace_sec
        as 'expired' (60s grace avoids sub-second clock skew at settlement boundary).
        """
        now_ms = int(time.time() * 1000)
        cutoff_ft = now_ms - (grace_sec * 1000)
        cursor = db_module.write_connection.execute("""
            UPDATE alert_state
            SET status = 'expired', updated_at = ?
            WHERE status = 'breached' AND funding_time <= ?
        """, (now_ms, cutoff_ft))
        db_module.write_connection.commit()
        if cursor.rowcount > 0:
            logger.info(f"Expired {cursor.rowcount} stale breached alert_state rows")
        return cursor.rowcount

    @staticmethod
    def dismiss_alert_state(symbol: str, kind: Optional[str] = None,
                            funding_time: Optional[int] = None) -> int:
        """
        Mark breached alert_state row(s) as 'dismissed' (hides from UI while keeping
        cycle deduplication intact so evaluator will not re-alert in the same cycle).
        """
        now = int(time.time() * 1000)
        if kind is not None and funding_time is not None:
            cursor = db_module.write_connection.execute("""
                UPDATE alert_state
                SET status = 'dismissed', updated_at = ?
                WHERE symbol = ? AND kind = ? AND funding_time = ? AND status = 'breached'
            """, (now, symbol, kind, funding_time))
        else:
            cursor = db_module.write_connection.execute("""
                UPDATE alert_state
                SET status = 'dismissed', updated_at = ?
                WHERE symbol = ? AND status = 'breached'
            """, (now, symbol))
        db_module.write_connection.commit()
        return cursor.rowcount

    @staticmethod
    def dismiss_all_breached() -> int:
        """Mark all breached alert_state rows as 'dismissed' (clears overview card without re-alerting)."""
        now = int(time.time() * 1000)
        cursor = db_module.write_connection.execute("""
            UPDATE alert_state
            SET status = 'dismissed', updated_at = ?
            WHERE status = 'breached'
        """, (now,))
        db_module.write_connection.commit()
        return cursor.rowcount
    
    @staticmethod
    def get_pending_ok(conn: sqlite3.Connection, 
                       minutes_ago: int = 10) -> List[dict]:
        """
        Get alerts that need Ok to be sent (startup补扫).
        Returns alerts that were fired but ok_sent=0 within last N minutes.
        """
        cutoff_ts = int(time.time() * 1000) - (minutes_ago * 60 * 1000)
        
        cursor = conn.execute("""
            SELECT * FROM alert_state
            WHERE ok_sent = 0 AND fired_at >= ?
        """, (cutoff_ts,))
        
        return [dict(row) for row in cursor.fetchall()]
    
    @staticmethod
    def cleanup_old_states(days: int = 7):
        """Delete alert states older than N days (by updated_at)"""
        cutoff_ts = int(time.time() * 1000) - (days * 86400 * 1000)
        
        cursor = db_module.write_connection.execute(
            "DELETE FROM alert_state WHERE updated_at < ?",
            (cutoff_ts,)
        )
        db_module.write_connection.commit()
        
        if cursor.rowcount > 0:
            logger.info(f"Cleaned up {cursor.rowcount} old alert states (>{days}d)")
