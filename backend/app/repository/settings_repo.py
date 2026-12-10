import sqlite3
import time
from typing import Optional
from loguru import logger
import app.db as db_module


class SettingsRepository:
    """Repository for global settings (single row, id=1)"""
    
    @staticmethod
    def get(conn: sqlite3.Connection) -> Optional[dict]:
        """Get settings row"""
        cursor = conn.execute("SELECT * FROM settings WHERE id = 1")
        row = cursor.fetchone()
        return dict(row) if row else None
    
    @staticmethod
    def update(updates: dict) -> None:
        """
        Update settings fields (via write queue).
        updates: dict of column_name -> value
        """
        if not updates:
            return
        
        updates["updated_at"] = int(time.time() * 1000)
        
        # Build SET clause
        set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values())
        
        sql = f"UPDATE settings SET {set_clause} WHERE id = 1"
        
        db_module.write_connection.execute(sql, values)
        db_module.write_connection.commit()
        
        logger.info(f"Settings updated: {list(updates.keys())}")
