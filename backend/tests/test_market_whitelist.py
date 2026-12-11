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
