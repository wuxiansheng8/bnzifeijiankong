"""
Lightweight background tracker for LIMIT close orders placed through the web UI.

- Keyed by `f"{account_id}|{symbol}|{order_id}"` so multiple concurrent orders never overwrite each other.
- Polls `GET /fapi/v1/order?symbol=...&orderId=...` (Weight: 1 per tracked order) every 5s only when
  tracked orders exist (zero API calls when idle).
- On FILLED: writes `LIMIT_CLOSE_FILLED` to `logs/trading.log` (`audit_logger`) and sends a Telegram
  notification if TG is enabled in settings.
- On CANCELED / EXPIRED / REJECTED: removes cleanly without sending a fill notification.
"""

import asyncio
import html
import time
from dataclasses import dataclass, field
from typing import Dict, Optional
from loguru import logger

from app.config import load_settings
from app.db import get_read_conn
from app.logging_setup import audit_logger
from app.repository.accounts_repo import AccountsRepository
from app.repository.settings_repo import SettingsRepository
from app.security import AESCipher
from app.services.binance.rest import BinanceRESTClient
from app.services.notifier.telegram import TelegramNotifier

config = load_settings()

POLL_INTERVAL_SEC = 5
MAX_TRACK_AGE_SEC = 7 * 86400  # auto-expire entries older than 7 days


@dataclass
class TrackedLimitOrder:
    account_id: str
    account_label: str
    symbol: str
    order_id: int
    side: str
    position_side: str
    orig_qty: float
    limit_price: float
    entry_price: float = 0.0
    created_at: float = field(default_factory=time.time)

    @property
    def key(self) -> str:
        return make_order_key(self.account_id, self.symbol, self.order_id)


def make_order_key(account_id: str, symbol: str, order_id: int | str) -> str:
    return f"{account_id}|{symbol.strip().upper()}|{str(order_id).strip()}"


def format_limit_fill_tg_html(
    account_label: str,
    symbol: str,
    side: str,
    executed_qty: float,
    avg_price: float,
    order_id: int,
    entry_price: float = 0.0,
) -> str:
    action_label = "平多" if side.upper() == "SELL" else "平空"
    acc_esc = html.escape(account_label)
    sym_esc = html.escape(symbol.upper())

    pnl_line = ""
    if entry_price > 0 and avg_price > 0 and executed_qty > 0:
        is_long_close = side.upper() == "SELL"
        est_pnl = (
            (avg_price - entry_price) * executed_qty
            if is_long_close
            else (entry_price - avg_price) * executed_qty
        )
        sign = "+" if est_pnl > 0 else ""
        pnl_line = f"\n预计盈亏: <b>{sign}{est_pnl:.2f} USDT</b>（不含手续费）"

    return (
        f"✅ <b>限价平仓已成交</b>\n\n"
        f"账户: {acc_esc}\n"
        f"交易对: <code>{sym_esc}</code>（{action_label}）\n"
        f"成交均价: <b>{avg_price:g}</b> USDT\n"
        f"成交数量: <b>{executed_qty:g}</b>"
        f"{pnl_line}\n"
        f"订单号: <code>#{order_id}</code>"
    )


async def send_limit_fill_telegram(
    account_label: str,
    symbol: str,
    side: str,
    executed_qty: float,
    avg_price: float,
    order_id: int,
    entry_price: float = 0.0,
) -> bool:
    """Send Telegram fill notification if TG is enabled and configured in settings."""
    notifier: Optional[TelegramNotifier] = None
    try:
        with get_read_conn(config.DB_PATH) as conn:
            settings = SettingsRepository.get(conn)
        if not settings or not settings.get("tg_enabled"):
            return False
        if not settings.get("tg_bot_token_enc") or not settings.get("tg_chat_id"):
            return False

        cipher = AESCipher(config.MASTER_KEY_PATH)
        token = cipher.decrypt(settings["tg_bot_token_enc"], settings["tg_bot_token_nonce"])
        chat_id = str(settings["tg_chat_id"])

        text = format_limit_fill_tg_html(
            account_label=account_label,
            symbol=symbol,
            side=side,
            executed_qty=executed_qty,
            avg_price=avg_price,
            order_id=order_id,
            entry_price=entry_price,
        )
        notifier = TelegramNotifier(token, chat_id)
        res = await notifier.send_html(text)
        if not res.success:
            logger.warning(f"Limit fill TG send failed for {symbol} #{order_id}: {res.error}")
        return bool(res.success)
    except Exception as e:
        logger.warning(f"Limit fill TG notification error for {symbol} #{order_id}: {e}")
        return False
    finally:
        if notifier is not None:
            await notifier.close()


