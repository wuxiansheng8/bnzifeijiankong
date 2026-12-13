"""
One-click MARKET position close service for Binance USD-M Futures.

Follows official Binance Futures POST /fapi/v1/order rules:
- One-Way Mode (positionSide == "BOTH"): send opposite `side` + `reduceOnly="true"`.
- Hedge Mode (positionSide in ("LONG", "SHORT")): send opposite `side` + `positionSide`,
  and NEVER send `reduceOnly` (otherwise Binance rejects with -1106).
- Cancels open orders BEFORE placing the close order (both standard `/fapi/v1/allOpenOrders`
  and conditional/algo `/fapi/v1/algoOpenOrders`) to avoid non-reduceOnly resting orders
  filling in the opposite direction after close.
- Always re-queries live /fapi/v3/positionRisk?symbol=... before ordering so quantity
  matches real exchange state and preserves Binance's native stepSize precision.
- Automatically splits orders by MARKET_LOT_SIZE.maxQty if Binance returns -4005,
  balancing the final two chunks when the remainder would fall below minQty, and
  surfaces `partial=True` if a later chunk fails after earlier chunks already filled.
"""

import asyncio
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
import json
import secrets
import time
from typing import Dict, List, Optional, Tuple
import httpx
from loguru import logger

from app.config import load_settings
from app.db import execute_write, get_read_conn
from app.logging_setup import audit_logger
from app.repository.account_balance_repo import AccountBalanceRepository
from app.repository.accounts_repo import AccountsRepository
from app.repository.positions_repo import PositionsRepository
from app.repository.trades_repo import TradesRepository
from app.security import AESCipher
from app.services.binance.parser import parse_account, parse_position_risk, parse_user_trades
from app.services.binance.rest import BinanceAPIError, BinanceRESTClient
from app.services.broadcaster import broadcaster
from app.services.limit_order_tracker import limit_order_tracker, send_limit_fill_telegram

config = load_settings()


class UnknownExecutionError(Exception):
    """Raised when Binance returns an unknown-outcome error (503 Unknown error / -1006 / -1007)."""
    pass

# Per-(account_id, symbol, position_side) lock to prevent duplicate submits from rapid clicks
# (ADR-001: app runs as single-worker FastAPI process)
_close_locks: Dict[Tuple[str, str, str], asyncio.Lock] = {}

# 1-hour in-memory cache for exchangeInfo PRICE_FILTER & MARKET_LOT_SIZE per symbol
_EXCHANGE_FILTER_TTL_SEC = 3600
_symbol_filters_cache: Dict[str, Dict[str, Decimal]] = {}
_symbol_filters_loaded_at: float = 0.0


def account_can_trade(raw_permissions: object) -> bool:
    """Single source of truth: True iff enableFutures is on and enableWithdrawals is off."""
    if not raw_permissions:
        return False
    if isinstance(raw_permissions, str):
        try:
            raw_permissions = json.loads(raw_permissions)
        except Exception:
            return False
    if isinstance(raw_permissions, dict):
        if raw_permissions.get("enableWithdrawals", False):
            return False
        return bool(raw_permissions.get("enableFutures", False))
    return False


def _get_close_lock(account_id: str, symbol: str, position_side: str) -> asyncio.Lock:
    key = (account_id, symbol.upper(), position_side.upper())
    lock = _close_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _close_locks[key] = lock
    return lock


