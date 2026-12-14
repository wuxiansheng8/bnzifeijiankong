"""
Unit tests for strict USDT PERPETUAL TRADING whitelist filtering and registry pruning.
"""

import pytest
from unittest.mock import AsyncMock

from app.services.market_ws import MarketWebSocketService
from app.services.registry import registry


def test_whitelist_blocks_everything_when_unloaded():
    """Before exchangeInfo loads, no symbol (even BTCUSDT or TRADIFI/SETTLING) is allowed."""
    svc = MarketWebSocketService()
    assert svc.interval_map == {}
    assert svc._is_allowed_symbol("BTCUSDT") is False
    assert svc._is_allowed_symbol("WLFIUSDC") is False
    assert svc._is_allowed_symbol("NVDUSDT") is False


@pytest.mark.asyncio
async def test_refresh_meta_filters_tradifi_settling_usdc_and_prunes_registry():
    """Only PERPETUAL + USDT + TRADING survive; stale/non-whitelist symbols are pruned."""
    svc = MarketWebSocketService()
    svc.rest_client.get_exchange_info = AsyncMock(return_value={
        "symbols": [
            {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "IOTXUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "NVDUSDT", "contractType": "TRADIFI_PERPETUAL", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "OLDUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "SETTLING"},
            {"symbol": "WLFIUSDC", "contractType": "PERPETUAL", "quoteAsset": "USDC", "status": "TRADING"},
            {"symbol": "BTCUSDT_261225", "contractType": "CURRENT_QUARTER", "quoteAsset": "USDT", "status": "TRADING"},
        ]
    })
    svc.rest_client.get_funding_info = AsyncMock(return_value=[
        {"symbol": "IOTXUSDT", "fundingIntervalHours": 1},
        {"symbol": "NVDUSDT", "fundingIntervalHours": 8},
    ])

    # Pre-seed registry with a stale/non-whitelist symbol
    registry.update("OLDUSDT", -0.5, 1.0, 1700000000000, 8)
    registry.update("WLFIUSDC", -0.2, 1.0, 1700000000000, 8)
    registry.update("BTCUSDT", -0.01, 90000.0, 1700000000000, 8)

    ok = await svc.refresh_funding_meta_once()
    assert ok is True
    assert svc.interval_map == {"BTCUSDT": 8, "IOTXUSDT": 1}

    assert svc._is_allowed_symbol("BTCUSDT") is True
    assert svc._is_allowed_symbol("IOTXUSDT") is True
    assert svc._is_allowed_symbol("NVDUSDT") is False
    assert svc._is_allowed_symbol("OLDUSDT") is False
    assert svc._is_allowed_symbol("WLFIUSDC") is False

    # Stale symbols should have been pruned from registry
    all_rates = registry.get_all()
    assert "BTCUSDT" in all_rates
    assert "OLDUSDT" not in all_rates
    assert "WLFIUSDC" not in all_rates


def test_is_funding_time_mismatched():
    from app.services.market_ws import is_funding_time_mismatched

    # 2026-12-14 08:00 UTC (Beijing 16:00) -> divisible by both 4 and 8
    ts_utc_08 = 1797235200 * 1000
    assert is_funding_time_mismatched(ts_utc_08, 8) is False
    assert is_funding_time_mismatched(ts_utc_08, 4) is False
    assert is_funding_time_mismatched(ts_utc_08, 1) is False

    # 2026-12-14 04:00 UTC (Beijing 12:00) -> valid for 4h, mismatched for 8h
    ts_utc_04 = 1797220800 * 1000
    assert is_funding_time_mismatched(ts_utc_04, 4) is False
    assert is_funding_time_mismatched(ts_utc_04, 8) is True

    # 2026-12-14 05:00 UTC (Beijing 13:00) -> mismatched for both 4h and 8h (1h only)
    ts_utc_05 = 1797224400 * 1000
    assert is_funding_time_mismatched(ts_utc_05, 4) is True
    assert is_funding_time_mismatched(ts_utc_05, 8) is True
    assert is_funding_time_mismatched(ts_utc_05, 1) is False


@pytest.mark.asyncio
async def test_interval_change_triggers_tg_and_updates_registry_but_not_on_cold_start():
    import asyncio
    from unittest.mock import patch
    from app.services import market_ws as mws_mod

    svc = MarketWebSocketService()
    svc.rest_client.get_exchange_info = AsyncMock(return_value={
        "symbols": [
            {"symbol": "TAIKOUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "TRADING"},
            {"symbol": "BTCUSDT", "contractType": "PERPETUAL", "quoteAsset": "USDT", "status": "TRADING"},
        ]
    })
    svc.rest_client.get_funding_info = AsyncMock(return_value=[
        {"symbol": "TAIKOUSDT", "fundingIntervalHours": 4},
    ])

    tg_mock = AsyncMock(return_value=True)
    with patch.object(mws_mod, "send_interval_change_telegram", new=tg_mock):
        # 1. Cold start: must NOT send TG
        assert await svc.refresh_funding_meta_once() is True
        await asyncio.sleep(0)
        assert svc.interval_map == {"TAIKOUSDT": 4, "BTCUSDT": 8}
        tg_mock.assert_not_awaited()

        # Seed live registry with TAIKOUSDT
        registry.update("TAIKOUSDT", -0.4192, 0.0688, 1797224400000, 4)

        # 2. Runtime refresh: TAIKOUSDT changes 4h -> 1h
        svc.rest_client.get_funding_info = AsyncMock(return_value=[
            {"symbol": "TAIKOUSDT", "fundingIntervalHours": 1},
        ])
        assert await svc.refresh_funding_info_only() is True
        await asyncio.sleep(0)

        assert svc.interval_map["TAIKOUSDT"] == 1
        assert registry.get("TAIKOUSDT")["interval_hours"] == 1
        tg_mock.assert_awaited_once()
        changes_arg = tg_mock.await_args.args[0]
        assert len(changes_arg) == 1
        assert changes_arg[0]["symbol"] == "TAIKOUSDT"
        assert changes_arg[0]["old_hours"] == 4
        assert changes_arg[0]["new_hours"] == 1


@pytest.mark.asyncio
async def test_on_message_settlement_mismatch_triggers_immediate_refresh_with_debounce():
    import asyncio
    from unittest.mock import patch
    from app.services import market_ws as mws_mod

    svc = MarketWebSocketService()
    svc.interval_map = {"TAIKOUSDT": 4}
    svc.refresh_funding_info_only = AsyncMock(return_value=True)

    # UTC 05:00 (Beijing 13:00) settlement on a cached 4h symbol -> mismatch!
    msg = [
        {
            "s": "TAIKOUSDT",
            "p": "0.0688",
            "r": "-0.004192",
            "T": 1797224400 * 1000,
        }
    ]

    with patch.object(mws_mod.broadcaster, "broadcast", new=AsyncMock()):
        await svc.on_message(msg)
        await asyncio.sleep(0)
        assert svc.refresh_funding_info_only.await_count == 1

        # Second message within 60s debounce must NOT re-trigger
        await svc.on_message(msg)
        await asyncio.sleep(0)
        assert svc.refresh_funding_info_only.await_count == 1
