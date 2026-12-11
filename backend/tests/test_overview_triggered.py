"""
Unit tests for /api/overview triggered alert payload contract, expired-cycle filtering,
and dismiss/clear semantics (hides from UI without re-triggering in same cycle).
"""

import time
import pytest
import app.db as db_module
from app.api import alerts as alerts_api
from app.api import overview as overview_api
from app.repository.alerts_repo import AlertsRepository
from app.services.evaluator import AlertEvaluatorService
from app.services.registry import registry


@pytest.mark.asyncio
async def test_overview_triggered_enriches_filters_expired_and_dismisses(temp_db):
    original_conn = db_module.write_connection
    original_overview_db = overview_api.config.DB_PATH
    original_alerts_db = alerts_api.config.DB_PATH

    db_module.write_connection = db_module.get_connection(temp_db, read_only=False)
    db_module.init_schema(db_module.write_connection, "admin", "$2b$12$dummyhash")
    overview_api.config.DB_PATH = temp_db
    alerts_api.config.DB_PATH = temp_db

    try:
        now_ms = int(time.time() * 1000)
        future_ft = now_ms + 3600_000
        expired_ft = now_ms - 120_000  # > 60s grace period

        # 1. Active breached symbol present in live registry
        AlertsRepository.insert_alert_state("BARDUSDT", "neg", future_ft, now_ms - 10_000, -2.0)
        registry.update("BARDUSDT", -2.15, 0.0741, future_ft, 4)

        # 2. Active breached symbol absent from live registry (fallback to last_rate/funding_time)
        AlertsRepository.insert_alert_state("FALLBACKUSDT", "neg", future_ft, now_ms - 5_000, -2.5)

        # 3. Expired cycle breached symbol (should be excluded from overview)
        AlertsRepository.insert_alert_state("EXPIREDUSDT", "neg", expired_ft, now_ms - 3600_000, -3.0)

        res = await overview_api.get_overview(username="admin")
        triggered = {item["symbol"]: item for item in res["triggered"]}

        assert "EXPIREDUSDT" not in triggered
        assert "BARDUSDT" in triggered
        bard = triggered["BARDUSDT"]
        assert bard["rate"] == -2.15
        assert bard["mark"] == 0.0741
        assert bard["interval_hours"] == 4
        assert bard["next_funding_time"] == future_ft
        assert bard["funding_time"] == future_ft

        assert "FALLBACKUSDT" in triggered
        fb = triggered["FALLBACKUSDT"]
        assert fb["rate"] == -2.5
        assert fb["mark"] == 0.0
        assert fb["interval_hours"] == 8
        assert fb["next_funding_time"] == future_ft

        # 4. Dismiss single alert (BARDUSDT)
        d_res = await alerts_api.dismiss_triggered_alert(
            "BARDUSDT", kind="neg", funding_time=future_ft, username="admin"
        )
        assert d_res["success"] is True
        assert d_res["dismissed"] == 1

        res2 = await overview_api.get_overview(username="admin")
        syms2 = [item["symbol"] for item in res2["triggered"]]
        assert "BARDUSDT" not in syms2
        assert "FALLBACKUSDT" in syms2

        # 5. Dismissed alert must NOT re-trigger in the same funding cycle
        svc = AlertEvaluatorService()
        state_map = {
            (r["symbol"], r["kind"], r["funding_time"]): r
            for r in AlertsRepository.get_all_states(db_module.write_connection)
        }
        await svc.handle_breach(
            "BARDUSDT", -2.5, "neg", future_ft, 4, False,
            {"neg_threshold": -2.0, "tg_enabled": 1, "flashduty_enabled": 1},
            state_map,
        )
        assert svc.notifier_queue.empty(), "Dismissed alert must not re-alert in same cycle"

        # 6. Expire stale breached rows marks expired cycle as 'expired' (without touching active FALLBACKUSDT)
        expired_count = AlertsRepository.expire_stale_breached()
        assert expired_count == 1
        row = db_module.write_connection.execute(
            "SELECT status FROM alert_state WHERE symbol = 'EXPIREDUSDT'"
        ).fetchone()
        assert row["status"] == "expired"

        # 7. Clear all remaining triggered alerts (FALLBACKUSDT)
        c_res = await alerts_api.clear_triggered_alerts(username="admin")
        assert c_res["success"] is True
        assert c_res["dismissed"] == 1

        res3 = await overview_api.get_overview(username="admin")
        assert res3["triggered"] == []
    finally:
        overview_api.config.DB_PATH = original_overview_db
        alerts_api.config.DB_PATH = original_alerts_db
        db_module.write_connection.close()
        db_module.write_connection = original_conn