def format_decimal_plain(val: Decimal) -> str:
    """Format Decimal without scientific notation or trailing fractional zeros."""
    normalized = val.normalize()
    s = format(normalized, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def generate_client_order_id() -> str:
    """Generate a unique client order id (<= 36 chars, Binance-safe charset)."""
    return f"cm_{int(time.time() * 1000)}_{secrets.token_hex(4)}"


def build_market_close_order_params(
    symbol: str,
    position_side: str,
    raw_position_amt: str,
    quantity_override: Optional[str] = None,
    client_order_id: Optional[str] = None,
) -> Dict[str, str]:
    """
    Build Binance POST /fapi/v1/order parameters for closing a position at MARKET.
    Raises ValueError if position amount is zero.
    """
    amt = Decimal(str(raw_position_amt).strip())
    if amt == 0:
        raise ValueError("Position amount is zero")

    side = "SELL" if amt > 0 else "BUY"
    pos_side = (position_side or "BOTH").upper()
    qty_str = quantity_override if quantity_override is not None else format_decimal_plain(abs(amt))

    params: Dict[str, str] = {
        "symbol": symbol.upper(),
        "side": side,
        "type": "MARKET",
        "quantity": qty_str,
        "newOrderRespType": "RESULT",
        "newClientOrderId": client_order_id or generate_client_order_id(),
    }

    if pos_side in ("LONG", "SHORT"):
        # Hedge Mode: MUST pass positionSide and MUST NOT pass reduceOnly (-1106)
        params["positionSide"] = pos_side
    else:
        # One-Way Mode: reduceOnly="true" guarantees we never flip into opposite position
        params["reduceOnly"] = "true"

    return params


def align_price_to_tick_size(price: Decimal, tick_size: Optional[Decimal]) -> str:
    """Align price down to Binance PRICE_FILTER.tickSize; reject prices below 1 tick."""
    if price <= 0:
        raise ValueError("委托价格必须大于 0")
    if tick_size and tick_size > 0:
        steps = (price / tick_size).to_integral_value(rounding=ROUND_DOWN)
        aligned = steps * tick_size
        if aligned <= 0:
            raise ValueError(
                f"委托价格低于交易所最小变动单位 {format_decimal_plain(tick_size)}"
            )
        return format_decimal_plain(aligned)
    return format_decimal_plain(price)


def build_limit_close_order_params(
    symbol: str,
    position_side: str,
    raw_position_amt: str,
    price_str: str,
    client_order_id: Optional[str] = None,
) -> Dict[str, str]:
    """
    Build Binance POST /fapi/v1/order parameters for a LIMIT GTC close order.
    - One-Way Mode (BOTH): includes reduceOnly="true".
    - Hedge Mode (LONG/SHORT): includes positionSide and NEVER includes reduceOnly (-1106).
    """
    amt = Decimal(str(raw_position_amt).strip())
    if amt == 0:
        raise ValueError("Position amount is zero")

    side = "SELL" if amt > 0 else "BUY"
    pos_side = (position_side or "BOTH").upper()
    qty_str = format_decimal_plain(abs(amt))

    params: Dict[str, str] = {
        "symbol": symbol.upper(),
        "side": side,
        "type": "LIMIT",
        "timeInForce": "GTC",
        "price": price_str,
        "quantity": qty_str,
        "newOrderRespType": "RESULT",
        "newClientOrderId": client_order_id or generate_client_order_id(),
    }

    if pos_side in ("LONG", "SHORT"):
        params["positionSide"] = pos_side
    else:
        params["reduceOnly"] = "true"

    return params


def find_conflicting_close_order(
    open_orders: List[dict], close_side: str, position_side: str
) -> Optional[dict]:
    """
    Detect if an existing open order already targets closing the same side/positionSide,
    preventing duplicate conflicting reduce-only close orders on the same position.
    """
    target_pside = (position_side or "BOTH").upper()
    for order in open_orders:
        if str(order.get("side", "")).upper() != close_side:
            continue
        o_pside = str(order.get("positionSide", "BOTH")).upper()
        if target_pside in ("LONG", "SHORT"):
            if o_pside == target_pside:
                return order
        else:
            if o_pside == "BOTH" and bool(order.get("reduceOnly")):
                return order
    return None


async def _get_symbol_filters(client: BinanceRESTClient, symbol: str) -> Dict[str, Decimal]:
    """Return cached PRICE_FILTER.tickSize & MARKET_LOT_SIZE limits for a symbol (1h TTL)."""
    global _symbol_filters_loaded_at
    sym = symbol.upper()
    now = time.monotonic()
    if (now - _symbol_filters_loaded_at) > _EXCHANGE_FILTER_TTL_SEC or sym not in _symbol_filters_cache:
        ex_info = await client.get_exchange_info()
        parsed: Dict[str, Dict[str, Decimal]] = {}
        for sym_info in ex_info.get("symbols", []):
            sname = str(sym_info.get("symbol", "")).upper()
            if not sname:
                continue
            entry: Dict[str, Decimal] = {}
            lot_fallback: Dict[str, Decimal] = {}
            for flt in sym_info.get("filters", []):
                ftype = flt.get("filterType")
                if ftype == "PRICE_FILTER" and flt.get("tickSize"):
                    entry["tickSize"] = Decimal(str(flt["tickSize"]))
                elif ftype == "MARKET_LOT_SIZE":
                    entry["maxQty"] = Decimal(str(flt["maxQty"]))
                    entry["stepSize"] = Decimal(str(flt["stepSize"]))
                    entry["minQty"] = Decimal(str(flt.get("minQty", "0")))
                elif ftype == "LOT_SIZE":
                    lot_fallback["maxQty"] = Decimal(str(flt["maxQty"]))
                    lot_fallback["stepSize"] = Decimal(str(flt["stepSize"]))
                    lot_fallback["minQty"] = Decimal(str(flt.get("minQty", "0")))
            for k, v in lot_fallback.items():
                entry.setdefault(k, v)
            parsed[sname] = entry
        _symbol_filters_cache.clear()
        _symbol_filters_cache.update(parsed)
        _symbol_filters_loaded_at = now
    return _symbol_filters_cache.get(sym, {})


def split_quantity_by_max_qty(
    total_qty: Decimal,
    max_qty: Decimal,
    step_size: Optional[Decimal] = None,
    min_qty: Optional[Decimal] = None,
) -> List[str]:
    """
    Split a large close quantity into chunks <= max_qty aligned to step_size.
    If the final chunk would be smaller than min_qty (and >= 2 chunks exist),
    rebalance the last two chunks evenly so every chunk satisfies [min_qty, max_qty].
    """
    if total_qty <= 0 or max_qty <= 0:
        return []

    chunk_limit = max_qty
    if step_size and step_size > 0:
        chunk_limit = (max_qty / step_size).to_integral_value(rounding=ROUND_DOWN) * step_size
        if chunk_limit <= 0:
            chunk_limit = max_qty

    chunks: List[Decimal] = []
    remaining = total_qty
    while remaining > 0:
        part = min(remaining, chunk_limit)
        if step_size and step_size > 0 and remaining > chunk_limit:
            part = (part / step_size).to_integral_value(rounding=ROUND_DOWN) * step_size
        if part <= 0:
            break
        chunks.append(part)
        remaining -= part

    # Rebalance last two chunks if remainder falls below min_qty
    if min_qty and min_qty > 0 and len(chunks) >= 2 and chunks[-1] < min_qty:
        pair_total = chunks[-2] + chunks[-1]
        half = pair_total / Decimal("2")
        if step_size and step_size > 0:
            first = (half / step_size).to_integral_value(rounding=ROUND_DOWN) * step_size
        else:
            first = half
        second = pair_total - first
        if first >= min_qty and second >= min_qty and first <= chunk_limit and second <= chunk_limit:
            chunks[-2] = first
            chunks[-1] = second

    return [format_decimal_plain(c) for c in chunks]


def _extract_market_lot_limits(
    exchange_info: dict, symbol: str
) -> Tuple[Optional[Decimal], Optional[Decimal], Optional[Decimal]]:
    """Extract (maxQty, stepSize, minQty) from MARKET_LOT_SIZE (fallback LOT_SIZE)."""
    sym_upper = symbol.upper()
    for sym_info in exchange_info.get("symbols", []):
        if sym_info.get("symbol") != sym_upper:
            continue
        lot_fallback = (None, None, None)
        for flt in sym_info.get("filters", []):
            ftype = flt.get("filterType")
            if ftype == "MARKET_LOT_SIZE":
                return (
                    Decimal(str(flt["maxQty"])),
                    Decimal(str(flt["stepSize"])),
                    Decimal(str(flt.get("minQty", "0"))),
                )
            if ftype == "LOT_SIZE":
                lot_fallback = (
                    Decimal(str(flt["maxQty"])),
                    Decimal(str(flt["stepSize"])),
                    Decimal(str(flt.get("minQty", "0"))),
                )
        return lot_fallback
    return None, None, None


async def _place_order_with_unknown_recovery(
    client: BinanceRESTClient, symbol: str, params: dict
) -> dict:
    """
    Submit POST /fapi/v1/order. If Binance returns an unknown-outcome error
    (503 Unknown error / -1006 / -1007) OR local httpx.TimeoutException occurs,
    probe GET /fapi/v1/order by origClientOrderId (Weight 1) to verify real status
    instead of falsely treating it as rejected.
    """
    client_oid = params.get("newClientOrderId")
    try:
        return await client.place_order(params)
    except (BinanceAPIError, httpx.TimeoutException) as err:
        if isinstance(err, BinanceAPIError) and not err.is_unknown_outcome:
            raise
        if client_oid:
            try:
                verified = await client.get_order(symbol, orig_client_order_id=client_oid)
                if isinstance(verified, dict) and verified.get("orderId") is not None:
                    logger.info(
                        f"Recovered order status via origClientOrderId={client_oid}: "
                        f"orderId={verified.get('orderId')} status={verified.get('status')}"
                    )
                    return verified
            except Exception as verify_err:
                logger.warning(
                    f"Order verification after unknown outcome failed "
                    f"(origClientOrderId={client_oid}): {verify_err}"
                )
        raise UnknownExecutionError(
            f"平仓请求超时或执行结果未知（{err}），订单可能已成交或已挂出，请立即刷新页面或到币安 App 确认"
        ) from err


async def _cancel_symbol_orders_detailed(
    client: BinanceRESTClient, account_label: str, symbol: str
) -> Tuple[bool, bool, Optional[str]]:
    """
    Cancel both standard open orders (/fapi/v1/allOpenOrders) and conditional/algo open orders
    (/fapi/v1/algoOpenOrders). Never raises so cancelling failure never blocks closing a position.
    Verifies remaining algo orders on error instead of blindly treating -2011/404 as success.
    Returns (all_ok, any_cancelled, warning_message).
    """
    warnings: List[str] = []
    std_ok = False
    algo_ok = False

    try:
        await client.cancel_all_open_orders(symbol)
        std_ok = True
    except Exception as e:
        warnings.append(f"普通挂单撤销失败({e})")
        logger.warning(f"cancel_all_open_orders failed: account={account_label} symbol={symbol} err={e}")

    try:
        await client.cancel_all_algo_open_orders(symbol)
        algo_ok = True
    except Exception as e:
        # Do NOT blindly treat -2011/404 as success; re-query openAlgoOrders(symbol) (Weight 1)
        verified_empty = False
        try:
            rem = await client.get_open_algo_orders(symbol=symbol)
            rem_list = rem if isinstance(rem, list) else (rem.get("orders", []) if isinstance(rem, dict) else [])
            if len(rem_list) == 0:
                verified_empty = True
        except Exception:
            verified_empty = False

        if verified_empty:
            algo_ok = True
        else:
            warnings.append(f"条件单撤销未确认({e})，请核实止盈/止损单")
            logger.warning(f"cancel_all_algo_open_orders unconfirmed: account={account_label} symbol={symbol} err={e}")

    warn_msg = "；".join(warnings) if warnings else None
    return (std_ok and algo_ok), (std_ok or algo_ok), warn_msg


async def _cancel_symbol_orders_best_effort(
    client: BinanceRESTClient, account_label: str, symbol: str
) -> Tuple[bool, Optional[str]]:
    """Backward-compatible wrapper returning (all_ok, warning_message)."""
    all_ok, _any_cancelled, warn_msg = await _cancel_symbol_orders_detailed(client, account_label, symbol)
    return all_ok, warn_msg


async def _refresh_account_after_close(client: BinanceRESTClient, account: dict, symbol: str) -> None:
    """Best-effort immediate DB + WS refresh so the closed position disappears from UI in <1s."""
    account_id = account["id"]
    try:
        position_data = await client.get_position_risk()
        account_data = await client.get_account()
        positions = parse_position_risk(position_data)
        balance = parse_account(account_data)

        now = int(time.time() * 1000)
        await execute_write(PositionsRepository.upsert_positions, account_id, positions)
        await execute_write(AccountBalanceRepository.upsert_balance, account_id, balance)
        await execute_write(AccountsRepository.update_sync_status, account_id, now, None)

        # Pull recent trades for closed symbol so "账户近期操作" updates immediately too
        try:
            start_time = now - (7 * 86400 * 1000)
            trades_raw = await client.get_user_trades(symbol, start_time=start_time, limit=20)
            trades = parse_user_trades(trades_raw)
            if trades:
                await execute_write(TradesRepository.bulk_upsert_trades, account_id, trades)
        except Exception as te:
            logger.warning(f"Post-close trade sync failed for {symbol}: {te}")

        # Broadcast refreshed positions snapshot to connected browsers
        with get_read_conn(config.DB_PATH) as conn:
            enabled_accounts = AccountsRepository.get_enabled(conn)
            all_positions = PositionsRepository.get_all_positions(conn)
            all_balances = AccountBalanceRepository.get_all_balances(conn)

        pos_by_acc: Dict[str, List[dict]] = {}
        for p in all_positions:
            pos_by_acc.setdefault(p["account_id"], []).append(p)

        accounts_payload = []
        for acc in enabled_accounts:
            aid = acc["id"]
            bal = next((b for b in all_balances if b["account_id"] == aid), {})
            accounts_payload.append({
                "id": aid,
                "label": acc["label"],
                "last_sync_at": acc.get("last_sync_at"),
                "last_error": acc.get("last_error"),
                "can_trade": account_can_trade(acc.get("permissions")),
                "total_margin_balance": bal.get("total_margin_balance", 0),
                "available_balance": bal.get("available_balance", 0),
                "total_unrealized_profit": bal.get("total_unrealized_profit", 0),
                "positions": pos_by_acc.get(aid, []),
            })

        await broadcaster.broadcast("positions", {
            "updated_at": now,
            "accounts": accounts_payload,
        })
    except Exception as e:
        logger.warning(f"Post-close account refresh skipped for {account['label']}: {e}")


async def close_position_market(
    account: dict,
    symbol: str,
    position_side: str = "BOTH",
    cancel_open_orders: bool = True,
    operator: str = "admin",
    expected_direction: Optional[str] = None,
) -> Dict[str, object]:
    """
    Close a single futures position at MARKET price:
    1. Re-queries live position from Binance (detects One-Way vs Hedge mismatch accurately).
    2. If cancel_open_orders=True, cancels standard + conditional/algo open orders BEFORE closing.
    3. Places MARKET close order (auto-splits on -4005 maxQty, reports partial fills accurately).
    4. Refreshes DB & broadcasts updated positions to UI.
    """
    sym = symbol.strip().upper()
    req_side = (position_side or "BOTH").strip().upper()
    lock = _get_close_lock(account["id"], sym, req_side)

    if lock.locked():
        raise ValueError("该仓位正在平仓处理中，请勿重复点击")

    async with lock:
        cipher = AESCipher(config.MASTER_KEY_PATH)
        api_key = cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
        api_secret = cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])

        client = BinanceRESTClient(api_key, api_secret)
        try:
            await client.align_clock()

            # 1. Fetch live position from Binance (do not trust stale frontend quantity)
            live_rows = await client.get_position_risk(symbol=sym)
            target = None
            other_sides: List[str] = []
            for row in live_rows:
                row_sym = str(row.get("symbol", "")).upper()
                row_pside = str(row.get("positionSide", "BOTH")).upper()
                row_amt = Decimal(str(row.get("positionAmt", "0")))
                if row_sym == sym and row_amt != 0:
                    if row_pside == req_side:
                        target = row
                        break
                    other_sides.append(row_pside)

            if target is None:
                if other_sides:
                    raise LookupError(
                        f"{sym} 持仓方向不匹配（请求 {req_side}，实际为 {'/'.join(other_sides)}），请刷新页面后重试"
                    )
                raise LookupError(f"{sym} 当前无持仓（可能已在其他端平仓）")

            live_pside = str(target.get("positionSide", "BOTH")).upper()
            raw_amt_str = str(target.get("positionAmt", "0"))
            raw_amt_dec = Decimal(raw_amt_str)
            live_dir = "LONG" if raw_amt_dec > 0 else "SHORT"
            if expected_direction and expected_direction.upper() != live_dir:
                raise ValueError(
                    f"{sym} 持仓方向已反转（原 {expected_direction.upper()}，当前为 {live_dir}），请刷新页面重新确认"
                )
            total_qty = abs(raw_amt_dec)

            # 2. Cancel open orders BEFORE closing (eliminates window where resting orders flip position)
            cancelled_orders = False
            any_cancelled_orders = False
            cancel_warning: Optional[str] = None
            if cancel_open_orders:
                cancelled_orders, any_cancelled_orders, cancel_warning = await _cancel_symbol_orders_detailed(
                    client, account["label"], sym
                )

            # 3. Place MARKET close order (auto-split if Binance rejects with -4005 maxQty)
            order_results: List[dict] = []
            partial_error: Optional[str] = None
            params = build_market_close_order_params(sym, live_pside, raw_amt_str)
            try:
                try:
                    res = await _place_order_with_unknown_recovery(client, sym, params)
                    order_results.append(res)
                except BinanceAPIError as api_err:
                    if api_err.code == -4005:
                        ex_info = await client.get_exchange_info()
                        max_qty, step_size, min_qty = _extract_market_lot_limits(ex_info, sym)
                        if not max_qty:
                            raise
                        chunks = split_quantity_by_max_qty(total_qty, max_qty, step_size, min_qty)
                        for idx, chunk_qty in enumerate(chunks):
                            chunk_params = build_market_close_order_params(
                                sym, live_pside, raw_amt_str, quantity_override=chunk_qty
                            )
                            try:
                                order_results.append(
                                    await _place_order_with_unknown_recovery(client, sym, chunk_params)
                                )
                            except Exception as chunk_err:
                                if order_results:
                                    partial_error = (
                                        f"拆单第 {idx + 1}/{len(chunks)} 笔失败（{chunk_err}），"
                                        f"前 {len(order_results)} 笔已提交，后续 {len(chunks) - idx - 1} 笔未提交，请检查剩余持仓"
                                    )
                                    logger.warning(
                                        f"Partial market close: account={account['label']} symbol={sym} "
                                        f"filled_chunks={len(order_results)}/{len(chunks)} err={chunk_err}"
                                    )
                                    break
                                raise
                    else:
                        raise
            except UnknownExecutionError as uerr:
                if any_cancelled_orders:
                    raise UnknownExecutionError(
                        f"{uerr}；⚠️ 注意：该交易对原有挂单（含止盈/止损）可能已被撤销，请立即核实并补挂保护单"
                    ) from uerr
                raise
            except BinanceAPIError as berr:
                if any_cancelled_orders:
                    raise BinanceAPIError(
                        berr.status_code,
                        berr.code,
                        f"{berr.msg}（⚠️ 注意：该交易对原有挂单含止盈/止损可能已被撤销，请立即核实并补挂保护单）",
                        url=berr.url,
                    ) from berr
                raise

            # Aggregate executed quantity, weighted avg price, and verify actual order statuses
            exec_qty_total = Decimal("0")
            quote_total = Decimal("0")
            order_ids: List[int] = []
            statuses: List[str] = []
            for r in order_results:
                if r.get("orderId") is not None:
                    order_ids.append(int(r["orderId"]))
                st = str(r.get("status") or "").upper()
                if st:
                    statuses.append(st)
                eq = Decimal(str(r.get("executedQty") or "0"))
                ap = Decimal(str(r.get("avgPrice") or "0"))
                exec_qty_total += eq
                quote_total += eq * ap

            # Never fabricate executed_qty from total_qty: check real status & executedQty
            cancel_note = (
                "；⚠️ 注意：该交易对原有挂单（含止盈/止损）可能已被撤销，请立即核实并补挂保护单"
                if any_cancelled_orders
                else ""
            )
            if any(st in ("NEW", "PENDING_NEW") for st in statuses) and exec_qty_total < total_qty:
                raise UnknownExecutionError(
                    f"{sym} 平仓订单已提交但尚未确认成交（状态 {'/'.join(statuses)}，已成交 {format_decimal_plain(exec_qty_total)}/{format_decimal_plain(total_qty)}），请立即刷新或到币安 App 核实{cancel_note}"
                )

            if exec_qty_total <= 0:
                status_label = "/".join(statuses) or "UNKNOWN"
                raise LookupError(f"{sym} 平仓单未成交（币安状态：{status_label}），请检查持仓后重试{cancel_note}")

            if exec_qty_total < total_qty and not partial_error:
                status_label = "/".join(statuses) or "PARTIAL"
                partial_error = (
                    f"仅部分成交 {format_decimal_plain(exec_qty_total)}/{format_decimal_plain(total_qty)}"
                    f"（状态 {status_label}），请检查剩余持仓"
                )

            avg_price = float(quote_total / exec_qty_total) if exec_qty_total > 0 else 0.0
            executed_qty = float(exec_qty_total)

            audit_logger.info(
                f"CLOSE_POSITION status={'PARTIAL' if partial_error else 'FILLED'} "
                f"operator={operator} account={account['label']} account_id={account['id']} "
                f"symbol={sym} positionSide={live_pside} side={params['side']} "
                f"qty={executed_qty:g} avgPrice={avg_price:g} "
                f"cancelOpenOrders={cancelled_orders} orderIds={order_ids}"
                + (f" partialError={partial_error}" if partial_error else "")
            )

            # 4. Immediately refresh DB & broadcast to UI
            await _refresh_account_after_close(client, account, sym)

            return {
                "success": True,
                "partial": bool(partial_error),
                "partial_error": partial_error,
                "account_id": account["id"],
                "account_label": account["label"],
                "symbol": sym,
                "position_side": live_pside,
                "side": params["side"],
                "order_type": "MARKET",
                "executed_qty": executed_qty,
                "avg_price": avg_price,
                "order_ids": order_ids,
                "cancelled_open_orders": cancelled_orders,
                "cancel_warning": cancel_warning,
            }
        finally:
            await client.close()


