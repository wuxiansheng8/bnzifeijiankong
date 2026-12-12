import os
import tempfile

# 必须在导入任何 app.* 模块之前设置环境变量：
# app/config.py 在模块级调用 load_settings()，缺 WEB_PASS_HASH / JWT_SECRET 会直接抛
# ValidationError，导致测试根本无法收集。生产环境由 .env 提供这些值，测试里给安全默认值。
os.environ.setdefault("WEB_USER", "admin")
os.environ.setdefault(
    "WEB_PASS_HASH",
    "$2b$12$9/18B2.Us0O161cqwz3kqOfnd.FOtwBMZ85SeT6Th9yqlhY8fBVx6",
)
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-not-for-production")
os.environ.setdefault("WEB_PORT", "8000")
os.environ.setdefault("BIND_ADDR", "127.0.0.1")
os.environ.setdefault("GIT_SHA", "test-sha")
os.environ.setdefault("TZ", "Asia/Shanghai")

import pytest
import sqlite3


@pytest.fixture
def temp_db():
    """Temporary database for testing"""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    yield path

    # Cleanup
    try:
        os.unlink(path)
    except OSError:
        pass


@pytest.fixture
def temp_master_key():
    """Temporary master key for encryption"""
    fd, path = tempfile.mkstemp()

    import secrets

    with open(path, "wb") as f:
        f.write(secrets.token_bytes(32))

    yield path

    try:
        os.unlink(path)
    except OSError:
        pass


@pytest.fixture(autouse=True)
def clean_registry():
    """Reset global MarketRegistry, PriceWindowStore & LimitOrderTracker singletons between tests."""
    from app.services.registry import registry
    from app.services.price_window import price_window_store
    from app.services.limit_order_tracker import limit_order_tracker

    with registry._lock:
        registry._rates.clear()
        registry._stale = False
        registry._last_update = 0
    price_window_store.clear()
    limit_order_tracker.clear()
    yield
    with registry._lock:
        registry._rates.clear()
        registry._stale = False
        registry._last_update = 0
    price_window_store.clear()
    limit_order_tracker.clear()


@pytest.fixture
def test_settings():
    """Test settings dict"""
    return {
        "neg_threshold": -2.0,
        "pos_threshold": 2.0,
        "recovery_ratio": 0.75,
        "dnd_enabled": 0,
        "dnd_start": "00:00",
        "dnd_end": "08:00",
    }
