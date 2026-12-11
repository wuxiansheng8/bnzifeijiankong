"""
Unit tests for handle_recovery threshold persistence.
Verifies alerts.threshold stores settings threshold (not state['last_rate']),
and falls back to 0.0 if pos_threshold is cleared (None).
"""

import pytest
import app.db as db_module
from app.repository.alerts_repo import AlertsRepository
from app.services.evaluator import AlertEvaluatorService


@pytest.mark.asyncio
async def test_recovery_threshold_persists_settings_value_not_last_rate(temp_db):
    original_conn = db_module.write_connection
    db_module.write_connection = db_module.get_connection(temp_db, read_only=False)
    db_module.init_schema(db_module.write_connection, "admin", "$2b$12$dummyhash")

    try:
        svc = AlertEvaluatorService()
        ft = 1700000000000

        # 1. Negative breach at -5.5% with threshold -2.0%, then recover (2 consecutive frames)
        AlertsRepository.insert_alert_state("BTCUSDT", "neg", ft, 1699999000000, -5.5)
        neg_state = {"symbol": "BTCUSDT", "kind": "neg", "funding_time": ft, "status": "breached", "last_rate": -5.5}
        settings = {"neg_threshold": -2.0, "pos_threshold": None, "recovery_ratio": 0.75}

        await svc.handle_recovery("BTCUSDT", -1.2, "neg", ft, 8, neg_state, settings)
        await svc.handle_recovery("BTCUSDT", -1.1, "neg", ft, 8, neg_state, settings)

        # 2. Positive breach with pos_threshold subsequently cleared to None -> fallback 0.0
        AlertsRepository.insert_alert_state("ETHUSDT", "pos", ft, 1699999000000, 3.8)
        pos_state = {"symbol": "ETHUSDT", "kind": "pos", "funding_time": ft, "status": "breached", "last_rate": 3.8}
        await svc.handle_recovery("ETHUSDT", 1.0, "pos", ft, 8, pos_state, settings)
        await svc.handle_recovery("ETHUSDT", 0.9, "pos", ft, 8, pos_state, settings)

        rows = db_module.write_connection.execute(
            "SELECT symbol, alert_type, threshold FROM alerts ORDER BY id ASC"
        ).fetchall()
        by_sym = {r["symbol"]: dict(r) for r in rows}

        assert by_sym["BTCUSDT"]["alert_type"] == "recover"
        assert by_sym["BTCUSDT"]["threshold"] == -2.0
        assert by_sym["BTCUSDT"]["threshold"] != -5.5

        assert by_sym["ETHUSDT"]["alert_type"] == "recover"
        assert by_sym["ETHUSDT"]["threshold"] == 0.0
    finally:
        db_module.write_connection.close()
        db_module.write_connection = original_conn
