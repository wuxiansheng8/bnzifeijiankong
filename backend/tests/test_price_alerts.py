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


def test_compute_daily_anchors_bjt_before_and_after_8am():
    from datetime import datetime, timezone, timedelta
    from app.api.price_alerts import compute_daily_anchors_bjt

    bjt = timezone(timedelta(hours=8))

    # Before 08:00 BJT (2026-12-22 02:39): anchor_0 is 12-21 08:00, prior labels 12-20..12-17
    t_before = int(datetime(2026, 12, 22, 2, 39, tzinfo=bjt).timestamp() * 1000)
    anchors_before = compute_daily_anchors_bjt(t_before, days=5)
    assert [lbl for lbl, _ in anchors_before] == ["今日(08:00)", "12-20", "12-19", "12-18", "12-17"]
    assert anchors_before[0][1] == int(datetime(2026, 12, 21, 8, 0, tzinfo=bjt).timestamp() * 1000)

    # After 08:00 BJT (2026-12-22 14:00): anchor_0 is 12-22 08:00, prior labels 12-21..12-18
    t_after = int(datetime(2026, 12, 22, 14, 0, tzinfo=bjt).timestamp() * 1000)
    anchors_after = compute_daily_anchors_bjt(t_after, days=5)
    assert [lbl for lbl, _ in anchors_after] == ["今日(08:00)", "12-21", "12-20", "12-19", "12-18"]
    assert anchors_after[0][1] == int(datetime(2026, 12, 22, 8, 0, tzinfo=bjt).timestamp() * 1000)


@pytest.mark.asyncio
async def test_price_alerts_daily_5d_and_long_rolling_from_db(tmp_path):
    import sqlite3
    import time
    import app.db as db_module
    from app.db import init_schema
    from app.api import price_alerts as price_api
    from app.repository.funding_repo import FundingRepository
    from app.services.registry import registry

    db_file = str(tmp_path / "test_daily_5d.db")
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    init_schema(conn, "admin", "$2b$12$dummyhash")

    original_conn = db_module.write_connection
    original_api_db = price_api.config.DB_PATH
    db_module.write_connection = conn
    price_api.config.DB_PATH = db_file
    price_api._rolling_db_cache.clear()
    price_api._daily_anchor_cache = None

    try:
        now_ms = int(time.time() * 1000)
        anchors = price_api.compute_daily_anchors_bjt(now_ms, days=5)
        # Seed 08:00 snapshots for HOMEUSDT across all 5 anchors: 1.0 -> 1.1 -> 1.21 -> 1.0 -> 2.0 (live 2.2)
        anchor_prices = [2.0, 1.0, 1.21, 1.1, 1.0]
        for (_, ts_ms), px in zip(anchors, anchor_prices):
            FundingRepository.insert_snapshot("HOMEUSDT", 0.005, 4, ts_ms + 30_000, mark=px)

        # Also seed a 12h-ago snapshot for rolling 12h test
        FundingRepository.insert_snapshot("HOMEUSDT", 0.005, 4, now_ms - 12 * 3600_000 + 20_000, mark=1.6)
        registry.update("HOMEUSDT", 0.005, 2.2, now_ms + 3600_000, 4)

        # 1) Daily 5-day mode
        ov_daily = await price_api.get_price_alerts_overview(mode="daily", username="admin")
        assert ov_daily["mode"] == "daily"
        assert len(ov_daily["daily_columns"]) == 5
        home_daily = next(it for it in ov_daily["items"] if it["symbol"] == "HOMEUSDT")
        # d0: 2.2 vs 2.0 = +10%, d1: 2.0 vs 1.0 = +100%, d2: 1.0 vs 1.21 ≈ -17.36%, d3: 1.21 vs 1.1 = +10%, d4: 1.1 vs 1.0 = +10%
        assert home_daily["daily_changes"][0] == pytest.approx(10.0, abs=0.01)
        assert home_daily["daily_changes"][1] == pytest.approx(100.0, abs=0.01)
        assert home_daily["daily_changes"][2] == pytest.approx(-17.3554, abs=0.01)
        assert home_daily["daily_changes"][3] == pytest.approx(10.0, abs=0.01)
        assert home_daily["daily_changes"][4] == pytest.approx(10.0, abs=0.01)

        # 2) Rolling 12h mode (720m -> exceeds RAM retention -> uses indexed DB slice)
        ov_12h = await price_api.get_price_alerts_overview(window=720, mode="rolling", username="admin")
        assert ov_12h["mode"] == "rolling"
        home_12h = next(it for it in ov_12h["items"] if it["symbol"] == "HOMEUSDT")
        assert home_12h["base_price"] == pytest.approx(1.6, abs=0.001)
        assert home_12h["change_pct"] == pytest.approx(37.5, abs=0.01)
    finally:
        price_api._rolling_db_cache.clear()
        price_api._daily_anchor_cache = None
        price_api.config.DB_PATH = original_api_db
        conn.close()
        db_module.write_connection = original_conn


