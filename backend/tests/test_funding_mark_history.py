"""
Unit tests for schema v4 migration (funding_history.mark) and /api/funding/history mark payload.
"""

import sqlite3
import time
import pytest
import app.db as db_module
from app.api import funding as funding_api
from app.repository.funding_repo import FundingRepository


def test_schema_v4_migration_adds_mark_column_to_legacy_funding_history(tmp_path):
    db_path = tmp_path / "legacy_v3.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL, note TEXT)"
        )
        conn.execute("INSERT INTO schema_version VALUES (1, 0, 'v1')")
        conn.execute("INSERT INTO schema_version VALUES (2, 0, 'v2')")
        conn.execute("INSERT INTO schema_version VALUES (3, 0, 'v3')")
        conn.execute("""
            CREATE TABLE funding_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                rate REAL NOT NULL,
                interval_hours INTEGER NOT NULL,
                ts INTEGER NOT NULL
            )
        """)
        conn.execute("INSERT INTO funding_history (symbol, rate, interval_hours, ts) VALUES ('BTCUSDT', -0.02, 8, 1700000000000)")
        conn.commit()

        db_module.init_schema(conn, "admin", "x")

        cols = {r[1] for r in conn.execute("PRAGMA table_info(funding_history)")}
        assert "mark" in cols

        # Legacy row retains NULL mark without error
        row = conn.execute("SELECT rate, mark FROM funding_history WHERE symbol='BTCUSDT'").fetchone()
        assert row[0] == -0.02
        assert row[1] is None

        ver = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert ver >= 4

        # Idempotent re-run
        db_module.init_schema(conn, "admin", "x")
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == ver
    finally:
        conn.close()


@pytest.mark.asyncio
async def test_funding_history_api_returns_mark_price(temp_db):
    original_conn = db_module.write_connection
    original_db_path = funding_api.config.DB_PATH

    db_module.write_connection = db_module.get_connection(temp_db, read_only=False)
    db_module.init_schema(db_module.write_connection, "admin", "$2b$12$dummyhash")
    funding_api.config.DB_PATH = temp_db

    try:
        now_ms = int(time.time() * 1000)
        FundingRepository.bulk_insert_snapshots([
            {"symbol": "IOTXUSDT", "rate": -0.41, "mark": 0.0035, "interval_hours": 1, "ts": now_ms - 120_000},
            {"symbol": "IOTXUSDT", "rate": -0.38, "mark": None, "interval_hours": 1, "ts": now_ms - 60_000},
        ])

        res = await funding_api.get_funding_history(symbol="IOTXUSDT", hours=24, username="admin")
        items = res["items"]
        assert len(items) == 2
        assert items[0]["rate"] == -0.41
        assert items[0]["mark"] == 0.0035
        assert items[1]["rate"] == -0.38
        assert items[1]["mark"] is None
    finally:
        funding_api.config.DB_PATH = original_db_path
        db_module.write_connection.close()
        db_module.write_connection = original_conn
