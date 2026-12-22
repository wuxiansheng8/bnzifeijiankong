"""
Repository for price anomaly alert states (price_alert_state table).
"""

import sqlite3
import time
from typing import List, Optional
import app.db as db_module


class PriceAlertsRepository:
    """CRUD operations for price_alert_state"""

    @staticmethod
    def get_triggered(conn: sqlite3.Connection) -> List[dict]:
        """Return currently active triggered price alerts (not dismissed)."""
        cursor = conn.execute("""
            SELECT * FROM price_alert_state
            WHERE status = 'triggered'
            ORDER BY fired_at DESC
        """)
        return [dict(row) for row in cursor.fetchall()]

    @staticmethod
    def get_all_states(conn: sqlite3.Connection) -> List[dict]:
        """Return all price_alert_state rows for in-memory cooldown checks."""
        cursor = conn.execute("SELECT * FROM price_alert_state")
        return [dict(row) for row in cursor.fetchall()]

    @staticmethod
    def upsert_triggered(
        symbol: str,
        direction: str,
        window_minutes: int,
        base_price: float,
        trigger_price: float,
        change_pct: float,
        threshold: float,
        fired_at: int,
        rule_key: str = "",
        auto_commit: bool = True,
    ) -> None:
        resolved_key = rule_key or ("daily" if window_minutes <= 0 else f"m{int(window_minutes)}")
        db_module.write_connection.execute("""
            INSERT INTO price_alert_state (
                symbol, direction, rule_key, status, window_minutes,
                base_price, trigger_price, change_pct, threshold,
                fired_at, dismissed_at, updated_at
            ) VALUES (?, ?, ?, 'triggered', ?, ?, ?, ?, ?, ?, NULL, ?)
            ON CONFLICT(symbol, direction, rule_key) DO UPDATE SET
                status = 'triggered',
                window_minutes = excluded.window_minutes,
                base_price = excluded.base_price,
                trigger_price = excluded.trigger_price,
                change_pct = excluded.change_pct,
                threshold = excluded.threshold,
                fired_at = excluded.fired_at,
                dismissed_at = NULL,
                updated_at = excluded.updated_at
        """, (
            symbol, direction, resolved_key, window_minutes,
            base_price, trigger_price, change_pct, threshold,
            fired_at, fired_at,
        ))
        if auto_commit:
            db_module.write_connection.commit()

    @staticmethod
    def dismiss_one(
        symbol: str,
        direction: Optional[str] = None,
        rule_key: Optional[str] = None,
    ) -> int:
        now = int(time.time() * 1000)
        clauses = ["symbol = ?", "status = 'triggered'"]
        params: list = [now, now, symbol]
        if direction:
            clauses.append("direction = ?")
            params.append(direction)
        if rule_key:
            clauses.append("rule_key = ?")
            params.append(rule_key)
        cursor = db_module.write_connection.execute(
            f"UPDATE price_alert_state SET status = 'dismissed', dismissed_at = ?, updated_at = ? "
            f"WHERE {' AND '.join(clauses)}",
            tuple(params),
        )
        db_module.write_connection.commit()
        return cursor.rowcount

    @staticmethod
    def dismiss_all() -> int:
        now = int(time.time() * 1000)
        cursor = db_module.write_connection.execute("""
            UPDATE price_alert_state
            SET status = 'dismissed', dismissed_at = ?, updated_at = ?
            WHERE status = 'triggered'
        """, (now, now))
        db_module.write_connection.commit()
        return cursor.rowcount

    @staticmethod
    def cleanup_old(days: int = 7) -> int:
        cutoff = int(time.time() * 1000) - (days * 86400 * 1000)
        cursor = db_module.write_connection.execute(
            "DELETE FROM price_alert_state WHERE status = 'dismissed' AND updated_at < ?",
            (cutoff,),
        )
        db_module.write_connection.commit()
        return cursor.rowcount