async def close_position_limit(
    account: dict,
    symbol: str,
    price: str,
    position_side: str = "BOTH",
    operator: str = "admin",
    expected_direction: Optional[str] = None,
) -> Dict[str, object]:
    """
    Place a LIMIT GTC close order for the live position size:
    - Verifies live position & positionSide match.
    - Checks existing openOrders(symbol) (Weight 1) to block duplicate close orders (409).
    - Aligns price to cached PRICE_FILTER.tickSize.
    - Does NOT cancel existing SL/TP orders so protection stays intact if rejected.
    - Audits to logs/trading.log via audit_logger.
    """
    sym = symbol.strip().upper()
    req_side = (position_side or "BOTH").strip().upper()

    try:
        raw_price = Decimal(str(price).strip())
    except (InvalidOperation, AttributeError):
        raise ValueError("请输入有效的限价平仓价格")
    if raw_price <= 0:
        raise ValueError("限价平仓价格必须大于 0")

    lock = _get_close_lock(account["id"], sym, req_side)
    if lock.locked():
        raise ValueError("该仓位正在处理中，请勿重复点击")

    async with lock:
        cipher = AESCipher(config.MASTER_KEY_PATH)
        api_key = cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
        api_secret = cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])

        client = BinanceRESTClient(api_key, api_secret)
        try:
            await client.align_clock()

            # 1. Fetch live position from Binance
            live_rows = await client.get_position_risk(symbol=sym)
            target = None
            other_sides: List[str] = []
            for row in live_rows:
                row_sym = str(row.get("symbol", "")).upper()
                row_pside = str(row.get("positionSide", "BOTH")).upper()
                row_amt = Decimal(str(row.get("positionAmt", "0")))
                if row_sym == sym and row_amt != 0:
                    if row_pside == req_side:
                        target = row
                        break
                    other_sides.append(row_pside)

            if target is None:
                if other_sides:
                    raise LookupError(
                        f"{sym} 持仓方向不匹配（请求 {req_side}，实际为 {'/'.join(other_sides)}），请刷新页面后重试"
                    )
                raise LookupError(f"{sym} 当前无持仓（可能已在其他端平仓）")

            live_pside = str(target.get("positionSide", "BOTH")).upper()
            raw_amt_str = str(target.get("positionAmt", "0"))
            raw_amt_dec = Decimal(raw_amt_str)
            live_dir = "LONG" if raw_amt_dec > 0 else "SHORT"
            if expected_direction and expected_direction.upper() != live_dir:
                raise ValueError(
                    f"{sym} 持仓方向已反转（原 {expected_direction.upper()}，当前为 {live_dir}），请刷新页面重新确认"
                )
            entry_price = float(target.get("entryPrice") or 0)
            close_side = "SELL" if raw_amt_dec > 0 else "BUY"

            # 2. Prevent duplicate close limit orders on same symbol/direction (Weight 1)
            existing_orders = await client.get_open_orders(symbol=sym)
            conflict = find_conflicting_close_order(existing_orders, close_side, live_pside)
            if conflict is not None:
                cid = conflict.get("orderId", "")
                cprice = conflict.get("price", "")
                raise ValueError(
                    f"{sym} 已有平仓挂单 #{cid}（委托价 {cprice}），请先在下方「当前挂单」撤销后再重新挂单"
                )

            # 3. Align price to PRICE_FILTER.tickSize (cached 1h)
            filters = await _get_symbol_filters(client, sym)
            aligned_price = align_price_to_tick_size(raw_price, filters.get("tickSize"))

            # 4. Place LIMIT GTC close order (with origClientOrderId unknown-outcome recovery)
            params = build_limit_close_order_params(sym, live_pside, raw_amt_str, aligned_price)
            res = await _place_order_with_unknown_recovery(client, sym, params)

            order_id = int(res["orderId"]) if res.get("orderId") is not None else 0
            status = str(res.get("status") or "NEW").upper()
            executed_qty = float(Decimal(str(res.get("executedQty") or "0")))
            orig_qty = float(Decimal(str(res.get("origQty") or abs(Decimal(raw_amt_str)))))
            avg_price = float(Decimal(str(res.get("avgPrice") or "0")))
            order_price = float(Decimal(aligned_price))

            # Handle terminal non-active statuses returned directly or via unknown-outcome recovery
            if status in ("CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"):
                audit_logger.warning(
                    f"LIMIT_CLOSE_ORDER status={status} operator={operator} "
                    f"account={account['label']} account_id={account['id']} "
                    f"symbol={sym} positionSide={live_pside} side={close_side} "
                    f"price={aligned_price} origQty={orig_qty:g} executedQty={executed_qty:g} "
                    f"avgPrice={avg_price:g} orderId={order_id}"
                )
                if executed_qty <= 0:
                    raise LookupError(f"{sym} 限价平仓单未挂出（币安状态：{status}），请重试")
                await _refresh_account_after_close(client, account, sym)
                return {
                    "success": True,
                    "partial": True,
                    "partial_error": f"限价平仓单仅部分成交 {executed_qty:g}/{orig_qty:g} 后状态变为 {status}，请检查剩余持仓",
                    "order_type": "LIMIT",
                    "status": status,
                    "account_id": account["id"],
                    "account_label": account["label"],
                    "symbol": sym,
                    "position_side": live_pside,
                    "side": close_side,
                    "price": order_price,
                    "orig_qty": orig_qty,
                    "executed_qty": executed_qty,
                    "avg_price": avg_price,
                    "order_ids": [order_id] if order_id else [],
                    "cancelled_open_orders": False,
                    "cancel_warning": None,
                }

            audit_logger.info(
                f"LIMIT_CLOSE_ORDER status={status} operator={operator} "
                f"account={account['label']} account_id={account['id']} "
                f"symbol={sym} positionSide={live_pside} side={close_side} "
                f"price={aligned_price} origQty={orig_qty:g} executedQty={executed_qty:g} "
                f"avgPrice={avg_price:g} orderId={order_id}"
            )

            # If limit order crossed the book and filled immediately, send TG & refresh right away;
            # otherwise register in background tracker so TG fires when filled later.
            if status == "FILLED":
                await send_limit_fill_telegram(
                    account_label=account["label"],
                    symbol=sym,
                    side=close_side,
                    executed_qty=executed_qty or orig_qty,
                    avg_price=avg_price or order_price,
                    order_id=order_id,
                    entry_price=entry_price,
                )
                await _refresh_account_after_close(client, account, sym)
            else:
                if order_id:
                    limit_order_tracker.track(
                        account_id=account["id"],
                        account_label=account["label"],
                        symbol=sym,
                        order_id=order_id,
                        side=close_side,
                        position_side=live_pside,
                        orig_qty=orig_qty,
                        limit_price=order_price,
                        entry_price=entry_price,
                    )
                if executed_qty > 0:
                    await _refresh_account_after_close(client, account, sym)

            return {
                "success": True,
                "order_type": "LIMIT",
                "status": status,
                "account_id": account["id"],
                "account_label": account["label"],
                "symbol": sym,
                "position_side": live_pside,
                "side": close_side,
                "price": order_price,
                "orig_qty": orig_qty,
                "executed_qty": executed_qty,
                "avg_price": avg_price,
                "order_ids": [order_id] if order_id else [],
                "cancelled_open_orders": False,
                "cancel_warning": None,
            }
        finally:
            await client.close()


