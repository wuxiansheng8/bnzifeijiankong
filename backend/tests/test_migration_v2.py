"""
Unit test for schema version 2 migration:
Ensures legacy v1 databases missing alert_state.updated_at are altered idempotently and backfilled.
"""

import sqlite3
from app import db


def test_v1_db_gets_updated_at_column_added_and_backfilled(tmp_path):
    db_path = tmp_path / "legacy_v1.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL, note TEXT)"
        )
        conn.execute("INSERT INTO schema_version VALUES (1, 0, 'v1')")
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
                PRIMARY KEY (symbol, kind, funding_time)
            )
        """)
        conn.execute(
            "INSERT INTO alert_state VALUES ('BTCUSDT','neg',1700000000000,'breached',1700000000000,NULL,-2.5,0)"
        )
        conn.execute(
            "INSERT INTO alert_state VALUES ('ETHUSDT','neg',1700000000000,'recovered',1700000000000,1700000500000,-1.0,1)"
        )
        conn.commit()

        db.init_schema(conn, "admin", "x")

        cols = {r[1] for r in conn.execute("PRAGMA table_info(alert_state)")}
        assert "updated_at" in cols

        btc_updated = conn.execute(
            "SELECT updated_at FROM alert_state WHERE symbol='BTCUSDT'"
        ).fetchone()[0]
        eth_updated = conn.execute(
            "SELECT updated_at FROM alert_state WHERE symbol='ETHUSDT'"
        ).fetchone()[0]
        assert btc_updated == 1700000000000
        assert eth_updated == 1700000500000

        ver = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert ver >= 2

        # Idempotent re-run should not raise
        db.init_schema(conn, "admin", "x")
        ver2 = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert ver2 == ver
    finally:
        conn.close()
