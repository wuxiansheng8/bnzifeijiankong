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
from decimal import Decimal, ROUND_DOWN
import json
import secrets
import time
from typing import Dict, List, Optional, Tuple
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

config = load_settings()

# Per-(account_id, symbol, position_side) lock to prevent duplicate submits from rapid clicks
# (ADR-001: app runs as single-worker FastAPI process)
_close_locks: Dict[Tuple[str, str, str], asyncio.Lock] = {}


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


async def _cancel_symbol_orders_best_effort(
    client: BinanceRESTClient, account_label: str, symbol: str
) -> Tuple[bool, Optional[str]]:
    """
    Cancel both standard open orders (/fapi/v1/allOpenOrders) and conditional/algo open orders
    (/fapi/v1/algoOpenOrders). Never raises so cancelling failure never blocks closing a position.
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
    except BinanceAPIError as e:
        # Some accounts/symbols with no algo orders may return -2011 / 404; only warn on real errors
        if e.code in (-2011,) or e.status_code == 404:
            algo_ok = True
        else:
            warnings.append(f"条件单撤销失败({e.code}: {e.msg})")
            logger.warning(f"cancel_all_algo_open_orders failed: account={account_label} symbol={symbol} err={e}")
    except Exception as e:
        warnings.append(f"条件单撤销失败({e})")
        logger.warning(f"cancel_all_algo_open_orders failed: account={account_label} symbol={symbol} err={e}")

    warn_msg = "；".join(warnings) if warnings else None
    return (std_ok or algo_ok), warn_msg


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
            total_qty = abs(Decimal(raw_amt_str))

            # 2. Cancel open orders BEFORE closing (eliminates window where resting orders flip position)
            cancelled_orders = False
            cancel_warning: Optional[str] = None
            if cancel_open_orders:
                cancelled_orders, cancel_warning = await _cancel_symbol_orders_best_effort(
                    client, account["label"], sym
                )

            # 3. Place MARKET close order (auto-split if Binance rejects with -4005 maxQty)
            order_results: List[dict] = []
            partial_error: Optional[str] = None
            params = build_market_close_order_params(sym, live_pside, raw_amt_str)
            try:
                res = await client.place_order(params)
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
                            order_results.append(await client.place_order(chunk_params))
                        except Exception as chunk_err:
                            if order_results:
                                partial_error = f"拆单第 {idx + 1}/{len(chunks)} 笔失败（{chunk_err}），其余已成交，请检查剩余持仓"
                                logger.warning(
                                    f"Partial market close: account={account['label']} symbol={sym} "
                                    f"filled_chunks={len(order_results)}/{len(chunks)} err={chunk_err}"
                                )
                                break
                            raise
                else:
                    raise

            # Aggregate executed quantity & weighted avg price
            exec_qty_total = Decimal("0")
            quote_total = Decimal("0")
            order_ids: List[int] = []
            for r in order_results:
                if r.get("orderId") is not None:
                    order_ids.append(int(r["orderId"]))
                eq = Decimal(str(r.get("executedQty") or "0"))
                ap = Decimal(str(r.get("avgPrice") or "0"))
                exec_qty_total += eq
                quote_total += eq * ap

            avg_price = float(quote_total / exec_qty_total) if exec_qty_total > 0 else 0.0
            executed_qty = float(exec_qty_total) if exec_qty_total > 0 else float(total_qty)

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
                "executed_qty": executed_qty,
                "avg_price": avg_price,
                "order_ids": order_ids,
                "cancelled_open_orders": cancelled_orders,
                "cancel_warning": cancel_warning,
            }
        finally:
            await client.close()