def _normalize_standard_order(account: dict, raw: dict) -> dict:
    return {
        "source": "standard",
        "order_id": str(raw.get("orderId", "")),
        "account_id": account["id"],
        "account_label": account["label"],
        "can_trade": account_can_trade(account.get("permissions")),
        "symbol": str(raw.get("symbol", "")).upper(),
        "side": str(raw.get("side", "")).upper(),
        "position_side": str(raw.get("positionSide", "BOTH")).upper(),
        "order_type": str(raw.get("type", "LIMIT")).upper(),
        "price": float(raw.get("price") or 0),
        "trigger_price": float(raw.get("stopPrice") or 0),
        "orig_qty": float(raw.get("origQty") or 0),
        "executed_qty": float(raw.get("executedQty") or 0),
        "reduce_only": bool(raw.get("reduceOnly", False)),
        "time": int(raw.get("updateTime") or raw.get("time") or 0),
    }


def _normalize_algo_order(account: dict, raw: dict) -> dict:
    return {
        "source": "algo",
        "order_id": str(raw.get("algoId", "")),
        "account_id": account["id"],
        "account_label": account["label"],
        "can_trade": account_can_trade(account.get("permissions")),
        "symbol": str(raw.get("symbol", "")).upper(),
        "side": str(raw.get("side", "")).upper(),
        "position_side": str(raw.get("positionSide", "BOTH")).upper(),
        "order_type": str(raw.get("orderType") or raw.get("type") or "ALGO").upper(),
        "price": float(raw.get("price") or 0),
        "trigger_price": float(raw.get("triggerPrice") or 0),
        "orig_qty": float(raw.get("quantity") or raw.get("origQty") or 0),
        "executed_qty": float(raw.get("executedQty") or 0),
        "reduce_only": bool(raw.get("reduceOnly", False) or raw.get("closePosition", False)),
        "time": int(raw.get("updateTime") or raw.get("createTime") or 0),
    }


