"""
Test database seed idempotency per §2.3 bullet 6.
Verify INSERT OR IGNORE doesn't overwrite existing password.
"""

import pytest
import sqlite3
import time


def test_seed_idempotent(temp_db):
    """Test that running seed twice doesn't overwrite changed password"""
    
    conn = sqlite3.connect(temp_db)
    conn.execute("PRAGMA foreign_keys=ON")
    
    # Create users table
    conn.execute("""
        CREATE TABLE users (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            username TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    
    # First seed (simulating install.sh)
    initial_username = "admin"
    initial_password = "initial_hash_123"
    now1 = int(time.time() * 1000)
    
    conn.execute(
        "INSERT OR IGNORE INTO users (id, username, password_hash, updated_at) VALUES (?, ?, ?, ?)",
        (1, initial_username, initial_password, now1)
    )
    conn.commit()
    
    # Verify inserted
    cursor = conn.execute("SELECT username, password_hash FROM users WHERE id = 1")
    row = cursor.fetchone()
    assert row[0] == initial_username
    assert row[1] == initial_password
    
    # Simulate user changing password
    new_password = "user_changed_hash_456"
    now2 = int(time.time() * 1000)
    
    conn.execute(
        "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = 1",
        (new_password, now2)
    )
    conn.commit()
    
    # Verify changed
    cursor = conn.execute("SELECT password_hash FROM users WHERE id = 1")
    row = cursor.fetchone()
    assert row[0] == new_password
    
    # Second seed (simulating restart/upgrade with same .env)
    # This should NOT overwrite due to OR IGNORE
    conn.execute(
        "INSERT OR IGNORE INTO users (id, username, password_hash, updated_at) VALUES (?, ?, ?, ?)",
        (1, initial_username, initial_password, now1)  # Same initial values
    )
    conn.commit()
    
    # Verify password is STILL the user-changed one
    cursor = conn.execute("SELECT password_hash FROM users WHERE id = 1")
    row = cursor.fetchone()
    assert row[0] == new_password  # NOT overwritten!
    
    conn.close()


def test_settings_seed_idempotent(temp_db):
    """Test that settings seed is also idempotent"""
    
    conn = sqlite3.connect(temp_db)
    conn.execute("PRAGMA foreign_keys=ON")
    
    # Create settings table
    conn.execute("""
        CREATE TABLE settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            neg_threshold REAL NOT NULL DEFAULT -2.0,
            pos_threshold REAL,
            updated_at INTEGER NOT NULL
        )
    """)
    
    # First seed
    now1 = int(time.time() * 1000)
    conn.execute(
        "INSERT OR IGNORE INTO settings (id, updated_at) VALUES (?, ?)",
        (1, now1)
    )
    conn.commit()
    
    # User modifies settings
    conn.execute(
        "UPDATE settings SET neg_threshold = -3.0, updated_at = ? WHERE id = 1",
        (int(time.time() * 1000),)
    )
    conn.commit()
    
    # Verify changed
    cursor = conn.execute("SELECT neg_threshold FROM settings WHERE id = 1")
    row = cursor.fetchone()
    assert row[0] == -3.0
    
    # Second seed (restart)
    conn.execute(
        "INSERT OR IGNORE INTO settings (id, updated_at) VALUES (?, ?)",
        (1, now1)
    )
    conn.commit()
    
    # Verify NOT overwritten
    cursor = conn.execute("SELECT neg_threshold FROM settings WHERE id = 1")
    row = cursor.fetchone()
    assert row[0] == -3.0  # Still user's value
    
    conn.close()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
