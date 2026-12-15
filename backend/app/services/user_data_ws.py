"""
Binance USD-M Futures User Data Stream service (event-driven real-time trigger).

Design:
- Maintains 1 lightweight WebSocket (`wss://fstream.binance.com/private/ws/<listenKey>`) per enabled account.
- Keepalives listenKey every 30 minutes (`PUT /fapi/v1/listenKey`, Weight 1).
- Reconciles enabled accounts every 30s (auto-starts newly enabled accounts, stops disabled/deleted
  accounts, restarts workers when API credentials change).
- Acts strictly as a real-time accelerator on top of existing REST sync:
  - `ORDER_TRADE_UPDATE` / `ALGO_UPDATE` -> debounced `orders_changed` WS event to frontend
    (refreshes「当前挂单」and「账户近期操作」in <0.5s), and triggers immediate position sync on fills.
  - `ACCOUNT_UPDATE` -> triggers immediate position & balance sync for that account.
  - `listenKeyExpired` -> reconnects immediately with a fresh listenKey.
- If a stream disconnects or fails, backs off exponentially (2s..60s) while existing REST polling
  continues uninterrupted as fallback.
"""

import asyncio
import json
import time
from typing import Awaitable, Callable, Dict, Optional, Tuple
import websockets
from loguru import logger

from app.config import load_settings
from app.db import get_read_conn
from app.repository.accounts_repo import AccountsRepository
from app.security import AESCipher
from app.services.binance.rest import BinanceRESTClient
from app.services.broadcaster import broadcaster

config = load_settings()

USER_STREAM_WS_BASE = "wss://fstream.binance.com/private/ws"
KEEPALIVE_INTERVAL_SEC = 1800  # 30 minutes (Binance expires listenKey after 60m)
RECONCILE_INTERVAL_SEC = 30
EVENT_DEBOUNCE_SEC = 0.25