async def _fetch_account_open_orders(account: dict) -> Tuple[List[dict], List[dict]]:
    cipher = AESCipher(config.MASTER_KEY_PATH)
    api_key = cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
    api_secret = cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])
    client = BinanceRESTClient(api_key, api_secret)
    items: List[dict] = []
    errors: List[dict] = []
    try:
        await client.align_clock()
        try:
            std_orders = await client.get_open_orders()
            if isinstance(std_orders, list):
                for o in std_orders:
                    items.append(_normalize_standard_order(account, o))
        except Exception as e:
            logger.warning(f"Fetch openOrders failed for {account['label']}: {e}")
            errors.append({
                "account_id": account["id"],
                "account_label": account["label"],
                "source": "standard",
                "message": f"{account['label']} 普通挂单查询失败：{e}",
            })

        try:
            algo_orders = await client.get_open_algo_orders()
            if isinstance(algo_orders, list):
                for o in algo_orders:
                    items.append(_normalize_algo_order(account, o))
            elif isinstance(algo_orders, dict) and isinstance(algo_orders.get("orders"), list):
                for o in algo_orders["orders"]:
                    items.append(_normalize_algo_order(account, o))
        except BinanceAPIError as e:
            if e.code not in (-2011,) and e.status_code != 404:
                logger.warning(f"Fetch openAlgoOrders failed for {account['label']}: {e}")
                errors.append({
                    "account_id": account["id"],
                    "account_label": account["label"],
                    "source": "algo",
                    "message": f"{account['label']} 条件挂单查询失败：{e}",
                })
        except Exception as e:
            logger.warning(f"Fetch openAlgoOrders failed for {account['label']}: {e}")
            errors.append({
                "account_id": account["id"],
                "account_label": account["label"],
                "source": "algo",
                "message": f"{account['label']} 条件挂单查询失败：{e}",
            })
        return items, errors
    finally:
        await client.close()