class LimitOrderTracker:
    """In-memory tracker for pending limit close orders -> sends TG on FILLED."""

    def __init__(self) -> None:
        self._orders: Dict[str, TrackedLimitOrder] = {}
        self.running = False

    def track(
        self,
        account_id: str,
        account_label: str,
        symbol: str,
        order_id: int,
        side: str,
        position_side: str,
        orig_qty: float,
        limit_price: float,
        entry_price: float = 0.0,
    ) -> str:
        item = TrackedLimitOrder(
            account_id=account_id,
            account_label=account_label,
            symbol=symbol.strip().upper(),
            order_id=int(order_id),
            side=side.upper(),
            position_side=position_side.upper(),
            orig_qty=float(orig_qty),
            limit_price=float(limit_price),
            entry_price=float(entry_price or 0.0),
        )
        self._orders[item.key] = item
        return item.key

    def untrack(self, account_id: str, symbol: str, order_id: int | str) -> bool:
        key = make_order_key(account_id, symbol, order_id)
        return self._orders.pop(key, None) is not None

    def clear(self) -> None:
        self._orders.clear()

    async def poll_once(self) -> int:
        """Check status of all tracked orders once. Returns count of newly filled orders."""
        if not self._orders:
            return 0

        now = time.time()
        # Expire stale entries (> 7 days)
        stale_keys = [k for k, v in self._orders.items() if (now - v.created_at) > MAX_TRACK_AGE_SEC]
        for k in stale_keys:
            self._orders.pop(k, None)

        if not self._orders:
            return 0

        # Group by account_id to reuse one REST client per account per poll
        by_account: Dict[str, list[TrackedLimitOrder]] = {}
        for item in list(self._orders.values()):
            by_account.setdefault(item.account_id, []).append(item)

        filled_count = 0
        cipher = AESCipher(config.MASTER_KEY_PATH)

        for account_id, items in by_account.items():
            with get_read_conn(config.DB_PATH) as conn:
                account = AccountsRepository.get_by_id(conn, account_id)
            if not account:
                for it in items:
                    self._orders.pop(it.key, None)
                continue

            client: Optional[BinanceRESTClient] = None
            try:
                api_key = cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
                api_secret = cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])
                client = BinanceRESTClient(api_key, api_secret)
                await client.align_clock()

                for it in items:
                    if it.key not in self._orders:
                        continue
                    try:
                        order_data = await client.get_order(it.symbol, it.order_id)
                        status = str(order_data.get("status") or "").upper()
                        if status == "FILLED":
                            self._orders.pop(it.key, None)
                            exec_qty = float(order_data.get("executedQty") or it.orig_qty)
                            avg_price = float(order_data.get("avgPrice") or it.limit_price)
                            audit_logger.info(
                                f"LIMIT_CLOSE_FILLED account={it.account_label} account_id={it.account_id} "
                                f"symbol={it.symbol} positionSide={it.position_side} side={it.side} "
                                f"qty={exec_qty:g} avgPrice={avg_price:g} orderId={it.order_id}"
                            )
                            await send_limit_fill_telegram(
                                account_label=it.account_label,
                                symbol=it.symbol,
                                side=it.side,
                                executed_qty=exec_qty,
                                avg_price=avg_price,
                                order_id=it.order_id,
                                entry_price=it.entry_price,
                            )
                            filled_count += 1
                        elif status in ("CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"):
                            self._orders.pop(it.key, None)
                    except Exception as oe:
                        logger.debug(f"Limit order poll error {it.symbol} #{it.order_id}: {oe}")
            except Exception as ae:
                logger.warning(f"Limit order tracker account error ({account_id}): {ae}")
            finally:
                if client is not None:
                    await client.close()

        return filled_count

    async def run(self) -> None:
        self.running = True
        logger.info("Limit order fill tracker started")
        while self.running:
            try:
                await asyncio.sleep(POLL_INTERVAL_SEC)
                if self._orders:
                    await self.poll_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Limit order tracker loop error: {e}")

    async def stop(self) -> None:
        self.running = False
        logger.info("Limit order fill tracker stopped")


# Global singleton
limit_order_tracker = LimitOrderTracker()
