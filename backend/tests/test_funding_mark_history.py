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


@pytest.mark.asyncio
async def test_taker_flow_parses_buy_sell_net_and_handles_missing_spot():
    from unittest.mock import AsyncMock, patch
    from app.services.binance.rest import BinanceAPIError

    # 2 candles: quoteVol=1000, buyVol=650 -> sell=350, net=+300; quoteVol=500, buyVol=100 -> sell=400, net=-300
    raw_klines = [
        [1700000000000, "1.10", "1.25", "1.05", "1.20", "100", 1700003599999, "1000.0", 50, "65", "650.0", "0"],
        [1700003600000, "1.20", "1.22", "1.08", "1.12", "50", 1700007199999, "500.0", 25, "10", "100.0", "0"],
    ]
    parsed = funding_api.parse_taker_flow_klines(raw_klines)
    assert parsed["available"] is True
    assert parsed["items"][0]["o"] == 1.10
    assert parsed["items"][0]["h"] == 1.25
    assert parsed["items"][0]["l"] == 1.05
    assert parsed["items"][0]["c"] == 1.20
    assert parsed["items"][0]["buy"] == 650.0
    assert parsed["items"][0]["sell"] == 350.0
    assert parsed["items"][0]["net"] == 300.0
    assert parsed["items"][1]["net"] == -300.0
    assert parsed["summary"] == {"buy": 750.0, "sell": 750.0, "net": 0.0}

    # Test API with Futures valid and Spot returning -1121 (no spot pair)
    fake_client = AsyncMock()
    fake_client.get_futures_klines = AsyncMock(return_value=raw_klines)
    fake_client.get_spot_klines = AsyncMock(
        side_effect=BinanceAPIError(400, -1121, "Invalid symbol.")
    )
    fake_client.close = AsyncMock()

    funding_api._flow_cache.clear()
    with patch.object(funding_api, "BinanceRESTClient", return_value=fake_client):
        res = await funding_api.get_taker_flow(symbol="SKYAIUSDT", hours=48, username="admin")

    assert res["interval"] == "5m"
    assert res["futures"]["available"] is True
    assert len(res["futures"]["items"]) == 2
    assert res["spot"]["available"] is False
    assert "无此交易对" in res["spot"]["reason"]

    # Other 400 errors (e.g. -1100 invalid parameter) must NOT be mislabeled as "no spot pair"
    fake_client.get_spot_klines = AsyncMock(
        side_effect=BinanceAPIError(400, -1100, "Illegal characters")
    )
    funding_api._flow_cache.clear()
    with patch.object(funding_api, "BinanceRESTClient", return_value=fake_client):
        res2 = await funding_api.get_taker_flow(symbol="BTCUSDT", hours=168, username="admin")

    assert res2["interval"] == "15m"
    assert res2["spot"]["available"] is False
    assert "reason" not in res2["spot"]
    assert "现货数据拉取失败" in res2["spot"]["error"]

    # Empty klines -> available=False; hours=720 -> interval="1h" (720 candles, no truncation)
    assert funding_api.parse_taker_flow_klines([])["available"] is False
    fake_client.get_spot_klines = AsyncMock(return_value=raw_klines)
    funding_api._flow_cache.clear()
    with patch.object(funding_api, "BinanceRESTClient", return_value=fake_client):
        res3 = await funding_api.get_taker_flow(symbol="BTCUSDT", hours=720, username="admin")
    assert res3["interval"] == "1h"
