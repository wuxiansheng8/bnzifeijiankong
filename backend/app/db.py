import sqlite3
import asyncio
import os
import threading
from pathlib import Path
from typing import Callable, Any, Optional
from loguru import logger
from contextlib import contextmanager


# Global write queue for serial writes (prevents "database is locked")
write_queue: Optional[asyncio.Queue] = None
write_connection: Optional[sqlite3.Connection] = None
write_worker_task: Optional[asyncio.Task] = None
write_lock = threading.RLock()


def get_connection(db_path: str, read_only: bool = True) -> sqlite3.Connection:
    """
    Create SQLite connection with WAL mode.
    Read-only connections are short-lived, write connection is single global.
    """
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    
    if not read_only:
        # Write connection setup
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
    else:
        # Read connection
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA foreign_keys=ON")
    
    return conn


@contextmanager
def get_read_conn(db_path: str):
    """Context manager for short-lived read connections"""
    conn = get_connection(db_path, read_only=True)
    try:
        yield conn
    finally:
        conn.close()


async def execute_write(func: Callable, *args, **kwargs) -> Any:
    """
    Queue a write operation to the serial write queue.
    Falls back to locked direct execution if queue is not initialized (e.g. unit tests).
    """
    if write_queue is None:
        with write_lock:
            return func(*args, **kwargs)

    loop = asyncio.get_running_loop()
    result_future = loop.create_future()
    
    async def _wrapper():
        try:
            with write_lock:
                result = func(*args, **kwargs)
            if not result_future.done():
                result_future.set_result(result)
        except Exception as e:
            if not result_future.done():
                result_future.set_exception(e)
    
    await write_queue.put(_wrapper)
    return await result_future


async def write_worker():
    """
    Background coroutine that processes all writes serially from the queue.
    This ensures only one write happens at a time (no database locks).
    """
    logger.info("Write worker started")
    
    while True:
        try:
            task = await write_queue.get()
            await task()
            write_queue.task_done()
        except asyncio.CancelledError:
            logger.info("Write worker shutting down")
            break
        except Exception as e:
            logger.error(f"Write worker error: {e}")


