"""Unit tests for AI providers repository (schema v6), 6-exchange market intel, and AI format resolution."""

import sqlite3
import pytest

from app.db import init_schema
from app.repository.ai_providers_repo import AIProvidersRepository
from app.services.ai_analyzer import resolve_api_format
from app.services.market_intel import format_intel_for_prompt, normalize_symbol_parts


def test_normalize_symbol_parts_handles_1000_prefix():
    assert normalize_symbol_parts("BRUSDT") == ("BRUSDT", "BR")
    assert normalize_symbol_parts("1000PEPEUSDT") == ("1000PEPEUSDT", "PEPE")
    assert normalize_symbol_parts("1000000MOGUSDT") == ("1000000MOGUSDT", "MOG")


def test_resolve_api_format_auto_and_explicit():
    assert resolve_api_format("auto", "https://relay.example.com/v1", "gpt-5") == "openai_chat"
    assert resolve_api_format("auto", "https://api.anthropic.com", "claude-sonnet") == "anthropic"
    assert (
        resolve_api_format("auto", "https://generativelanguage.googleapis.com", "gemini-2.5-pro")
        == "gemini"
    )
    assert resolve_api_format("openai_responses", "https://relay.example.com/v1", "gpt-5") == "openai_responses"


def test_format_intel_for_prompt_distinguishes_spot_only_and_unlisted():
    intel = {
        "symbol": "BRUSDT",
        "base_asset": "BR",
        "window_minutes": 60,
        "live": {
            "mark": 0.3966,
            "rate": -0.185,
            "interval_hours": 4,
            "window_change_pct": 16.85,
            "bn_fut_net_24h": 3420000.0,
            "bn_fut_net_2h": 1500000.0,
            "bn_spot_net_24h": None,
            "bn_spot_net_2h": None,
        },
        "exchanges": [
            {
                "key": "binance",
                "exchange": "币安 (Binance)",
                "spot_vol_24h": None,
                "fut_vol_24h": 86200000.0,
                "spot_vol_2h": None,
                "fut_vol_2h": 24000000.0,
                "total_vol_24h": 86200000.0,
                "fut_spot_ratio": None,
                "change_24h": 18.2,
                "spike_2h": 4.2,
            },
            {
                "key": "upbit",
                "exchange": "Upbit",
                "spot_vol_24h": 18600000.0,
                "fut_vol_24h": None,
                "spot_vol_2h": 9200000.0,
                "fut_vol_2h": None,
                "total_vol_24h": 18600000.0,
                "fut_spot_ratio": None,
                "change_24h": 19.1,
                "spike_2h": 8.5,
            },
        ],
        "unlisted": ["OKX"],
        "failed_exchanges": [{"exchange": "Gate", "reason": "请求超时"}],
        "timeline_30m": [
            {
                "ts": 1797330600000,
                "pct": 6.2,
                "exchanges": {
                    "binance": {"fut": 12000000.0, "fut_net": 950000.0},
                    "upbit": {"spot": 5400000.0},
                },
            }
        ],
    }
    text = format_intel_for_prompt(intel)
    assert "无现货" in text
    assert "无合约" in text
    assert "确认未上线该币的交易所：OKX" in text
    assert "暂时取数失败（不代表未上线）：Gate(请求超时)" in text
    assert "Upbit:现$5.40M" in text


def test_summarize_candles_strictly_slices_24h_and_2h_windows():
    from app.services.market_intel import _summarize_candles

    now_ms = 1_800_000_000_000
    hour = 3_600_000
    # Simulate sparse Upbit candles: 1 old candle from 3 days ago, 1 candle 10h ago, 1 candle 30m ago
    candles = [
        {"ts": now_ms - 72 * hour, "o": 1.0, "c": 1.1, "vol": 999_999.0},
        {"ts": now_ms - 10 * hour, "o": 1.2, "c": 1.3, "vol": 11_000.0},
        {"ts": now_ms - int(0.5 * hour), "o": 1.3, "c": 1.5, "vol": 5_000.0},
    ]
    res = _summarize_candles(candles, now_ms=now_ms)
    assert res is not None
    # 72h-old candle MUST be excluded from 24h volume
    assert res["vol_24h"] == 16_000.0
    assert res["vol_2h"] == 5_000.0
    # Prior 22h volume = 11,000 across 11 fixed 2h slots -> avg 1,000 -> spike_ratio = 5.0
    assert res["spike_ratio"] == 5.0


def test_quick_test_preserves_saved_api_format(tmp_path, temp_master_key):
    import app.db as db_module
    from app.api import ai as ai_api
    from app.security import AESCipher

    db_file = str(tmp_path / "test_ai_fmt.db")
    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("sk-test-secret")

    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    init_schema(conn, "admin", "$2b$12$dummyhash")
    orig_write_conn = db_module.write_connection
    db_module.write_connection = conn
    try:
        pid = AIProvidersRepository.create(
            name="中转Responses",
            base_url="https://relay.example.com/v1",
            api_key_enc=k_enc,
            api_key_nonce=k_nonce,
            api_format="openai_responses",
            model="gpt-5",
            enable_web_search=True,
            is_default=True,
        )
    finally:
        db_module.write_connection = orig_write_conn
        conn.close()

    orig_db = ai_api.config.DB_PATH
    orig_key = ai_api.config.MASTER_KEY_PATH
    ai_api.config.DB_PATH = db_file
    ai_api.config.MASTER_KEY_PATH = temp_master_key
    try:
        url, key, fmt, model, web = ai_api._resolve_credentials(
            provider_id=pid,
            base_url=None,
            api_key=None,
            api_format=None,
            model=None,
            enable_web_search=None,
        )
        assert url == "https://relay.example.com/v1"
        assert key == "sk-test-secret"
        assert fmt == "openai_responses"
        assert model == "gpt-5"
        assert web is True
    finally:
        ai_api.config.DB_PATH = orig_db
        ai_api.config.MASTER_KEY_PATH = orig_key


