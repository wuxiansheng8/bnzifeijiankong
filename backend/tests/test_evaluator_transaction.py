"""
Integration test: Evaluator transaction rollback on alert insert failure.
Verify that if insert_alert fails, alert_state is also rolled back.
"""

import pytest
import tempfile
import time
from unittest.mock import patch, MagicMock


def test_evaluator_transaction_rollback(temp_db):
    """Test that alert_state rolls back if insert_alert fails"""
    import sqlite3
    import app.db as db_module
    from app.repository.alerts_repo import AlertsRepository
    
    # Setup database with schema
    conn = sqlite3.connect(temp_db)
    conn.execute("PRAGMA foreign_keys=ON")
    
    # Create minimal schema
    conn.execute("""
        CREATE TABLE alert_state (
            symbol TEXT NOT NULL,
            kind TEXT NOT NULL,
            funding_time INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'breached',
            fired_at INTEGER NOT NULL,
            recovered_at INTEGER,
            last_rate REAL NOT NULL,
            ok_sent INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (symbol, kind, funding_time)
        )
    """)
    
    conn.execute("""
        CREATE TABLE alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            rate REAL NOT NULL,
            interval_hours INTEGER NOT NULL,
            threshold REAL NOT NULL,
            kind TEXT NOT NULL,
            alert_type TEXT NOT NULL,
            channels TEXT NOT NULL,
            funding_time INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)
    
    conn.commit()
    conn.close()
    
    # Set global write_connection
    original_conn = db_module.write_connection
    db_module.write_connection = db_module.get_connection(temp_db, read_only=False)
    
    try:
        # Simulate evaluator transaction logic
        symbol = "BTCUSDT"
        kind = "neg"
        funding_time = 1700000000000
        now = int(time.time() * 1000)
        rate = -2.5
        
        # First, verify transaction works normally
        db_module.write_connection.execute("BEGIN IMMEDIATE")
        try:
            AlertsRepository.insert_alert_state(
                symbol, kind, funding_time, now, rate, auto_commit=False
            )
            AlertsRepository.insert_alert(
                symbol, rate, 8, -2.0, kind, "breach_neg", 
                '{"telegram":"ok"}', funding_time, now, auto_commit=False
            )
            db_module.write_connection.commit()
        except:
            db_module.write_connection.rollback()
            raise
        
        # Verify both records exist
        cursor = db_module.write_connection.execute("SELECT COUNT(*) FROM alert_state")
        assert cursor.fetchone()[0] == 1
        
        cursor = db_module.write_connection.execute("SELECT COUNT(*) FROM alerts")
        assert cursor.fetchone()[0] == 1
        
        # Now test rollback: force insert_alert to fail
        symbol2 = "ETHUSDT"
        funding_time2 = 1700001000000
        
        db_module.write_connection.execute("BEGIN IMMEDIATE")
        try:
            AlertsRepository.insert_alert_state(
                symbol2, kind, funding_time2, now, rate, auto_commit=False
            )
            
            # Force failure by using invalid rate type
            db_module.write_connection.execute("""
                INSERT INTO alerts (symbol, rate, interval_hours, threshold, kind,
                                    alert_type, channels, funding_time, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (symbol2, None, 8, -2.0, kind, "breach_neg",
                  '{}', funding_time2, now))  # rate=None will violate NOT NULL
            
            db_module.write_connection.commit()
        except Exception:
            db_module.write_connection.rollback()
            # This is expected
        
        # Verify alert_state was rolled back (still only 1 record from first transaction)
        cursor = db_module.write_connection.execute("SELECT COUNT(*) FROM alert_state")
        state_count = cursor.fetchone()[0]
        
        cursor = db_module.write_connection.execute("SELECT COUNT(*) FROM alerts")
        alert_count = cursor.fetchone()[0]
        
        # Both should still be 1 (second transaction rolled back)
        assert state_count == 1, f"Expected 1 alert_state, got {state_count}"
        assert alert_count == 1, f"Expected 1 alert, got {alert_count}"
    
    finally:
        # Cleanup
        db_module.write_connection.close()
        db_module.write_connection = original_conn


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