def init_schema(conn: sqlite3.Connection, web_user: str, web_pass_hash: str):
    """
    Initialize database schema with version management.
    Idempotent: safe to run multiple times.
    """
    
    # Schema version table
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at INTEGER NOT NULL,
            note TEXT
        )
    """)
    
    # Check current version
    cursor = conn.execute("SELECT MAX(version) as v FROM schema_version")
    row = cursor.fetchone()
    current_version = row[0] if row[0] is not None else 0
    
    logger.info(f"Current schema version: {current_version}")
    
    # Apply migrations
    if current_version < 1:
        logger.info("Applying schema version 1...")
        
        # 1. Users table (single row)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                username TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        
        # 2. Settings table (single row)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                neg_threshold REAL NOT NULL DEFAULT -2.0,
                pos_threshold REAL,
                recovery_ratio REAL NOT NULL DEFAULT 0.75,
                tg_enabled INTEGER NOT NULL DEFAULT 0,
                tg_bot_token_enc BLOB,
                tg_bot_token_nonce BLOB,
                tg_chat_id TEXT,
                flashduty_enabled INTEGER NOT NULL DEFAULT 0,
                flashduty_key_enc BLOB,
                flashduty_key_nonce BLOB,
                fd_ok_delay_sec INTEGER NOT NULL DEFAULT 20,
                dnd_enabled INTEGER NOT NULL DEFAULT 0,
                dnd_start TEXT NOT NULL DEFAULT '00:00',
                dnd_end TEXT NOT NULL DEFAULT '08:00',
                sync_interval_sec INTEGER NOT NULL DEFAULT 3,
                updated_at INTEGER NOT NULL
            )
        """)
        
        # 3. Accounts table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                api_key_enc BLOB NOT NULL,
                api_key_nonce BLOB NOT NULL,
                api_secret_enc BLOB NOT NULL,
                api_secret_nonce BLOB NOT NULL,
                api_key_mask TEXT NOT NULL,
                permissions TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_sync_at INTEGER,
                last_error TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)
        
        # 4. Funding history table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS funding_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                rate REAL NOT NULL,
                interval_hours INTEGER NOT NULL,
                ts INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fh_sym_ts ON funding_history(symbol, ts DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_fh_ts ON funding_history(ts)")
        
        # 5. Alerts table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                rate REAL NOT NULL,
                interval_hours INTEGER NOT NULL,
                threshold REAL NOT NULL,
                kind TEXT NOT NULL,
                alert_type TEXT NOT NULL,
                channels TEXT NOT NULL,
                funding_time INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(created_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_sym ON alerts(symbol, created_at DESC)")
        
        # 6. Alert state table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS alert_state (
                symbol TEXT NOT NULL,
                kind TEXT NOT NULL,
                funding_time INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'breached',
                fired_at INTEGER NOT NULL,
                recovered_at INTEGER,
                last_rate REAL NOT NULL,
                ok_sent INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (symbol, kind, funding_time)
            )
        """)
        
        # 7. Position latest table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS position_latest (
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                position_side TEXT NOT NULL,
                position_amt REAL NOT NULL,
                entry_price REAL NOT NULL,
                mark_price REAL NOT NULL,
                liquidation_price REAL,
                unrealized_pnl REAL NOT NULL,
                leverage REAL NOT NULL,
                margin_type TEXT NOT NULL,
                isolated_wallet REAL DEFAULT 0,
                notional REAL NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (account_id, symbol, position_side),
                FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
            )
        """)
        
        # 8. Account latest table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS account_latest (
                account_id TEXT PRIMARY KEY,
                total_wallet_balance REAL NOT NULL,
                total_unrealized_profit REAL NOT NULL,
                available_balance REAL NOT NULL,
                total_margin_balance REAL NOT NULL,
                updated_at INTEGER NOT NULL,
                FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
            )
        """)
        
        # 9. Trade history table
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trade_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT NOT NULL,
                trade_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                position_side TEXT NOT NULL,
                price REAL NOT NULL,
                qty REAL NOT NULL,
                quote_qty REAL NOT NULL,
                realized_pnl REAL NOT NULL,
                commission REAL NOT NULL,
                trade_time INTEGER NOT NULL,
                UNIQUE (account_id, trade_id),
                FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trade_acc_time ON trade_history(account_id, trade_time DESC)")
        
        # Record version
        import time
        now = int(time.time() * 1000)
        conn.execute(
            "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
            (1, now, "Initial schema")
        )
        
        # §2.3 bullet 6: Idempotent seed for users and settings
        conn.execute(
            "INSERT OR IGNORE INTO users (id, username, password_hash, updated_at) VALUES (?, ?, ?, ?)",
            (1, web_user, web_pass_hash, now)
        )
        conn.execute(
            "INSERT OR IGNORE INTO settings (id, updated_at) VALUES (?, ?)",
            (1, now)
        )
        
        conn.commit()
        logger.info("Schema version 1 applied successfully")
        
        # Assert seed integrity (users table must have exactly 1 row)
        cursor = conn.execute("SELECT COUNT(*) FROM users")
        user_count = cursor.fetchone()[0]
        if user_count != 1:
            raise RuntimeError(f"Seed integrity check failed: users table has {user_count} rows (expected 1)")
        
        logger.info("Seed integrity verified: users table has 1 row")

    # Schema version 2: 幂等补齐老库 alert_state.updated_at 列并回填历史行
    if current_version < 2:
        logger.info("Applying schema version 2 (alert_state.updated_at)...")
        cols = {row[1] for row in conn.execute("PRAGMA table_info(alert_state)")}
        if "updated_at" in cols:
            logger.info("alert_state.updated_at already exists, skipping ALTER")
        else:
            conn.execute(
                "ALTER TABLE alert_state ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute(
                "UPDATE alert_state SET updated_at = COALESCE(recovered_at, fired_at) WHERE updated_at = 0"
            )
            logger.info("Added alert_state.updated_at and backfilled from recovered_at/fired_at")

        import time
        conn.execute(
            "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
            (2, int(time.time() * 1000), "Ensure alert_state.updated_at exists"),
        )
        conn.commit()
        logger.info("Schema version 2 applied successfully")

    # Schema version 3: 幂等新增 settings.interval_thresholds 列（按 8h/4h/1h 独立配置告警开关与阈值）
    if current_version < 3:
        logger.info("Applying schema version 3 (settings.interval_thresholds)...")
        import json
        import time
        from app.services.rules import DEFAULT_INTERVAL_THRESHOLDS

        s_cols = {row[1] for row in conn.execute("PRAGMA table_info(settings)")}
        if s_cols:
            if "interval_thresholds" not in s_cols:
                conn.execute("ALTER TABLE settings ADD COLUMN interval_thresholds TEXT")
                logger.info("Added settings.interval_thresholds column")

            # 为尚未填写 interval_thresholds 的配置行回填：8h 沿用老库的 neg/pos，4h/1h 使用默认值
            row = conn.execute(
                "SELECT neg_threshold, pos_threshold, interval_thresholds FROM settings WHERE id = 1"
            ).fetchone()
            if row and not row[2]:
                seeded = {
                    "8": {
                        "enabled": True,
                        "neg": float(row[0]) if row[0] is not None else -2.0,
                        "pos": float(row[1]) if row[1] is not None else None,
                    },
                    "4": dict(DEFAULT_INTERVAL_THRESHOLDS["4"]),
                    "1": dict(DEFAULT_INTERVAL_THRESHOLDS["1"]),
                }
                conn.execute(
                    "UPDATE settings SET interval_thresholds = ? WHERE id = 1",
                    (json.dumps(seeded),),
                )
                logger.info("Seeded settings.interval_thresholds from legacy thresholds + defaults")

        conn.execute(
            "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
            (3, int(time.time() * 1000), "Add settings.interval_thresholds for per-interval alert config"),
        )
        conn.commit()
        logger.info("Schema version 3 applied successfully")

    # Schema version 4: 幂等新增 funding_history.mark 列（记录 7 天标记价格，支持价格曲线与异动回填）
    if current_version < 4:
        logger.info("Applying schema version 4 (funding_history.mark)...")
        import time

        fh_cols = {row[1] for row in conn.execute("PRAGMA table_info(funding_history)")}
        if fh_cols:
            if "mark" not in fh_cols:
                conn.execute("ALTER TABLE funding_history ADD COLUMN mark REAL")
                logger.info("Added funding_history.mark column")

        conn.execute(
            "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
            (4, int(time.time() * 1000), "Add funding_history.mark for 7-day mark price history"),
        )
        conn.commit()
        logger.info("Schema version 4 applied successfully")

    # Schema version 5: 价格异动监控（settings.price_alert_config + price_alert_state 表）
    if current_version < 5:
        logger.info("Applying schema version 5 (price alert config & state)...")
        import json
        import time

        default_price_cfg = {
            "enabled": False,
            "window_minutes": 30,
            "up_threshold": 30.0,
            "down_threshold": -30.0,
            "cooldown_minutes": 5,
        }

        s_cols = {row[1] for row in conn.execute("PRAGMA table_info(settings)")}
        if s_cols:
            if "price_alert_config" not in s_cols:
                conn.execute("ALTER TABLE settings ADD COLUMN price_alert_config TEXT")
                logger.info("Added settings.price_alert_config column")

            row = conn.execute(
                "SELECT price_alert_config FROM settings WHERE id = 1"
            ).fetchone()
            if row and not row[0]:
                conn.execute(
                    "UPDATE settings SET price_alert_config = ? WHERE id = 1",
                    (json.dumps(default_price_cfg),),
                )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS price_alert_state (
                symbol TEXT NOT NULL,
                direction TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'triggered',
                window_minutes INTEGER NOT NULL,
                base_price REAL NOT NULL,
                trigger_price REAL NOT NULL,
                change_pct REAL NOT NULL,
                threshold REAL NOT NULL,
                fired_at INTEGER NOT NULL,
                dismissed_at INTEGER,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (symbol, direction)
            )
        """)

        conn.execute(
            "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
            (5, int(time.time() * 1000), "Add price alert config and price_alert_state table"),
        )
        conn.commit()
        logger.info("Schema version 5 applied successfully")

    # Schema version 6: AI 异动分析配置表（支持多中转站备注、加密 Key、接口格式与自定义提示词）
    if current_version < 6:
        logger.info("Applying schema version 6 (ai_providers table)...")
        import time

        conn.execute("""
            CREATE TABLE IF NOT EXISTS ai_providers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                base_url TEXT NOT NULL,
                api_key_enc BLOB NOT NULL,
                api_key_nonce BLOB NOT NULL,
                api_format TEXT NOT NULL DEFAULT 'auto',
                model TEXT NOT NULL,
                enable_web_search INTEGER NOT NULL DEFAULT 1,
                is_default INTEGER NOT NULL DEFAULT 0,
                custom_prompt TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )
        """)

        conn.execute(
            "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
            (6, int(time.time() * 1000), "Add ai_providers table for multi-relay AI anomaly analysis"),
        )
        conn.commit()
        logger.info("Schema version 6 applied successfully")

    # Schema version 7: 价格异动多规则支持（price_alert_state 主键扩展为 symbol + direction + rule_key）
    if current_version < 7:
        logger.info("Applying schema version 7 (multi-rule price_alert_state.rule_key)...")
        import time

        pas_cols = {row[1] for row in conn.execute("PRAGMA table_info(price_alert_state)")}
        if pas_cols and "rule_key" not in pas_cols:
            conn.execute("""
                CREATE TABLE price_alert_state_v7 (
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    rule_key TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'triggered',
                    window_minutes INTEGER NOT NULL,
                    base_price REAL NOT NULL,
                    trigger_price REAL NOT NULL,
                    change_pct REAL NOT NULL,
                    threshold REAL NOT NULL,
                    fired_at INTEGER NOT NULL,
                    dismissed_at INTEGER,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (symbol, direction, rule_key)
                )
            """)
            conn.execute("""
                INSERT INTO price_alert_state_v7 (
                    symbol, direction, rule_key, status, window_minutes,
                    base_price, trigger_price, change_pct, threshold,
                    fired_at, dismissed_at, updated_at
                )
                SELECT
                    symbol,
                    direction,
                    CASE WHEN window_minutes <= 0 THEN 'daily' ELSE 'm' || window_minutes END,
                    status,
                    window_minutes,
                    base_price,
                    trigger_price,
                    change_pct,
                    threshold,
                    fired_at,
                    dismissed_at,
                    updated_at
                FROM price_alert_state
            """)
            conn.execute("DROP TABLE price_alert_state")
            conn.execute("ALTER TABLE price_alert_state_v7 RENAME TO price_alert_state")
            logger.info("Migrated price_alert_state to composite PK (symbol, direction, rule_key)")
        elif not pas_cols:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS price_alert_state (
                    symbol TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    rule_key TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'triggered',
                    window_minutes INTEGER NOT NULL,
                    base_price REAL NOT NULL,
                    trigger_price REAL NOT NULL,
                    change_pct REAL NOT NULL,
                    threshold REAL NOT NULL,
                    fired_at INTEGER NOT NULL,
                    dismissed_at INTEGER,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (symbol, direction, rule_key)
                )
            """)

        conn.execute(
            "INSERT INTO schema_version (version, applied_at, note) VALUES (?, ?, ?)",
            (7, int(time.time() * 1000), "Extend price_alert_state PK with rule_key for multi-rule price alerts"),
        )
        conn.commit()
        logger.info("Schema version 7 applied successfully")


async def initialize_database(db_path: str, web_user: str, web_pass_hash: str):
    """
    Initialize database and start write worker.
    Must be called during app startup.
    """
    global write_queue, write_connection, write_worker_task
    
    # Create data directory if needed
    db_dir = Path(db_path).parent
    db_dir.mkdir(parents=True, exist_ok=True)
    
    # Create write connection
    write_connection = get_connection(db_path, read_only=False)
    
    # Initialize schema
    init_schema(write_connection, web_user, web_pass_hash)
    
    # Verify foreign keys are enabled (bootstrap check per §3.3)
    cursor = write_connection.execute("PRAGMA foreign_keys")
    fk_status = cursor.fetchone()[0]
    if fk_status != 1:
        logger.error("FATAL: Foreign keys are not enabled! Database integrity at risk.")
        raise RuntimeError("Foreign keys must be enabled")
    
    logger.info("Foreign keys verified: enabled")
    
    # Start write queue and worker
    write_queue = asyncio.Queue()
    write_worker_task = asyncio.create_task(write_worker())
    
    logger.info(f"Database initialized at {db_path}")


async def shutdown_database():
    """Shutdown database connections gracefully"""
    global write_connection, write_queue, write_worker_task

    if write_worker_task and not write_worker_task.done():
        write_worker_task.cancel()
        try:
            await write_worker_task
        except asyncio.CancelledError:
            pass
    write_worker_task = None
    write_queue = None
    
    if write_connection:
        with write_lock:
            write_connection.close()
            write_connection = None
        logger.info("Database connection closed")