async def list_open_orders_for_accounts(accounts: List[dict]) -> Tuple[List[dict], List[dict]]:
    """Fetch open standard + conditional/algo orders across enabled accounts concurrently."""
    if not accounts:
        return [], []
    results = await asyncio.gather(
        *[_fetch_account_open_orders(acc) for acc in accounts],
        return_exceptions=True,
    )
    merged: List[dict] = []
    errors: List[dict] = []
    for acc, r in zip(accounts, results):
        if isinstance(r, tuple):
            acc_items, acc_errs = r
            merged.extend(acc_items)
            errors.extend(acc_errs)
        elif isinstance(r, Exception):
            errors.append({
                "account_id": acc["id"],
                "account_label": acc["label"],
                "source": "all",
                "message": f"{acc['label']} 挂单查询异常：{r}",
            })
    merged.sort(key=lambda x: x.get("time", 0), reverse=True)
    return merged, errors


async def cancel_single_open_order(
    account: dict,
    symbol: str,
    order_id: str,
    source: str = "standard",
    operator: str = "admin",
) -> Dict[str, object]:
    """Cancel a single standard or conditional/algo open order and write to trading audit log."""
    sym = symbol.strip().upper()
    src = (source or "standard").strip().lower()
    try:
        oid_int = int(str(order_id).strip())
    except ValueError:
        raise ValueError("无效的订单号")

    cipher = AESCipher(config.MASTER_KEY_PATH)
    api_key = cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
    api_secret = cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])
    client = BinanceRESTClient(api_key, api_secret)
    try:
        await client.align_clock()
        if src == "algo":
            await client.cancel_algo_order(oid_int, symbol=sym)
        else:
            await client.cancel_order(sym, oid_int)
        # 手动撤单统一静默清理跟踪状态（覆盖普通单与条件单）
        limit_order_tracker.untrack(account["id"], sym, oid_int)

        audit_logger.info(
            f"CANCEL_ORDER status=CANCELLED source={src} operator={operator} "
            f"account={account['label']} account_id={account['id']} "
            f"symbol={sym} orderId={oid_int}"
        )
        return {
            "success": True,
            "account_id": account["id"],
            "symbol": sym,
            "order_id": str(oid_int),
            "source": src,
        }
    finally:
        await client.close()
