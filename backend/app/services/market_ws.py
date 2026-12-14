import asyncio
import html
import time
from typing import Dict, List, Optional
from loguru import logger

from app.config import load_settings
from app.db import execute_write, get_read_conn
from app.repository.funding_repo import FundingRepository
from app.repository.settings_repo import SettingsRepository
from app.security import AESCipher
from app.services.binance.ws import BinanceWebSocketClient
from app.services.binance.rest import BinanceRESTClient
from app.services.binance.parser import parse_mark_price_stream, parse_premium_index
from app.services.broadcaster import broadcaster
from app.services.notifier.telegram import TelegramNotifier
from app.services.price_window import price_window_store
from app.services.registry import registry

config = load_settings()

# Rate snapshot interval: 120 seconds (fixed, per lead directive)
SNAPSHOT_INTERVAL_SEC = 120
# Full exchangeInfo whitelist refresh every 1h; lightweight fundingInfo (Weight 1) every 5m
EXCHANGE_INFO_REFRESH_SEC = 3600
FUNDING_INFO_REFRESH_SEC = 300
INTERVAL_ANOMALY_DEBOUNCE_SEC = 60


def is_funding_time_mismatched(funding_time_ms: int, interval_hours: int) -> bool:
    """
    Detect when Binance changed a symbol's funding interval before our cached fundingInfo refreshed.
    Binance settles 8h contracts at UTC 00/08/16 and 4h contracts at UTC 00/04/08/12/16/20.
    If a cached 4h/8h symbol suddenly reports next funding at e.g. UTC 05:00 (Beijing 13:00),
    its hour is not divisible by interval_hours -> Binance switched it to a shorter cycle (e.g. 1h).
    """
    if not funding_time_ms or funding_time_ms <= 0 or interval_hours <= 1:
        return False
    # Add 60s tolerance before floor-dividing to avoid 1-second clock boundary skew
    utc_hour = ((int(funding_time_ms) // 1000 + 60) // 3600) % 24
    return (utc_hour % interval_hours) != 0


def format_interval_change_tg_html(changes: List[Dict[str, object]]) -> str:
    """Format one or more funding interval changes into a concise Telegram HTML message."""
    if len(changes) == 1:
        c = changes[0]
        sym_esc = html.escape(str(c["symbol"]))
        old_h = int(c["old_hours"])
        new_h = int(c["new_hours"])
        lines = [
            "⏱️ <b>资费周期变更提醒</b>\n",
            f"交易对: <code>{sym_esc}</code>",
            f"周期变更: <b>{old_h}小时 → {new_h}小时</b>",
        ]
        if isinstance(c.get("rate"), (int, float)):
            lines.append(f"当前费率: <b>{float(c['rate']):.4f}%</b>")
        if isinstance(c.get("mark"), (int, float)) and float(c["mark"]) > 0:
            lines.append(f"标记价格: <b>{float(c['mark']):g}</b> USDT")
        return "\n".join(lines)

    lines = [f"⏱️ <b>资费周期变更提醒（共 {len(changes)} 个交易对）</b>\n"]
    for c in changes:
        sym_esc = html.escape(str(c["symbol"]))
        old_h = int(c["old_hours"])
        new_h = int(c["new_hours"])
        extra = ""
        if isinstance(c.get("rate"), (int, float)):
            extra = f"（当前费率 {float(c['rate']):.4f}%）"
        lines.append(f"• <code>{sym_esc}</code>: <b>{old_h}h → {new_h}h</b>{extra}")
    return "\n".join(lines)


async def send_interval_change_telegram(changes: List[Dict[str, object]]) -> bool:
    """Send Telegram notification for funding interval changes (TG only, never FlashDuty)."""
    if not changes:
        return False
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

        text = format_interval_change_tg_html(changes)
        notifier = TelegramNotifier(token, chat_id)
        res = await notifier.send_html(text)
        if not res.success:
            logger.warning(f"Funding interval change TG send failed: {res.error}")
        return bool(res.success)
    except Exception as e:
        logger.warning(f"Funding interval change TG error: {e}")
        return False
    finally:
        if notifier is not None:
            await notifier.close()


class MarketWebSocketService:
    """
    Market WebSocket service:
    - Subscribe to !markPrice@arr@1s stream
    - Update registry with parsed rates
    - Trigger alert evaluation on each update
    - REST fallback every 30s if disconnected
    - Mark stale if >60s no data
    - funding_meta refresh every 1h
    - rate_snapshot every 120s
    """
    
    def __init__(self):
        self.ws_client = None
        self.rest_client = BinanceRESTClient()
        self.running = False
        self.last_data_time = 0
        self.interval_map: Dict[str, int] = {}  # symbol -> interval_hours from funding_meta
        self._meta_lock = asyncio.Lock()
        self._last_exchange_info_ts: float = 0.0
        self._last_anomaly_trigger_ts: float = 0.0
        self._anomaly_task: Optional[asyncio.Task] = None

    def _detect_and_notify_interval_changes(
        self, old_map: Dict[str, int], new_map: Dict[str, int]
    ) -> List[Dict[str, object]]:
        """Compare previous and updated interval maps; log & send TG only on runtime changes."""
        if not old_map:
            return []
        changes: List[Dict[str, object]] = []
        for sym, new_h in new_map.items():
            old_h = old_map.get(sym)
            if old_h is not None and old_h != new_h:
                current = registry.get(sym) or {}
                changes.append({
                    "symbol": sym,
                    "old_hours": old_h,
                    "new_hours": new_h,
                    "rate": current.get("rate"),
                    "mark": current.get("mark"),
                })
                logger.info(f"Funding interval changed: {sym} {old_h}h -> {new_h}h")
                # Immediately reflect new interval in live registry before next WS tick
                if current:
                    registry.update(
                        symbol=sym,
                        rate=current["rate"],
                        mark=current["mark"],
                        funding_time=current["funding_time"],
                        interval_hours=new_h,
                    )
        if changes:
            asyncio.create_task(send_interval_change_telegram(changes))
        return changes

    async def refresh_funding_info_only(self) -> bool:
        """
        Lightweight refresh of GET /fapi/v1/fundingInfo (Weight 1) against the loaded whitelist.
        Detects runtime funding interval changes (e.g. 4h -> 1h) and notifies Telegram.
        """
        if not self.interval_map:
            return await self.refresh_funding_meta_once()
        async with self._meta_lock:
            try:
                old_map = dict(self.interval_map)
                usdt_symbols = set(old_map.keys())
                funding_info = await self.rest_client.get_funding_info()

                new_interval_map: Dict[str, int] = {}
                adjusted_count = 0
                for info in funding_info:
                    symbol = info.get("symbol")
                    if symbol in usdt_symbols:
                        new_interval_map[symbol] = int(info.get("fundingIntervalHours", 8))
                        adjusted_count += 1
                for symbol in usdt_symbols:
                    if symbol not in new_interval_map:
                        new_interval_map[symbol] = 8

                self.interval_map = new_interval_map
                changes = self._detect_and_notify_interval_changes(old_map, new_interval_map)
                logger.debug(
                    f"Funding info refreshed: {adjusted_count} adjusted, "
                    f"{len(changes)} interval change(s)"
                )
                return True
            except Exception as e:
                logger.warning(f"Funding info refresh error: {e}")
                return False
    
    async def refresh_funding_meta_once(self) -> bool:
        """
        Fetch exchangeInfo + fundingInfo once to build exact USDT PERPETUAL TRADING whitelist.
        Returns True on success, False on error.
        """
        async with self._meta_lock:
            try:
                logger.info("Refreshing funding meta...")
                old_map = dict(self.interval_map)
                
                # Fetch exchange info
                exchange_info = await self.rest_client.get_exchange_info()
                
                # Filter USDT perpetual TRADING contracts (excludes TRADIFI_PERPETUAL, SETTLING, USDC, delivery)
                usdt_symbols = set()
                for symbol_info in exchange_info.get("symbols", []):
                    if (symbol_info.get("contractType") == "PERPETUAL" and
                        symbol_info.get("quoteAsset") == "USDT" and
                        symbol_info.get("status") == "TRADING"):
                        usdt_symbols.add(symbol_info["symbol"])
                
                logger.info(f"Found {len(usdt_symbols)} USDT perpetual contracts")
                
                # Fetch funding info (adjusted contracts only)
                funding_info = await self.rest_client.get_funding_info()
                
                # Build interval map (default 8h for unadjusted)
                new_interval_map = {}
                adjusted_count = 0
                
                for info in funding_info:
                    symbol = info.get("symbol")
                    if symbol in usdt_symbols:
                        interval_hours = int(info.get("fundingIntervalHours", 8))
                        new_interval_map[symbol] = interval_hours
                        adjusted_count += 1
                
                # Fill in defaults for unadjusted symbols
                for symbol in usdt_symbols:
                    if symbol not in new_interval_map:
                        new_interval_map[symbol] = 8  # Default 8h
                
                self.interval_map = new_interval_map
                self._last_exchange_info_ts = time.monotonic()
                self._detect_and_notify_interval_changes(old_map, new_interval_map)
                
                # Prune delisted / SETTLING / non-whitelist symbols from registry and price window
                removed = registry.prune_except(usdt_symbols)
                price_window_store.prune_except(usdt_symbols)
                if removed > 0:
                    logger.info(f"Pruned {removed} non-whitelist/delisted symbols from registry")
                
                logger.info(f"Funding meta refreshed: {adjusted_count} adjusted, {len(usdt_symbols) - adjusted_count} default 8h")
                return True
            
            except Exception as e:
                logger.error(f"Funding meta refresh error: {e}")
                return False

    async def funding_meta_refresh(self):
        """
        Periodic funding meta refresh loop:
        - If whitelist not loaded yet, retry every 10s
        - Once loaded: lightweight fundingInfo refresh every 5 minutes (Weight 1),
          and full exchangeInfo + fundingInfo whitelist refresh every 1 hour.
        """
        sleep_sec = FUNDING_INFO_REFRESH_SEC if self.interval_map else 10
        while self.running:
            await asyncio.sleep(sleep_sec)
            if not self.running:
                break
            need_full = (
                not self.interval_map
                or (time.monotonic() - self._last_exchange_info_ts) >= EXCHANGE_INFO_REFRESH_SEC
            )
            ok = (
                await self.refresh_funding_meta_once()
                if need_full
                else await self.refresh_funding_info_only()
            )
            if ok:
                sleep_sec = FUNDING_INFO_REFRESH_SEC
            else:
                sleep_sec = 60 if self.interval_map else 10

    def _is_allowed_symbol(self, symbol: str) -> bool:
        """Strict whitelist gate: only allow symbols in loaded USDT PERPETUAL TRADING map."""
        return bool(symbol) and symbol in self.interval_map
    
    async def rate_snapshot_loop(self):
        """
        Rate snapshot loop:
        - Every 120s: snapshot all current rates to funding_history
        - For ECharts 7-day trend chart
        """
        while self.running:
            try:
                await asyncio.sleep(SNAPSHOT_INTERVAL_SEC)
                
                # Get all current rates
                all_rates = registry.get_all()
                
                if not all_rates:
                    continue
                
                # Build snapshot batch
                now = int(time.time() * 1000)
                snapshots = []
                
                for symbol, rate_data in all_rates.items():
                    snapshots.append({
                        "symbol": symbol,
                        "rate": rate_data["rate"],
                        "mark": rate_data.get("mark"),
                        "interval_hours": rate_data.get("interval_hours", 8),
                        "ts": now
                    })
                
                # Bulk insert via serial write queue
                if snapshots:
                    await execute_write(FundingRepository.bulk_insert_snapshots, snapshots)
                    logger.debug(f"Rate snapshot saved: {len(snapshots)} symbols")
            
            except Exception as e:
                logger.error(f"Rate snapshot error: {e}")
    
    async def on_message(self, data):
        """Handle incoming WebSocket message"""
        try:
            # Parse mark price data
            parsed = parse_mark_price_stream(data)
            
            # Update registry & sliding price window (strict USDT PERPETUAL TRADING whitelist)
            now_ms = int(time.time() * 1000)
            updates = []
            mismatch_symbol: Optional[str] = None
            for item in parsed:
                symbol = item["symbol"]
                if not self._is_allowed_symbol(symbol):
                    continue
                interval_hours = self.interval_map[symbol]
                if mismatch_symbol is None and is_funding_time_mismatched(
                    item["funding_time"], interval_hours
                ):
                    mismatch_symbol = symbol
                
                registry.update(
                    symbol=symbol,
                    rate=item["rate"],
                    mark=item["mark"],
                    funding_time=item["funding_time"],
                    interval_hours=interval_hours
                )
                price_window_store.record(symbol, item["mark"], now_ms)
                
                updates.append({
                    "symbol": symbol,
                    "rate": item["rate"],
                    "mark": item["mark"],
                    "next_funding_time": item["funding_time"],
                    "interval_hours": interval_hours
                })

            if mismatch_symbol is not None:
                now_mono = time.monotonic()
                task_busy = self._anomaly_task is not None and not self._anomaly_task.done()
                if not task_busy and (now_mono - self._last_anomaly_trigger_ts) >= INTERVAL_ANOMALY_DEBOUNCE_SEC:
                    self._last_anomaly_trigger_ts = now_mono
                    logger.info(
                        f"Detected settlement hour mismatch on {mismatch_symbol} "
                        f"(cached={self.interval_map.get(mismatch_symbol)}h), refreshing fundingInfo immediately"
                    )
                    self._anomaly_task = asyncio.create_task(self.refresh_funding_info_only())
            
            # Only advance last_data_time and broadcast when whitelist updates exist
            if updates:
                self.last_data_time = int(time.time() * 1000)
                await broadcaster.broadcast("rates", updates, status={"funding_ws": "connected", "stale": False})
            
            logger.debug(f"Market data updated: {len(updates)}/{len(parsed)} symbols (whitelist)")
        
        except Exception as e:
            logger.error(f"Market message processing error: {e}")
    
    async def rest_fallback_loop(self):
        """REST fallback: fetch premium index every 30s when WS disconnected"""
        while self.running:
            await asyncio.sleep(30)
            
            # Check if data is stale
            now = int(time.time() * 1000)
            if now - self.last_data_time > 60000:
                registry.mark_stale()
                logger.warning("Market data stale, fetching REST fallback...")
                
                try:
                    data = await self.rest_client.get_premium_index()
                    parsed = parse_premium_index(data)
                    
                    updates = []
                    for item in parsed:
                        symbol = item["symbol"]
                        if not self._is_allowed_symbol(symbol):
                            continue
                        interval_hours = self.interval_map[symbol]
                        
                        registry.update(
                            symbol=symbol,
                            rate=item["rate"],
                            mark=item["mark"],
                            funding_time=item["funding_time"],
                            interval_hours=interval_hours
                        )
                        price_window_store.record(symbol, item["mark"], now)
                        
                        updates.append({
                            "symbol": symbol,
                            "rate": item["rate"],
                            "mark": item["mark"],
                            "next_funding_time": item["funding_time"],
                            "interval_hours": interval_hours
                        })
                    
                    if updates:
                        self.last_data_time = now
                        await broadcaster.broadcast("rates", updates, status={"funding_ws": "fallback", "stale": False})
                        logger.info(f"REST fallback updated {len(updates)}/{len(parsed)} symbols (whitelist)")
                
                except Exception as e:
                    logger.error(f"REST fallback error: {e}")
    
    async def run(self):
        """Main market WS service loop"""
        self.running = True
        self.last_data_time = int(time.time() * 1000)
        
        # Align clock on startup
        await self.rest_client.align_clock()
        
        # Load exact USDT PERPETUAL TRADING whitelist BEFORE starting WS stream
        await self.refresh_funding_meta_once()
        
        # Start periodic funding meta refresh loop
        meta_task = asyncio.create_task(self.funding_meta_refresh())
        
        # Start rate snapshot loop
        snapshot_task = asyncio.create_task(self.rate_snapshot_loop())
        
        # Start WebSocket client
        self.ws_client = BinanceWebSocketClient(self.on_message)
        
        # Start fallback loop
        fallback_task = asyncio.create_task(self.rest_fallback_loop())
        
        # Start WS client (this blocks until stopped)
        await self.ws_client.run()
        
        # Cleanup tasks
        meta_task.cancel()
        snapshot_task.cancel()
        fallback_task.cancel()
        
        await asyncio.gather(meta_task, snapshot_task, fallback_task, return_exceptions=True)
        await self.rest_client.close()
    
    async def stop(self):
        """Stop market WS service"""
        self.running = False
        if self.ws_client:
            await self.ws_client.stop()
        logger.info("Market WS service stopped")


# Global singleton
market_ws_service = MarketWebSocketService()

