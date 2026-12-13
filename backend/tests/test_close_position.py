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
from app.api.positions import (
    CancelOpenOrderRequest,
    ClosePositionRequest,
    _account_can_trade,
    cancel_open_order,
    close_position,
)
from app.services.binance.rest import BinanceAPIError
from app.services.position_closer import (
    align_price_to_tick_size,
    build_limit_close_order_params,
    build_market_close_order_params,
    close_position_limit,
    close_position_market,
    find_conflicting_close_order,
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


def test_limit_close_params_and_tick_size_alignment():
    assert align_price_to_tick_size(Decimal("0.11437"), Decimal("0.0001")) == "0.1143"
    assert align_price_to_tick_size(Decimal("123.43"), Decimal("0.05")) == "123.4"
    with pytest.raises(ValueError, match="最小变动单位"):
        align_price_to_tick_size(Decimal("0.00001"), Decimal("0.0001"))

    p_oneway = build_limit_close_order_params("EDENUSDT", "BOTH", "-2186", "0.1050")
    assert p_oneway["type"] == "LIMIT"
    assert p_oneway["timeInForce"] == "GTC"
    assert p_oneway["side"] == "BUY"
    assert p_oneway["price"] == "0.1050"
    assert p_oneway["reduceOnly"] == "true"
    assert "positionSide" not in p_oneway

    p_hedge = build_limit_close_order_params("ETHUSDT", "LONG", "1.5", "3200.5")
    assert p_hedge["type"] == "LIMIT"
    assert p_hedge["side"] == "SELL"
    assert p_hedge["positionSide"] == "LONG"
    assert "reduceOnly" not in p_hedge


@pytest.mark.asyncio
async def test_limit_close_blocks_duplicate_open_order_and_succeeds_when_clear(temp_master_key):
    from app.security import AESCipher
    from app.services import position_closer as pc_mod

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("k")
    s_enc, s_nonce = cipher.encrypt("s")
    account = {
        "id": "acc-lim",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
    }

    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_position_risk = AsyncMock(
        return_value=[{"symbol": "EDENUSDT", "positionSide": "BOTH", "positionAmt": "-2186"}]
    )
    fake_client.get_exchange_info = AsyncMock(
        return_value={
            "symbols": [
                {
                    "symbol": "EDENUSDT",
                    "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.0001"}],
                }
            ]
        }
    )
    fake_client.close = AsyncMock()

    # Case 1: duplicate reduceOnly BUY order already open -> raises ValueError (409)
    fake_client.get_open_orders = AsyncMock(
        return_value=[
            {"orderId": 999, "symbol": "EDENUSDT", "side": "BUY", "positionSide": "BOTH", "reduceOnly": True, "price": "0.1050"}
        ]
    )

    orig_key_path = pc_mod.config.MASTER_KEY_PATH
    pc_mod.config.MASTER_KEY_PATH = temp_master_key
    pc_mod._symbol_filters_cache.clear()
    pc_mod._symbol_filters_loaded_at = 0.0
    try:
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(ValueError, match="已有平仓挂单 #999"):
                await close_position_limit(account=account, symbol="EDENUSDT", price="0.1020", position_side="BOTH")

        # Case 2: no conflicting open order -> aligns tickSize & places LIMIT GTC order
        fake_client.get_open_orders = AsyncMock(return_value=[])
        fake_client.place_order = AsyncMock(
            return_value={"orderId": 1001, "status": "NEW", "origQty": "2186", "executedQty": "0", "avgPrice": "0"}
        )
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            res = await close_position_limit(account=account, symbol="EDENUSDT", price="0.10237", position_side="BOTH")
            assert res["success"] is True
            assert res["order_type"] == "LIMIT"
            assert res["status"] == "NEW"
            assert res["price"] == 0.1023
            assert res["order_ids"] == [1001]
    finally:
        pc_mod.config.MASTER_KEY_PATH = orig_key_path