def test_ai_providers_repo_crud_and_default_promotion(tmp_path):
    import app.db as db_module

    db_file = str(tmp_path / "test_v6.db")
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    init_schema(conn, "admin", "$2b$12$dummyhash")
    orig_write_conn = db_module.write_connection
    db_module.write_connection = conn
    try:
        # First provider automatically becomes default
        id1 = AIProvidersRepository.create(
            name="中转站A",
            base_url="https://a.example.com/v1/",
            api_key_enc=b"enc1",
            api_key_nonce=b"n1",
            api_format="auto",
            model="gpt-5",
            enable_web_search=True,
            is_default=False,
        )
        id2 = AIProvidersRepository.create(
            name="中转站B",
            base_url="https://b.example.com/v1",
            api_key_enc=b"enc2",
            api_key_nonce=b"n2",
            api_format="openai_responses",
            model="gpt-5-search",
            enable_web_search=True,
            is_default=False,
        )
        items = AIProvidersRepository.list_all(conn)
        assert len(items) == 2
        assert items[0]["id"] == id1 and items[0]["is_default"] is True
        assert items[0]["base_url"] == "https://a.example.com/v1"

        # Switch default to B
        assert AIProvidersRepository.set_default(id2) is True
        assert AIProvidersRepository.get_default(conn)["id"] == id2

        # Deleting default B promotes A back to default
        assert AIProvidersRepository.delete(id2) is True
        assert AIProvidersRepository.get_default(conn)["id"] == id1
    finally:
        db_module.write_connection = orig_write_conn
        conn.close()


@pytest.mark.asyncio
async def test_collect_market_intel_uses_real_price_window_get_change():
    import time
    from unittest.mock import AsyncMock, patch
    from app.services import market_intel as mi_mod
    from app.services.registry import registry
    from app.services.price_window import price_window_store

    now_ms = int(time.time() * 1000)
    registry.update("GUAUSDT", -0.5, 0.01433, now_ms + 3600_000, 4)
    price_window_store.clear()
    price_window_store.record("GUAUSDT", 0.02492, now_ms - 60 * 60_000)
    price_window_store.record("GUAUSDT", 0.01433, now_ms)

    unlisted_pair = (("unlisted", None, None), ("unlisted", None, None))
    bn_fut_ok = (
        "ok",
        {
            "available": True,
            "vol_24h": 5_000_000.0,
            "vol_2h": 2_000_000.0,
            "spike_ratio": 7.3,
            "change_24h": -40.0,
            "last_price": 0.01433,
            "net_24h": -400_000.0,
            "net_2h": -200_000.0,
            "candles": [
                {"ts": now_ms - 3600_000, "o": 0.024, "h": 0.0255, "l": 0.018, "c": 0.019, "vol": 3_000_000.0, "net": -150_000.0},
                {"ts": now_ms - 1800_000, "o": 0.019, "h": 0.0195, "l": 0.0138, "c": 0.01433, "vol": 2_000_000.0, "net": -250_000.0},
            ],
        },
        None,
    )
    bithumb_spot_ok = (
        "ok",
        {
            "available": True,
            "vol_24h": 800_000.0,
            "vol_2h": 500_000.0,
            "spike_ratio": 18.0,
            "change_24h": -38.0,
            "last_price": 0.0145,
            "net_24h": None,
            "net_2h": None,
            "candles": [
                {"ts": now_ms - 1800_000, "o": 0.019, "c": 0.0145, "vol": 500_000.0},
            ],
        },
        None,
    )
    with (
        patch.object(mi_mod, "_fetch_binance", new=AsyncMock(return_value=(("unlisted", None, None), bn_fut_ok))),
        patch.object(mi_mod, "_fetch_okx", new=AsyncMock(return_value=unlisted_pair)),
        patch.object(mi_mod, "_fetch_bybit", new=AsyncMock(return_value=unlisted_pair)),
        patch.object(mi_mod, "_fetch_upbit", new=AsyncMock(return_value=unlisted_pair)),
        patch.object(mi_mod, "_fetch_bithumb", new=AsyncMock(return_value=(bithumb_spot_ok, ("unlisted", None, None)))),
        patch.object(mi_mod, "_fetch_bitget", new=AsyncMock(return_value=unlisted_pair)),
        patch.object(mi_mod, "_fetch_gate", new=AsyncMock(return_value=unlisted_pair)),
    ):
        intel = await mi_mod.collect_market_intel("GUAUSDT", window_minutes=60)

    assert intel["symbol"] == "GUAUSDT"
    assert intel["live"]["mark"] == 0.01433
    assert intel["live"]["window_change_pct"] == pytest.approx(-42.5, abs=0.1)
    assert any(r["key"] == "bithumb" for r in intel["exchanges"])
    assert intel["price_levels"]["high_24h"] == 0.0255
    assert intel["price_levels"]["low_24h"] == 0.0138
    prompt_txt = format_intel_for_prompt(intel)
    assert "Bithumb" in prompt_txt
    assert "关键价位参考" in prompt_txt
    assert "VWAP" in prompt_txt
