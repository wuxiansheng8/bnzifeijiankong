"""Unit tests for Binance USD-M Futures User Data Stream event-driven trigger."""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, patch

from app.services.user_data_ws import UserDataStreamService


@pytest.mark.asyncio
async def test_order_cancel_broadcasts_orders_changed_without_unnecessary_position_sync():
    acc_cb = AsyncMock()
    svc = UserDataStreamService(on_account_update=acc_cb)

    cancel_frame = json.dumps({
        "e": "ORDER_TRADE_UPDATE",
        "o": {"s": "PIEVERSEUSDT", "X": "CANCELED"},
    })

    with patch("app.services.user_data_ws.broadcaster.broadcast", new=AsyncMock()) as bcast:
        keep_open = await svc._handle_stream_message("acc-1", "琦", cancel_frame)
        await asyncio.sleep(0)

    assert keep_open is True
    bcast.assert_awaited_once()
    msg_type, payload = bcast.await_args.args
    assert msg_type == "orders_changed"
    assert payload["account_id"] == "acc-1"
    assert payload["symbol"] == "PIEVERSEUSDT"
    assert payload["status"] == "CANCELED"
    acc_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_order_fill_and_algo_update_trigger_both_orders_changed_and_account_sync():
    acc_cb = AsyncMock()
    svc = UserDataStreamService(on_account_update=acc_cb)

    fill_frame = json.dumps({
        "e": "ORDER_TRADE_UPDATE",
        "o": {"s": "BANKUSDT", "X": "FILLED"},
    })

    with patch("app.services.user_data_ws.broadcaster.broadcast", new=AsyncMock()) as bcast:
        keep_open = await svc._handle_stream_message("acc-1", "琦", fill_frame)
        await asyncio.sleep(0)

    assert keep_open is True
    bcast.assert_awaited_once()
    acc_cb.assert_awaited_once_with("acc-1")


@pytest.mark.asyncio
async def test_account_update_triggers_immediate_account_sync():
    acc_cb = AsyncMock()
    svc = UserDataStreamService(on_account_update=acc_cb)

    frame = json.dumps({"e": "ACCOUNT_UPDATE", "a": {"P": []}})
    with patch("app.services.user_data_ws.broadcaster.broadcast", new=AsyncMock()) as bcast:
        keep_open = await svc._handle_stream_message("acc-1", "琦", frame)
        await asyncio.sleep(0)

    assert keep_open is True
    bcast.assert_not_awaited()
    acc_cb.assert_awaited_once_with("acc-1")


@pytest.mark.asyncio
async def test_listen_key_expired_returns_false_to_force_reconnect():
    svc = UserDataStreamService()
    keep_open = await svc._handle_stream_message(
        "acc-1", "琦", json.dumps({"e": "listenKeyExpired"})
    )
    assert keep_open is False


def test_binance_ws_routes_use_2026_dedicated_paths():
    from app.services.user_data_ws import USER_STREAM_WS_BASE
    from app.services.binance.ws import BinanceWebSocketClient

    assert USER_STREAM_WS_BASE == "wss://fstream.binance.com/private/ws"
    assert "/market/" in BinanceWebSocketClient.PRIMARY_URL
    assert "/market/" in BinanceWebSocketClient.FALLBACK_URL
    assert BinanceWebSocketClient.PRIMARY_URL != BinanceWebSocketClient.FALLBACK_URL