@pytest.mark.asyncio
async def test_cancel_open_order_403_clear_message():
    from app.api import positions as pos_api

    readonly_acc = {
        "id": "acc-ro",
        "label": "只读",
        "permissions": json.dumps({"enableFutures": False, "enableWithdrawals": False}),
    }
    with patch.object(pos_api, "get_read_conn"), patch.object(
        pos_api.AccountsRepository, "get_by_id", return_value=readonly_acc
    ):
        with pytest.raises(HTTPException) as exc:
            await cancel_open_order(
                CancelOpenOrderRequest(account_id="acc-ro", symbol="EDENUSDT", order_id="1001"),
                username="admin",
            )
        assert exc.value.status_code == 403
        assert "无法撤单" in exc.value.detail
        assert "币安 App" in exc.value.detail


@pytest.mark.asyncio
async def test_limit_order_tracker_multi_order_keys_and_fill_tg(temp_master_key):
    from app.security import AESCipher
    from app.services import limit_order_tracker as lot_mod
    from app.services.limit_order_tracker import LimitOrderTracker, format_limit_fill_tg_html

    # Verify HTML formatting includes estimated PnL
    msg_html = format_limit_fill_tg_html("琦", "EDENUSDT", "BUY", 2186, 0.105, 1001, entry_price=0.11432)
    assert "限价平仓已成交" in msg_html
    assert "EDENUSDT" in msg_html
    assert "+20.37 USDT" in msg_html

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("k")
    s_enc, s_nonce = cipher.encrypt("s")
    account = {
        "id": "acc-1",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
    }

    tracker = LimitOrderTracker()
    # Two orders on same account & symbol have distinct keys (account|symbol|order_id)
    k1 = tracker.track("acc-1", "琦", "EDENUSDT", 1001, "BUY", "BOTH", 2186, 0.105, entry_price=0.11432)
    k2 = tracker.track("acc-1", "琦", "EDENUSDT", 1002, "BUY", "BOTH", 1000, 0.100, entry_price=0.11432)
    assert k1 != k2
    assert len(tracker._orders) == 2

    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_order = AsyncMock(
        side_effect=[
            {"orderId": 1001, "status": "FILLED", "executedQty": "2186", "avgPrice": "0.105"},
            {"orderId": 1002, "status": "CANCELED", "executedQty": "0", "avgPrice": "0"},
        ]
    )
    fake_client.close = AsyncMock()
    tg_mock = AsyncMock(return_value=True)

    orig_key_path = lot_mod.config.MASTER_KEY_PATH
    lot_mod.config.MASTER_KEY_PATH = temp_master_key
    try:
        with (
            patch.object(lot_mod, "get_read_conn"),
            patch.object(lot_mod.AccountsRepository, "get_by_id", return_value=account),
            patch.object(lot_mod, "BinanceRESTClient", return_value=fake_client),
            patch.object(lot_mod, "send_limit_fill_telegram", new=tg_mock),
        ):
            filled = await tracker.poll_once()
    finally:
        lot_mod.config.MASTER_KEY_PATH = orig_key_path

    assert filled == 1
    assert len(tracker._orders) == 0  # both FILLED and CANCELED removed
    tg_mock.assert_awaited_once()


def test_binance_unknown_outcome_classification():
    assert BinanceAPIError(503, None, "Unknown error, please check your request").is_unknown_outcome is True
    assert BinanceAPIError(503, None, "Service Unavailable").is_unknown_outcome is False
    assert BinanceAPIError(400, -1006, "UNEXPECTED_RESP").is_unknown_outcome is True
    assert BinanceAPIError(400, -1007, "TIMEOUT").is_unknown_outcome is True
    assert BinanceAPIError(400, -2015, "Invalid API-key").is_unknown_outcome is False


