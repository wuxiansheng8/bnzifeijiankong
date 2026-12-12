"""
Unit tests for v1.3.0 Price Anomaly Monitoring:
- Sliding price window calculation & DB hydration
- Pump/dump evaluation, cooldown deduplication, and dismiss/clear APIs
- Schema v5 migration
"""

import json
import time
import pytest
import app.db as db_module
from app.api import price_alerts as price_api
from app.repository.settings_repo import SettingsRepository
from app.services import price_evaluator as pe_mod
from app.services.evaluator import evaluator_service
from app.services.price_evaluator import PriceEvaluatorService
from app.services.price_window import PriceWindowStore, price_window_store
from app.services.registry import registry


def test_price_window_change_calculation():
    store = PriceWindowStore()
    t0 = 1_700_000_000_000
    store.record("BTCUSDT", 100.0, ts_ms=t0)
    store.record("BTCUSDT", 110.0, ts_ms=t0 + 15 * 60_000)
    store.record("BTCUSDT", 132.0, ts_ms=t0 + 30 * 60_000)

    chg = store.get_change("BTCUSDT", 132.0, window_minutes=30, now_ms=t0 + 30 * 60_000)
    assert chg is not None
    assert chg["base_price"] == 100.0
    assert round(chg["change_pct"], 2) == 32.0


def test_price_window_bisect_retention_and_prepend_hydration():
    store = PriceWindowStore(retention_minutes=60)
    # Retention is clamped to max(70, window + 10) = 70m
    assert store.retention_ms == 70 * 60_000

    now = int(time.time() * 1000)
    t_start = now - 90 * 60_000
    # Feed 90 minutes of 10s samples (540 points) -> oldest > 75m ago should be batch-trimmed
    for i in range(0, 90 * 6 + 1):
        ts = t_start + i * 10_000
        store.record("ETHUSDT", 1000.0 + i, ts_ms=ts)

    # Confirm oldest retained point is trimmed close to retention cutoff (not full 90m)
    assert len(store._ts["ETHUSDT"]) < 460

    # Verify O(log N) bisect lookup for 30m ago
    chg_30 = store.get_change("ETHUSDT", 2000.0, window_minutes=30, now_ms=now)
    assert chg_30 is not None
    assert abs((now - 30 * 60_000) - chg_30["base_ts"]) <= 10_000

    # Enlarge retention to 120m -> returns True, then prepend older rows from DB hydration
    assert store.set_retention_minutes(120) is True
    assert store.retention_ms == 130 * 60_000
    older_ts = now - 110 * 60_000
    loaded = store.hydrate_from_rows(
        iter([
            ("ETHUSDT", 500.0, older_ts),
            {"symbol": "ETHUSDT", "mark": 9999.0, "ts": now},  # newer than earliest live sample -> ignored
        ])
    )
    assert loaded == 1
    assert store._ts["ETHUSDT"][0] == older_ts
    assert store._prices["ETHUSDT"][0] == 500.0

    # Shrink retention back to 60m -> immediately trims older_ts
    assert store.set_retention_minutes(60) is False
    assert store._ts["ETHUSDT"][0] > older_ts


@pytest.mark.asyncio
async def test_price_evaluator_triggers_cooldown_and_dismiss(temp_db):
    original_conn = db_module.write_connection
    original_pe_db = pe_mod.config.DB_PATH
    original_api_db = price_api.config.DB_PATH

    db_module.write_connection = db_module.get_connection(temp_db, read_only=False)
    db_module.init_schema(db_module.write_connection, "admin", "$2b$12$dummyhash")
    pe_mod.config.DB_PATH = temp_db
    price_api.config.DB_PATH = temp_db

    # Drain any leftover queue items
    while not evaluator_service.notifier_queue.empty():
        evaluator_service.notifier_queue.get_nowait()

    try:
        # Enable price alert: 30m window, +30% / -30%, 5m cooldown
        SettingsRepository.update({
            "tg_enabled": 1,
            "flashduty_enabled": 1,
            "price_alert_config": json.dumps({
                "enabled": True,
                "window_minutes": 30,
                "up_threshold": 30.0,
                "down_threshold": -30.0,
                "cooldown_minutes": 5,
            }),
        })

        now_ms = int(time.time() * 1000)
        # Seed 30m ago prices
        price_window_store.record("PUMPUSDT", 1.0, ts_ms=now_ms - 30 * 60_000)
        price_window_store.record("DUMPUSDT", 1.0, ts_ms=now_ms - 30 * 60_000)
        price_window_store.record("FLATUSDT", 1.0, ts_ms=now_ms - 30 * 60_000)

        registry.update("PUMPUSDT", 0.01, 1.35, now_ms + 3600_000, 8)  # +35%
        registry.update("DUMPUSDT", -0.01, 0.65, now_ms + 3600_000, 8)  # -35%
        registry.update("FLATUSDT", 0.01, 1.05, now_ms + 3600_000, 8)  # +5%

        svc = PriceEvaluatorService()
        fired1 = await svc.evaluate_once()
        assert fired1 == 2

        # Second pass immediately inside 5m cooldown -> 0 fired
        fired2 = await svc.evaluate_once()
        assert fired2 == 0

        # Overview API returns both triggered items and 3 market items
        ov = await price_api.get_price_alerts_overview(window=30, username="admin")
        trig_syms = {t["symbol"] for t in ov["triggered"]}
        assert trig_syms == {"PUMPUSDT", "DUMPUSDT"}
        assert len(ov["items"]) == 3
        assert ov["items"][0]["symbol"] == "PUMPUSDT"

        # Dismiss one
        d_res = await price_api.dismiss_price_triggered("PUMPUSDT", direction="up", username="admin")
        assert d_res["dismissed"] == 1

        ov2 = await price_api.get_price_alerts_overview(window=30, username="admin")
        assert [t["symbol"] for t in ov2["triggered"]] == ["DUMPUSDT"]

        # Clear all
        c_res = await price_api.clear_price_triggered(username="admin")
        assert c_res["dismissed"] == 1

        ov3 = await price_api.get_price_alerts_overview(window=30, username="admin")
        assert ov3["triggered"] == []
    finally:
        while not evaluator_service.notifier_queue.empty():
            evaluator_service.notifier_queue.get_nowait()
        pe_mod.config.DB_PATH = original_pe_db
        price_api.config.DB_PATH = original_api_db
        db_module.write_connection.close()
        db_module.write_connection = original_conn