class UserDataStreamService:
    """Manages per-account Binance Futures User Data Stream WebSockets."""

    def __init__(
        self,
        on_account_update: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> None:
        self.running = False
        self._on_account_update = on_account_update
        self._workers: Dict[str, asyncio.Task] = {}
        self._fingerprints: Dict[str, Tuple[str, str]] = {}
        self._last_order_broadcast: Dict[str, float] = {}
        self._last_account_trigger: Dict[str, float] = {}

    def set_account_update_callback(
        self, callback: Callable[[str], Awaitable[None]]
    ) -> None:
        self._on_account_update = callback

    async def _handle_stream_message(
        self, account_id: str, account_label: str, raw_msg: str
    ) -> bool:
        """
        Process a single User Data Stream JSON frame.
        Returns False if `listenKeyExpired` was received (caller should reconnect immediately),
        otherwise True.
        """
        try:
            msg = json.loads(raw_msg)
        except Exception:
            return True

        if not isinstance(msg, dict):
            return True

        event = str(msg.get("e") or "")
        if not event:
            return True

        if event == "listenKeyExpired":
            logger.warning(f"User Data Stream listenKeyExpired for {account_label}, reconnecting...")
            return False

        now = time.monotonic()

        if event in ("ORDER_TRADE_UPDATE", "ALGO_UPDATE"):
            order_obj = msg.get("o") if isinstance(msg.get("o"), dict) else {}
            symbol = str(order_obj.get("s") or order_obj.get("symbol") or "").upper()
            status = str(order_obj.get("X") or order_obj.get("status") or "").upper()

            # Coalesce rapid bursts within 250ms per account
            if now - self._last_order_broadcast.get(account_id, 0.0) >= EVENT_DEBOUNCE_SEC:
                self._last_order_broadcast[account_id] = now
                await broadcaster.broadcast(
                    "orders_changed",
                    {
                        "account_id": account_id,
                        "event": event,
                        "symbol": symbol,
                        "status": status,
                    },
                )

            # On fills or triggered algo orders, also refresh positions/balance immediately
            if status in ("FILLED", "PARTIALLY_FILLED", "TRIGGERED") or event == "ALGO_UPDATE":
                await self._trigger_account_refresh(account_id, now)

        elif event == "ACCOUNT_UPDATE":
            await self._trigger_account_refresh(account_id, now)

        return True

    async def _trigger_account_refresh(self, account_id: str, now_mono: float) -> None:
        if not self._on_account_update:
            return
        if now_mono - self._last_account_trigger.get(account_id, 0.0) < EVENT_DEBOUNCE_SEC:
            return
        self._last_account_trigger[account_id] = now_mono
        asyncio.create_task(self._safe_run_account_update(account_id))

    async def _safe_run_account_update(self, account_id: str) -> None:
        if not self._on_account_update:
            return
        try:
            await self._on_account_update(account_id)
        except Exception as e:
            logger.warning(f"User Data Stream account refresh callback error ({account_id}): {e}")

    async def _keepalive_loop(self, client: BinanceRESTClient, account_label: str) -> None:
        while self.running:
            await asyncio.sleep(KEEPALIVE_INTERVAL_SEC)
            try:
                await client.keepalive_listen_key()
                logger.debug(f"User Data Stream listenKey keepalive ok: {account_label}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"User Data Stream listenKey keepalive failed ({account_label}): {e}")

    async def _run_account_worker(self, account: dict) -> None:
        account_id = account["id"]
        account_label = account["label"]
        backoff = 2.0

        try:
            cipher = AESCipher(config.MASTER_KEY_PATH)
            api_key = cipher.decrypt(account["api_key_enc"], account["api_key_nonce"])
            api_secret = cipher.decrypt(account["api_secret_enc"], account["api_secret_nonce"])
        except Exception as e:
            logger.error(f"User Data Stream credential decrypt failed ({account_label}): {e}")
            return

        while self.running:
            client = BinanceRESTClient(api_key, api_secret)
            keepalive_task: Optional[asyncio.Task] = None
            listen_key: Optional[str] = None
            connected_at = 0.0
            try:
                res = await client.create_listen_key()
                listen_key = str(res.get("listenKey") or "").strip() if isinstance(res, dict) else ""
                if not listen_key:
                    raise RuntimeError(f"Empty listenKey response: {res}")

                ws_url = f"{USER_STREAM_WS_BASE}/{listen_key}"
                async with websockets.connect(ws_url, ping_interval=20, ping_timeout=10) as ws:
                    connected_at = time.monotonic()
                    logger.info(f"User Data Stream connected: {account_label}")
                    keepalive_task = asyncio.create_task(self._keepalive_loop(client, account_label))

                    async for raw in ws:
                        if not self.running:
                            break
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="ignore")
                        keep_open = await self._handle_stream_message(account_id, account_label, raw)
                        if not keep_open:
                            break

            except asyncio.CancelledError:
                if listen_key:
                    try:
                        await client.delete_listen_key()
                    except Exception:
                        pass
                raise
            except Exception as e:
                logger.warning(f"User Data Stream error ({account_label}): {e}")
            finally:
                if keepalive_task is not None:
                    keepalive_task.cancel()
                    await asyncio.gather(keepalive_task, return_exceptions=True)
                await client.close()

            if not self.running:
                break

            if connected_at > 0 and (time.monotonic() - connected_at) > 30:
                backoff = 2.0
            await asyncio.sleep(backoff)
            backoff = min(60.0, backoff * 2.0)

    async def reconcile_accounts(self) -> None:
        """Start workers for enabled accounts and stop workers for disabled/deleted/updated accounts."""
        with get_read_conn(config.DB_PATH) as conn:
            enabled_accounts = AccountsRepository.get_enabled(conn)

        enabled_by_id = {acc["id"]: acc for acc in enabled_accounts}

        # Stop removed, disabled, or credential-changed workers
        for acc_id in list(self._workers.keys()):
            acc = enabled_by_id.get(acc_id)
            new_fp = (acc["api_key_enc"], acc["api_key_nonce"]) if acc else None
            task = self._workers[acc_id]
            if acc is None or self._fingerprints.get(acc_id) != new_fp or task.done():
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                self._workers.pop(acc_id, None)
                self._fingerprints.pop(acc_id, None)

        # Start missing workers
        for acc_id, acc in enabled_by_id.items():
            if acc_id not in self._workers:
                fp = (acc["api_key_enc"], acc["api_key_nonce"])
                self._fingerprints[acc_id] = fp
                self._workers[acc_id] = asyncio.create_task(self._run_account_worker(acc))

    async def run(self) -> None:
        self.running = True
        logger.info("User Data Stream service started")
        while self.running:
            try:
                await self.reconcile_accounts()
            except Exception as e:
                logger.error(f"User Data Stream reconcile error: {e}")
            await asyncio.sleep(RECONCILE_INTERVAL_SEC)

    async def stop(self) -> None:
        self.running = False
        tasks = list(self._workers.values())
        self._workers.clear()
        self._fingerprints.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        logger.info("User Data Stream service stopped")


user_data_ws_service = UserDataStreamService()