def test_normalize_price_alert_config_legacy_and_multi_rule():
    from app.services.price_window import normalize_price_alert_config

    # Legacy single-rule auto-migration
    legacy = normalize_price_alert_config({
        "enabled": True,
        "window_minutes": 60,
        "up_threshold": 25.0,
        "down_threshold": 20.0,  # positive input auto-converted to negative
        "cooldown_minutes": 15,
    })
    assert legacy["enabled"] is True
    assert len(legacy["rules"]) == 1
    assert legacy["rules"][0]["mode"] == "rolling"
    assert legacy["rules"][0]["window_minutes"] == 60
    assert legacy["rules"][0]["up_threshold"] == 25.0
    assert legacy["rules"][0]["down_threshold"] == -20.0
    assert legacy["window_minutes"] == 60

    # Multi-rule with rolling + daily + max cap (5)
    multi = normalize_price_alert_config({
        "enabled": True,
        "rules": [
            {"id": "a", "mode": "rolling", "window_minutes": 15, "enabled": True, "up_threshold": 15, "down_threshold": None, "cooldown_minutes": 10},
            {"id": "b", "mode": "daily", "window_minutes": 999, "enabled": True, "up_threshold": 40, "down_threshold": -30, "cooldown_minutes": 60},
            {"id": "c", "mode": "rolling", "window_minutes": 240, "enabled": False, "up_threshold": 35, "down_threshold": -35, "cooldown_minutes": 30},
            {"id": "d", "mode": "rolling", "window_minutes": 720, "enabled": True, "up_threshold": 45, "down_threshold": -40, "cooldown_minutes": 60},
            {"id": "e", "mode": "rolling", "window_minutes": 1440, "enabled": True, "up_threshold": 50, "down_threshold": -50, "cooldown_minutes": 120},
            {"id": "f", "mode": "rolling", "window_minutes": 5, "enabled": True, "up_threshold": 10, "down_threshold": -10, "cooldown_minutes": 5},
        ],
    })
    assert len(multi["rules"]) == 5
    assert multi["rules"][0]["down_threshold"] is None
    assert multi["rules"][1]["mode"] == "daily"
    assert multi["rules"][1]["window_minutes"] == 0
    assert multi["window_minutes"] == 15  # synced from first enabled rolling rule


