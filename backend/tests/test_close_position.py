"""
Unit tests for v1.3.3 one-click MARKET position close & dual-mode API permission checks:
- One-Way Mode (BOTH) sends reduceOnly="true" + unique newClientOrderId
- Hedge Mode (LONG/SHORT) sends positionSide and NEVER sends reduceOnly (-1106)
- Decimal chunking for MARKET_LOT_SIZE.maxQty + minQty rebalancing + partial fill reporting
- Cancel-before-close (both standard allOpenOrders + conditional algoOpenOrders)
- Hedge direction mismatch error wording
- Backend 403 gate (_account_can_trade blocks missing futures OR enabled withdrawals)
- Timeout returns 504 "unknown outcome" instead of 500 failure
"""

from decimal import Decimal
import json
from unittest.mock import AsyncMock, patch
from fastapi import HTTPException
import httpx
import pytest

from app.api.accounts import _run_account_permission_test
from app.api.positions import ClosePositionRequest, _account_can_trade, close_position
from app.services.binance.rest import BinanceAPIError
from app.services.position_closer import (
    build_market_close_order_params,
    close_position_market,
    split_quantity_by_max_qty,
)


def test_one_way_mode_close_params():
    long_params = build_market_close_order_params("BTCUSDT", "BOTH", "0.1250")
    assert long_params["side"] == "SELL"
    assert long_params["type"] == "MARKET"
    assert long_params["quantity"] == "0.125"
    assert long_params["reduceOnly"] == "true"
    assert long_params["newClientOrderId"].startswith("cm_")
    assert "positionSide" not in long_params

    short_params = build_market_close_order_params("EDENUSDT", "BOTH", "-2186")
    assert short_params["side"] == "BUY"
    assert short_params["quantity"] == "2186"
    assert short_params["reduceOnly"] == "true"
    assert "positionSide" not in short_params


def test_hedge_mode_close_params_omit_reduce_only():
    long_params = build_market_close_order_params("ETHUSDT", "LONG", "1.5")
    assert long_params["side"] == "SELL"
    assert long_params["positionSide"] == "LONG"
    assert long_params["quantity"] == "1.5"
    assert "reduceOnly" not in long_params

    short_params = build_market_close_order_params("ETHUSDT", "SHORT", "-2.25")
    assert short_params["side"] == "BUY"
    assert short_params["positionSide"] == "SHORT"
    assert short_params["quantity"] == "2.25"
    assert "reduceOnly" not in short_params


def test_split_quantity_by_max_qty_and_min_qty_rebalance():
    chunks = split_quantity_by_max_qty(Decimal("2500"), Decimal("1000"), Decimal("1"))
    assert chunks == ["1000", "1000", "500"]

    chunks_dec = split_quantity_by_max_qty(Decimal("1.25"), Decimal("0.5"), Decimal("0.01"))
    assert chunks_dec == ["0.5", "0.5", "0.25"]

    # Remainder 5 < minQty 10 -> rebalance last two chunks evenly into [502, 503]
    rebalanced = split_quantity_by_max_qty(
        Decimal("1005"), Decimal("1000"), Decimal("1"), Decimal("10")
    )
    assert rebalanced == ["502", "503"]


@pytest.mark.asyncio
async def test_cancel_runs_before_close_and_auto_splits_on_4005(temp_master_key):
    from app.security import AESCipher
    from app.services import position_closer as pc_mod

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("test_key")
    s_enc, s_nonce = cipher.encrypt("test_secret")

    account = {
        "id": "acc-1",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
    }

    call_order = []

    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_position_risk = AsyncMock(
        return_value=[{"symbol": "EDENUSDT", "positionSide": "BOTH", "positionAmt": "-2500"}]
    )
    fake_client.get_exchange_info = AsyncMock(
        return_value={
            "symbols": [
                {
                    "symbol": "EDENUSDT",
                    "filters": [
                        {
                            "filterType": "MARKET_LOT_SIZE",
                            "maxQty": "1000",
                            "stepSize": "1",
                            "minQty": "10",
                        }
                    ],
                }
            ]
        }
    )

    async def _cancel_std(sym):
        call_order.append("cancel_std")
        return {"code": 200}

    async def _cancel_algo(sym):
        call_order.append("cancel_algo")
        return {"code": 200}

    order_responses = [
        BinanceAPIError(400, -4005, "Quantity greater than max quantity"),
        {"orderId": 101, "executedQty": "1000", "avgPrice": "0.11"},
        {"orderId": 102, "executedQty": "1000", "avgPrice": "0.11"},
        {"orderId": 103, "executedQty": "500", "avgPrice": "0.12"},
    ]

    async def _place(params):
        call_order.append("place_order")
        nxt = order_responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    fake_client.cancel_all_open_orders = AsyncMock(side_effect=_cancel_std)
    fake_client.cancel_all_algo_open_orders = AsyncMock(side_effect=_cancel_algo)
    fake_client.place_order = AsyncMock(side_effect=_place)
    fake_client.close = AsyncMock()

    orig_key_path = pc_mod.config.MASTER_KEY_PATH
    pc_mod.config.MASTER_KEY_PATH = temp_master_key
    try:
        with (
            patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client),
            patch.object(pc_mod, "_refresh_account_after_close", new=AsyncMock()),
        ):
            res = await close_position_market(
                account=account,
                symbol="EDENUSDT",
                position_side="BOTH",
                cancel_open_orders=True,
                operator="admin",
            )
    finally:
        pc_mod.config.MASTER_KEY_PATH = orig_key_path

    # Cancel (standard + algo) MUST execute before any place_order call
    assert call_order[:2] == ["cancel_std", "cancel_algo"]
    assert call_order[2] == "place_order"
    assert res["success"] is True
    assert res["partial"] is False
    assert res["executed_qty"] == 2500.0
    assert res["order_ids"] == [101, 102, 103]
    assert res["cancelled_open_orders"] is True


