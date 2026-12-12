import sqlite3
import uuid
import time
from typing import List, Optional
from loguru import logger
import app.db as db_module


class AccountsRepository:
    """Repository for Binance account management"""
    
    @staticmethod
    def list_all(conn: sqlite3.Connection) -> List[dict]:
        """Get all accounts"""
        cursor = conn.execute("""
            SELECT id, label, api_key_mask, permissions, enabled, 
                   last_sync_at, last_error, created_at, updated_at
            FROM accounts
            ORDER BY created_at DESC
        """)
        return [dict(row) for row in cursor.fetchall()]
    
    @staticmethod
    def get_by_id(conn: sqlite3.Connection, account_id: str) -> Optional[dict]:
        """Get account by ID"""
        cursor = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,))
        row = cursor.fetchone()
        return dict(row) if row else None
    
    @staticmethod
    def get_enabled(conn: sqlite3.Connection) -> List[dict]:
        """Get all enabled accounts"""
        cursor = conn.execute("""
            SELECT * FROM accounts WHERE enabled = 1
            ORDER BY created_at
        """)
        return [dict(row) for row in cursor.fetchall()]
    
    @staticmethod
    def create(label: str, api_key_enc: bytes, api_key_nonce: bytes,
               api_secret_enc: bytes, api_secret_nonce: bytes, 
               api_key_mask: str, permissions: Optional[str] = None) -> str:
        """Create new account and return ID"""
        account_id = str(uuid.uuid4())
        now = int(time.time() * 1000)
        
        db_module.write_connection.execute("""
            INSERT INTO accounts (
                id, label, api_key_enc, api_key_nonce, 
                api_secret_enc, api_secret_nonce, api_key_mask,
                permissions, enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        """, (account_id, label, api_key_enc, api_key_nonce, 
              api_secret_enc, api_secret_nonce, api_key_mask,
              permissions, now, now))
        
        db_module.write_connection.commit()
        logger.info(f"Account created: {label} ({account_id})")
        
        return account_id
    
    @staticmethod
    def update(account_id: str, updates: dict) -> bool:
        """Update account fields"""
        if not updates:
            return False
        
        updates["updated_at"] = int(time.time() * 1000)
        
        set_clause = ", ".join(f"{k} = ?" for k in updates.keys())
        values = list(updates.values()) + [account_id]
        
        cursor = db_module.write_connection.execute(
            f"UPDATE accounts SET {set_clause} WHERE id = ?",
            values
        )
        db_module.write_connection.commit()
        
        if cursor.rowcount > 0:
            logger.info(f"Account updated: {account_id}")
            return True
        return False
    
    @staticmethod
    def delete(account_id: str) -> bool:
        """Delete account (cascade deletes positions/trades)"""
        cursor = db_module.write_connection.execute(
            "DELETE FROM accounts WHERE id = ?",
            (account_id,)
        )
        db_module.write_connection.commit()
        
        if cursor.rowcount > 0:
            logger.info(f"Account deleted: {account_id}")
            return True
        return False
    
    @staticmethod
    def update_sync_status(account_id: str, last_sync_at: Optional[int], 
                          last_error: Optional[str] = None):
        """
        Update account sync timestamp and error status.
        When last_sync_at is None (sync failed), preserve the previous successful last_sync_at.
        """
        now = int(time.time() * 1000)
        if last_sync_at is None:
            db_module.write_connection.execute("""
                UPDATE accounts 
                SET last_error = ?, updated_at = ?
                WHERE id = ?
            """, (last_error, now, account_id))
        else:
            db_module.write_connection.execute("""
                UPDATE accounts 
                SET last_sync_at = ?, last_error = ?, updated_at = ?
                WHERE id = ?
            """, (last_sync_at, last_error, now, account_id))
        
        db_module.write_connection.commit()
