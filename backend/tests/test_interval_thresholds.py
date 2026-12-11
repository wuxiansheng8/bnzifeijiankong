"""
Unit tests for per-interval alert thresholds (8h / 4h / 1h switches and neg/pos thresholds)
and schema version 3 migration.
"""

import json
import sqlite3
from app import db
from app.services.rules import AlertEvaluator, DEFAULT_INTERVAL_THRESHOLDS


def test_per_interval_switch_and_thresholds():
    settings = {
        "neg_threshold": -2.0,
        "pos_threshold": None,
        "recovery_ratio": 0.75,
        "interval_thresholds": json.dumps({
            "8": {"enabled": True, "neg": -2.0, "pos": None},
            "4": {"enabled": True, "neg": -1.0, "pos": 1.5},
            "1": {"enabled": False, "neg": -0.25, "pos": None},
        }),
        "dnd_enabled": 0,
    }
    ev = AlertEvaluator(settings)

    # 8h: -1.5% should NOT breach -2.0%, -2.0% SHOULD breach
    assert ev.evaluate_breach(-1.5, 8)[0] is False
    assert ev.evaluate_breach(-2.0, 8)[:2] == (True, "neg")

    # 4h: -1.0% SHOULD breach neg, +1.5% SHOULD breach pos
    assert ev.evaluate_breach(-1.0, 4)[:2] == (True, "neg")
    assert ev.evaluate_breach(1.5, 4)[:2] == (True, "pos")

    # 1h: switch is OFF -> even -5.0% must NOT breach
    assert ev.evaluate_breach(-5.0, 1) == (False, None, False)

    # Recovery uses per-interval threshold (-1.0 * 0.75 = -0.75 for 4h)
    assert ev.evaluate_recovery(-0.80, "neg", 4) is False
    assert ev.evaluate_recovery(-0.75, "neg", 4) is True
    assert ev.evaluate_recovery(-1.40, "neg", 8) is True


def test_schema_v3_migration_adds_and_seeds_interval_thresholds(tmp_path):
    db_path = tmp_path / "legacy_v2.db"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL, note TEXT)"
        )
        conn.execute("INSERT INTO schema_version VALUES (1, 0, 'v1')")
        conn.execute("INSERT INTO schema_version VALUES (2, 0, 'v2')")
        conn.execute("""
            CREATE TABLE settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                neg_threshold REAL NOT NULL DEFAULT -2.0,
                pos_threshold REAL,
                recovery_ratio REAL NOT NULL DEFAULT 0.75,
                updated_at INTEGER NOT NULL
            )
        """)
        conn.execute("INSERT INTO settings VALUES (1, -1.8, 1.2, 0.75, 1000)")
        conn.commit()

        db.init_schema(conn, "admin", "x")

        cols = {r[1] for r in conn.execute("PRAGMA table_info(settings)")}
        assert "interval_thresholds" in cols

        raw = conn.execute("SELECT interval_thresholds FROM settings WHERE id = 1").fetchone()[0]
        parsed = json.loads(raw)
        # 8h inherits legacy neg_threshold / pos_threshold
        assert parsed["8"] == {"enabled": True, "neg": -1.8, "pos": 1.2}
        assert parsed["4"] == DEFAULT_INTERVAL_THRESHOLDS["4"]
        assert parsed["1"] == DEFAULT_INTERVAL_THRESHOLDS["1"]

        ver = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert ver >= 3

        # Idempotent re-run
        db.init_schema(conn, "admin", "x")
        assert conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] == ver
    finally:
        conn.close()