@pytest.mark.asyncio
async def test_hedge_mismatch_raises_clear_message(temp_master_key):
    from app.security import AESCipher
    from app.services import position_closer as pc_mod

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("k")
    s_enc, s_nonce = cipher.encrypt("s")
    account = {
        "id": "acc-2",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
    }

    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_position_risk = AsyncMock(
        return_value=[{"symbol": "ETHUSDT", "positionSide": "LONG", "positionAmt": "1.0"}]
    )
    fake_client.close = AsyncMock()

    orig_key_path = pc_mod.config.MASTER_KEY_PATH
    pc_mod.config.MASTER_KEY_PATH = temp_master_key
    try:
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(LookupError, match="持仓方向不匹配"):
                await close_position_market(account=account, symbol="ETHUSDT", position_side="BOTH")
    finally:
        pc_mod.config.MASTER_KEY_PATH = orig_key_path


def test_account_can_trade_blocks_withdrawals():
    assert _account_can_trade({"enableFutures": True, "enableWithdrawals": False}) is True
    assert _account_can_trade({"enableFutures": True, "enableWithdrawals": True}) is False
    assert _account_can_trade({"enableFutures": False, "enableWithdrawals": False}) is False
    assert _account_can_trade(None) is False


@pytest.mark.asyncio
async def test_close_position_endpoint_403_gate_and_504_timeout():
    from app.api import positions as pos_api

    readonly_acc = {
        "id": "acc-ro",
        "label": "只读",
        "permissions": json.dumps({"enableFutures": False, "enableWithdrawals": False}),
    }
    tradable_acc = {
        "id": "acc-tr",
        "label": "可平仓",
        "permissions": json.dumps({"enableFutures": True, "enableWithdrawals": False}),
    }

    with patch.object(pos_api, "get_read_conn"), patch.object(
        pos_api.AccountsRepository, "get_by_id", return_value=readonly_acc
    ):
        with pytest.raises(HTTPException) as exc_403:
            await close_position(
                ClosePositionRequest(account_id="acc-ro", symbol="BTCUSDT"), username="admin"
            )
        assert exc_403.value.status_code == 403

    with (
        patch.object(pos_api, "get_read_conn"),
        patch.object(pos_api.AccountsRepository, "get_by_id", return_value=tradable_acc),
        patch.object(
            pos_api,
            "close_position_market",
            new=AsyncMock(side_effect=httpx.ReadTimeout("timed out")),
        ),
    ):
        with pytest.raises(HTTPException) as exc_504:
            await close_position(
                ClosePositionRequest(account_id="acc-tr", symbol="BTCUSDT"), username="admin"
            )
        assert exc_504.value.status_code == 504
        assert "可能已成交" in exc_504.value.detail


@pytest.mark.asyncio
async def test_permission_test_allows_futures_with_ip_restrict_without_warning():
    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_api_restrictions = AsyncMock(
        return_value={
            "enableReading": True,
            "enableFutures": True,
            "enableWithdrawals": False,
            "enableSpotAndMarginTrading": False,
            "ipRestrict": True,
        }
    )
    fake_client.close = AsyncMock()

    with patch("app.services.binance.rest.BinanceRESTClient", return_value=fake_client):
        res = await _run_account_permission_test("k", "s")

    assert res["valid"] is True
    assert res["enableFutures"] is True
    assert res["messages"] == []


def test_audit_logger_isolated_to_trading_log(tmp_path):
    from loguru import logger
    from app.logging_setup import audit_logger

    trading_file = tmp_path / "trading.log"
    sink_id = logger.add(
        str(trading_file),
        filter=lambda record: bool(record["extra"].get("audit")),
        format="{level} | {message}",
        level="INFO",
    )
    try:
        logger.info("regular runtime noise should not enter trading.log")
        audit_logger.info("CLOSE_POSITION status=FILLED symbol=EDENUSDT qty=2186")
    finally:
        logger.remove(sink_id)

    content = trading_file.read_text(encoding="utf-8")
    assert "CLOSE_POSITION status=FILLED symbol=EDENUSDT qty=2186" in content
    assert "regular runtime noise" not in content
