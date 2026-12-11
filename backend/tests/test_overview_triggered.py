"""
Unit tests for /api/overview triggered alert payload contract.
Ensures breached alert_state rows are enriched with rate, mark, interval_hours, and next_funding_time.
"""

import pytest
import app.db as db_module
from app.api import overview as overview_api
from app.repository.alerts_repo import AlertsRepository
from app.services.registry import registry


@pytest.mark.asyncio
async def test_overview_triggered_enriches_alert_state_with_live_and_fallback(temp_db):
    original_conn = db_module.write_connection
    original_db_path = overview_api.config.DB_PATH

    db_module.write_connection = db_module.get_connection(temp_db, read_only=False)
    db_module.init_schema(db_module.write_connection, "admin", "$2b$12$dummyhash")
    overview_api.config.DB_PATH = temp_db

    try:
        # 1. Breached symbol present in live registry
        AlertsRepository.insert_alert_state("BARDUSDT", "neg", 1700000000000, 1699999000000, -2.0)
        registry.update("BARDUSDT", -2.15, 0.0741, 1700000000000, 4)

        # 2. Breached symbol absent from live registry (fallback to alert_state.last_rate / funding_time)
        AlertsRepository.insert_alert_state("FALLBACKUSDT", "neg", 1700003600000, 1699998000000, -2.5)

        res = await overview_api.get_overview(username="admin")
        triggered = {item["symbol"]: item for item in res["triggered"]}

        assert "BARDUSDT" in triggered
        bard = triggered["BARDUSDT"]
        assert bard["rate"] == -2.15
        assert bard["mark"] == 0.0741
        assert bard["interval_hours"] == 4
        assert bard["next_funding_time"] == 1700000000000

        assert "FALLBACKUSDT" in triggered
        fb = triggered["FALLBACKUSDT"]
        assert fb["rate"] == -2.5
        assert fb["mark"] == 0.0
        assert fb["interval_hours"] == 8
        assert fb["next_funding_time"] == 1700003600000
    finally:
        overview_api.config.DB_PATH = original_db_path
        db_module.write_connection.close()
        db_module.write_connection = original_conn