@pytest.mark.asyncio
async def test_algo_cancel_2011_warns_when_algo_orders_still_remain():
    from app.services.position_closer import _cancel_symbol_orders_best_effort

    fake_client = AsyncMock()
    fake_client.cancel_all_open_orders = AsyncMock(return_value={"code": 200})
    fake_client.cancel_all_algo_open_orders = AsyncMock(
        side_effect=BinanceAPIError(400, -2011, "CANCEL_REJECTED")
    )
    fake_client.get_open_algo_orders = AsyncMock(return_value=[{"algoId": 777}])

    ok, warn = await _cancel_symbol_orders_best_effort(fake_client, "琦", "EDENUSDT")
    assert ok is False
    assert warn is not None and "条件单撤销未确认" in warn


@pytest.mark.asyncio
async def test_broadcaster_queues_discrete_alerts_without_overwriting():
    from app.services.broadcaster import Broadcaster

    b = Broadcaster()
    await b.broadcast("alert", {"symbol": "BTCUSDT"})
    await b.broadcast("alert", {"symbol": "ETHUSDT"})
    await b.broadcast("rates", [{"symbol": "BTCUSDT"}])
    await b.broadcast("rates", [{"symbol": "ETHUSDT"}])

    assert len(b.pending_events) == 2
    assert len(b.pending_messages) == 1