@pytest.mark.asyncio
async def test_price_evaluator_multi_rule_rolling_and_daily(tmp_path):
    """Verify multi-rule evaluation fires independently for 15m (RAM), 4h (DB slice), and daily 08:00 (DB slice), and supports per-rule dismiss."""
    import json
    import sqlite3
    import time
    import app.db as db_module
    from app.db import init_schema
    from app.api import price_alerts as price_api
    from app.repository.funding_repo import FundingRepository
    from app.repository.settings_repo import SettingsRepository
    from app.services import price_evaluator as pe_mod
    from app.services.price_window import price_window_store
    from app.services.registry import registry

    db_file = str(tmp_path / "test_multi_rule.db")
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    init_schema(conn, "admin", "$2b$12$dummyhash")

    original_conn = db_module.write_connection
    original_pe_db = pe_mod.config.DB_PATH
    original_api_db = price_api.config.DB_PATH
    db_module.write_connection = conn
    pe_mod.config.DB_PATH = db_file
    price_api.config.DB_PATH = db_file

    async def fake_execute_write(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    original_exec_write = db_module.execute_write
    original_api_exec_write = price_api.execute_write
    db_module.execute_write = fake_execute_write
    price_api.execute_write = fake_execute_write

    svc = pe_mod.PriceEvaluatorService()
    try:
        cfg = {
            "enabled": True,
            "rules": [
                {"id": "r15", "mode": "rolling", "window_minutes": 15, "enabled": True, "up_threshold": 15.0, "down_threshold": -15.0, "cooldown_minutes": 15},
                {"id": "r240", "mode": "rolling", "window_minutes": 240, "enabled": True, "up_threshold": 30.0, "down_threshold": -30.0, "cooldown_minutes": 60},
                {"id": "rdaily", "mode": "daily", "window_minutes": 0, "enabled": True, "up_threshold": 40.0, "down_threshold": -40.0, "cooldown_minutes": 120},
            ],
        }
        SettingsRepository.update({"price_alert_config": json.dumps(cfg)})

        now_ms = int(time.time() * 1000)
        sym = "MULTI99USDT"
        # 15m base in RAM: 1.0 -> live 1.5 (+50%)
        price_window_store.record(sym, 1.0, now_ms - 15 * 60_000)
        # 4h base in DB: 1.05 -> live 1.5 (+42.86%)
        FundingRepository.insert_snapshot(sym, 0.005, 4, now_ms - 240 * 60_000 + 15_000, mark=1.05)
        # 08:00 anchor in DB: 1.0 -> live 1.5 (+50%)
        anchor_0_ts = price_api.compute_daily_anchors_bjt(now_ms, days=1)[0][1]
        FundingRepository.insert_snapshot(sym, 0.005, 4, anchor_0_ts + 20_000, mark=1.0)
        registry.update(sym, 0.005, 1.5, now_ms + 3600_000, 4)

        fired = await svc.evaluate_once()
        assert fired == 3

        # Immediate second pass must be suppressed by per-rule cooldown
        assert await svc.evaluate_once() == 0

        ov = await price_api.get_price_alerts_overview(username="admin")
        trig_keys = {(t["symbol"], t["direction"], t["rule_key"]) for t in ov["triggered"]}
        assert (sym, "up", "m15") in trig_keys
        assert (sym, "up", "m240") in trig_keys
        assert (sym, "up", "daily") in trig_keys
        daily_item = next(t for t in ov["triggered"] if t["rule_key"] == "daily")
        assert daily_item["window_label"] == "今日(08:00)"

        # Dismiss only the daily rule; m15 and m240 remain active
        res = await price_api.dismiss_price_triggered(sym, direction="up", rule_key="daily", username="admin")
        assert res["dismissed"] == 1
        ov2 = await price_api.get_price_alerts_overview(username="admin")
        remaining_keys = {t["rule_key"] for t in ov2["triggered"] if t["symbol"] == sym}
        assert remaining_keys == {"m15", "m240"}

        # Verify daily (08:00 BJT) rule resets cooldown across 08:00 rollover:
        # Simulate that 'daily' had fired 30m BEFORE anchor_0_ts (yesterday's daily bar, within 120m cooldown)
        conn.execute(
            "UPDATE price_alert_state SET status = 'triggered', fired_at = ?, dismissed_at = NULL "
            "WHERE symbol = ? AND direction = 'up' AND rule_key = 'daily'",
            (anchor_0_ts - 30 * 60_000, sym),
        )
        conn.commit()
        # Next pass is on today's anchor_0_ts -> yesterday's pre-08:00 cooldown must NOT block today's trigger
        assert await svc.evaluate_once() == 1
        # And immediately after firing on today's anchor_0_ts, today's 120m cooldown MUST block re-fire
        assert await svc.evaluate_once() == 0
    finally:
        svc.clear_caches()
        pe_mod.config.DB_PATH = original_pe_db
        price_api.config.DB_PATH = original_api_db
        db_module.execute_write = original_exec_write
        price_api.execute_write = original_api_exec_write
        conn.close()
        db_module.write_connection = original_conn


@pytest.mark.asyncio
async def test_settings_rejects_duplicate_price_rule_windows_and_preserves_single_side(tmp_path):
    """Verify PUT /api/settings rejects duplicate observation windows (400) and keeps omitted single-sided threshold as None."""
    import sqlite3
    from fastapi import HTTPException
    import app.db as db_module
    from app.db import init_schema
    from app.api import settings as settings_api

    db_file = str(tmp_path / "test_settings_price_rules.db")
    key_file = tmp_path / "master.key"
    key_file.write_bytes(b"0" * 32)
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    init_schema(conn, "admin", "$2b$12$dummyhash")

    original_conn = db_module.write_connection
    original_db_path = settings_api.config.DB_PATH
    original_key_path = settings_api.config.MASTER_KEY_PATH
    original_exec_write = settings_api.execute_write
    db_module.write_connection = conn
    settings_api.config.DB_PATH = db_file
    settings_api.config.MASTER_KEY_PATH = str(key_file)

    async def fake_execute_write(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    settings_api.execute_write = fake_execute_write
    try:
        # 1) Duplicate rolling 60m window -> HTTP 400
        dup_req = settings_api.SettingsUpdate(
            price_alert_config=settings_api.PriceAlertConfigItem(
                enabled=True,
                rules=[
                    settings_api.PriceAlertRuleItem(id="r1", mode="rolling", window_minutes=60, up_threshold=20.0),
                    settings_api.PriceAlertRuleItem(id="r2", mode="rolling", window_minutes=60, up_threshold=40.0),
                ],
            )
        )
        with pytest.raises(HTTPException) as exc_info:
            await settings_api.update_settings(dup_req, username="admin")
        assert exc_info.value.status_code == 400

        # 2) Valid single-sided rule (only up_threshold provided, down_threshold omitted -> stays None)
        ok_req = settings_api.SettingsUpdate(
            price_alert_config=settings_api.PriceAlertConfigItem(
                enabled=True,
                rules=[
                    settings_api.PriceAlertRuleItem(id="r1", mode="rolling", window_minutes=15, up_threshold=18.0),
                    settings_api.PriceAlertRuleItem(id="r2", mode="daily", window_minutes=0, down_threshold=-35.0),
                ],
            )
        )
        await settings_api.update_settings(ok_req, username="admin")
        saved = await settings_api.get_settings(username="admin")
        rules = saved["price_alert_config"]["rules"]
        assert len(rules) == 2
        assert rules[0]["up_threshold"] == 18.0
        assert rules[0]["down_threshold"] is None
        assert rules[1]["mode"] == "daily"
        assert rules[1]["up_threshold"] is None
        assert rules[1]["down_threshold"] == -35.0
    finally:
        settings_api.config.DB_PATH = original_db_path
        settings_api.config.MASTER_KEY_PATH = original_key_path
        settings_api.execute_write = original_exec_write
        conn.close()
        db_module.write_connection = original_conn