@pytest.mark.asyncio
async def test_unknown_recovery_checks_real_status_and_executed_qty(temp_master_key):
    from app.security import AESCipher
    from app.services import position_closer as pc_mod
    from app.services.position_closer import UnknownExecutionError

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("k")
    s_enc, s_nonce = cipher.encrypt("s")
    account = {
        "id": "acc-rec",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
    }

    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_position_risk = AsyncMock(
        return_value=[{"symbol": "EDENUSDT", "positionSide": "BOTH", "positionAmt": "10"}]
    )
    fake_client.place_order = AsyncMock(
        side_effect=BinanceAPIError(503, None, "Unknown error, please check")
    )
    fake_client.close = AsyncMock()

    orig_key_path = pc_mod.config.MASTER_KEY_PATH
    pc_mod.config.MASTER_KEY_PATH = temp_master_key
    try:
        # 1) Market recovery returns NEW with executedQty=0 -> MUST raise UnknownExecutionError (not filled 10!)
        fake_client.get_order = AsyncMock(
            return_value={"orderId": 201, "status": "NEW", "executedQty": "0", "avgPrice": "0"}
        )
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(UnknownExecutionError, match="尚未确认成交"):
                await close_position_market(account=account, symbol="EDENUSDT", cancel_open_orders=False)

        # 2) Market recovery returns EXPIRED with executedQty=0 -> MUST raise LookupError (not filled 10!)
        fake_client.get_order = AsyncMock(
            return_value={"orderId": 202, "status": "EXPIRED", "executedQty": "0", "avgPrice": "0"}
        )
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(LookupError, match="未成交"):
                await close_position_market(account=account, symbol="EDENUSDT", cancel_open_orders=False)

        # 3) Market recovery returns PARTIALLY_FILLED 3/10 -> MUST mark partial=True, executed_qty=3
        fake_client.get_order = AsyncMock(
            return_value={"orderId": 203, "status": "PARTIALLY_FILLED", "executedQty": "3", "avgPrice": "0.12"}
        )
        with (
            patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client),
            patch.object(pc_mod, "_refresh_account_after_close", new=AsyncMock()),
        ):
            res = await close_position_market(account=account, symbol="EDENUSDT", cancel_open_orders=False)
            assert res["partial"] is True
            assert res["executed_qty"] == 3.0

        # 4) Direction flip guard: expected SHORT but live is +10 LONG -> ValueError (409)
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(ValueError, match="持仓方向已反转"):
                await close_position_market(
                    account=account,
                    symbol="EDENUSDT",
                    cancel_open_orders=False,
                    expected_direction="SHORT",
                )

        # 5) Limit recovery returns CANCELED with executedQty=0 -> MUST fail, not track
        fake_client.get_open_orders = AsyncMock(return_value=[])
        fake_client.get_exchange_info = AsyncMock(
            return_value={"symbols": [{"symbol": "EDENUSDT", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.0001"}]}]}
        )
        fake_client.get_order = AsyncMock(
            return_value={"orderId": 204, "status": "CANCELED", "origQty": "10", "executedQty": "0", "avgPrice": "0"}
        )
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(LookupError, match="未挂出"):
                await close_position_limit(account=account, symbol="EDENUSDT", price="0.15")
            assert len(pc_mod.limit_order_tracker._orders) == 0
    finally:
        pc_mod.config.MASTER_KEY_PATH = orig_key_path


@pytest.mark.asyncio
async def test_open_orders_reports_partial_errors_when_binance_fails(temp_master_key):
    from app.security import AESCipher
    from app.services import position_closer as pc_mod

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("k")
    s_enc, s_nonce = cipher.encrypt("s")
    account = {
        "id": "acc-err",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
        "permissions": "{}",
    }

    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_open_orders = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
    fake_client.get_open_algo_orders = AsyncMock(side_effect=httpx.ReadTimeout("timeout"))
    fake_client.close = AsyncMock()

    orig_key_path = pc_mod.config.MASTER_KEY_PATH
    pc_mod.config.MASTER_KEY_PATH = temp_master_key
    try:
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            items, errors = await pc_mod.list_open_orders_for_accounts([account])
    finally:
        pc_mod.config.MASTER_KEY_PATH = orig_key_path

    assert items == []
    assert len(errors) == 2
    assert {e["source"] for e in errors} == {"standard", "algo"}


@pytest.mark.asyncio
async def test_local_timeout_recovers_via_client_oid_and_cancel_then_fail_warns(temp_master_key):
    from app.security import AESCipher
    from app.services import position_closer as pc_mod

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("k")
    s_enc, s_nonce = cipher.encrypt("s")
    account = {
        "id": "acc-t",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
    }

    fake_client = AsyncMock()
    fake_client.align_clock = AsyncMock()
    fake_client.get_position_risk = AsyncMock(
        return_value=[{"symbol": "EDENUSDT", "positionSide": "BOTH", "positionAmt": "10"}]
    )
    fake_client.close = AsyncMock()

    orig_key_path = pc_mod.config.MASTER_KEY_PATH
    pc_mod.config.MASTER_KEY_PATH = temp_master_key
    try:
        # 1) Local httpx.ReadTimeout triggers origClientOrderId lookup -> recovers FILLED order
        fake_client.place_order = AsyncMock(side_effect=httpx.ReadTimeout("local timeout"))
        fake_client.get_order = AsyncMock(
            return_value={"orderId": 301, "status": "FILLED", "executedQty": "10", "avgPrice": "0.12"}
        )
        with (
            patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client),
            patch.object(pc_mod, "_refresh_account_after_close", new=AsyncMock()),
        ):
            res = await close_position_market(account=account, symbol="EDENUSDT", cancel_open_orders=False)
            assert res["success"] is True
            assert res["executed_qty"] == 10.0
            fake_client.get_order.assert_awaited_once()

        # 2) Cancel open orders succeeds, then close fails -> error explicitly warns SL/TP were cancelled
        fake_client.cancel_all_open_orders = AsyncMock(return_value={"code": 200})
        fake_client.cancel_all_algo_open_orders = AsyncMock(return_value={"code": 200})
        fake_client.place_order = AsyncMock(
            side_effect=BinanceAPIError(400, -2015, "Invalid API-key")
        )
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(BinanceAPIError) as exc_info:
                await close_position_market(account=account, symbol="EDENUSDT", cancel_open_orders=True)
            assert "止盈/止损" in exc_info.value.msg and "撤销" in exc_info.value.msg

        # 3) Partial cancel (standard ok, algo unconfirmed) + close fails -> still warns!
        fake_client.cancel_all_open_orders = AsyncMock(return_value={"code": 200})
        fake_client.cancel_all_algo_open_orders = AsyncMock(side_effect=BinanceAPIError(400, -2011, "Unknown"))
        fake_client.get_open_algo_orders = AsyncMock(return_value=[{"algoId": 99}])
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(BinanceAPIError) as exc_partial:
                await close_position_market(account=account, symbol="EDENUSDT", cancel_open_orders=True)
            assert "止盈/止损" in exc_partial.value.msg and "撤销" in exc_partial.value.msg

        # 4) Cancel succeeds + close returns terminal EXPIRED (0 filled) -> LookupError still warns!
        fake_client.cancel_all_algo_open_orders = AsyncMock(return_value={"code": 200})
        fake_client.place_order = AsyncMock(
            return_value={"orderId": 302, "status": "EXPIRED", "executedQty": "0", "avgPrice": "0"}
        )
        with patch.object(pc_mod, "BinanceRESTClient", return_value=fake_client):
            with pytest.raises(LookupError) as exc_expired:
                await close_position_market(account=account, symbol="EDENUSDT", cancel_open_orders=True)
            assert "止盈/止损" in str(exc_expired.value) and "撤销" in str(exc_expired.value)
    finally:
        pc_mod.config.MASTER_KEY_PATH = orig_key_path


@pytest.mark.asyncio
async def test_last_position_closed_trade_sync_failure_retries_on_empty_positions(temp_master_key):
    from app.security import AESCipher
    from app.services import accounts as acc_mod

    cipher = AESCipher(temp_master_key)
    k_enc, k_nonce = cipher.encrypt("k")
    s_enc, s_nonce = cipher.encrypt("s")
    account = {
        "id": "acc-retry",
        "label": "琦",
        "api_key_enc": k_enc,
        "api_key_nonce": k_nonce,
        "api_secret_enc": s_enc,
        "api_secret_nonce": s_nonce,
    }

    orig_key_path = acc_mod.config.MASTER_KEY_PATH
    acc_mod.config.MASTER_KEY_PATH = temp_master_key
    try:
        svc = acc_mod.AccountsSyncService()
        svc.prev_positions["acc-retry"] = {("ICNTUSDT", "BOTH"): -780.0}

        fake_client = AsyncMock()
        fake_client.get_position_risk = AsyncMock(return_value=[])
        fake_client.get_account = AsyncMock(
            return_value={
                "totalMarginBalance": "43.97",
                "availableBalance": "43.97",
                "totalUnrealizedProfit": "0",
            }
        )
        fake_client.get_user_trades = AsyncMock(
            side_effect=[
                RuntimeError("temporary trade fetch error"),
                [{"id": 1, "symbol": "ICNTUSDT", "side": "BUY", "price": "0.32", "qty": "780", "realizedPnl": "5", "time": 1700000000000}],
            ]
        )
        fake_client.close = AsyncMock()

        with (
            patch.object(acc_mod, "BinanceRESTClient", return_value=fake_client),
            patch.object(acc_mod, "execute_write", new=AsyncMock()),
        ):
            # Cycle 1: position dropped to 0, trade sync fails -> queued in pending_trade_retry
            ok1 = await svc.sync_account(account)
            assert ok1 is True
            assert svc.pending_trade_retry.get("acc-retry") == {"ICNTUSDT"}

            # Cycle 2: positions still empty -> must retry ICNTUSDT and clear pending_trade_retry
            ok2 = await svc.sync_account(account)
            assert ok2 is True
            assert "acc-retry" not in svc.pending_trade_retry
            assert fake_client.get_user_trades.await_count == 2
    finally:
        acc_mod.config.MASTER_KEY_PATH = orig_key_path


@pytest.mark.asyncio
async def test_broadcaster_slow_client_gets_disconnect_sentinel():
    import asyncio
    from app.services.broadcaster import Broadcaster

    b = Broadcaster()
    q = asyncio.Queue()
    for i in range(100):
        q.put_nowait(f"msg-{i}")
    await b.register(q)
    await b.broadcast("rates", [{"symbol": "BTCUSDT"}])

    b.running = True
    worker = asyncio.create_task(b._broadcast_worker())
    await asyncio.sleep(1.15)
    b.running = False
    worker.cancel()
    try:
        await worker
    except asyncio.CancelledError:
        pass

    assert q not in b.connections
    assert q.get_nowait() is None
