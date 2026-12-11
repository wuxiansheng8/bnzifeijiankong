import asyncio
import time
from typing import Dict
from loguru import logger

from app.services.binance.ws import BinanceWebSocketClient
from app.services.binance.rest import BinanceRESTClient
from app.services.binance.parser import parse_mark_price_stream, parse_premium_index
from app.services.registry import registry
from app.services.price_window import price_window_store
from app.services.broadcaster import broadcaster
from app.db import execute_write
from app.repository.funding_repo import FundingRepository

# Rate snapshot interval: 120 seconds (fixed, per lead directive)
SNAPSHOT_INTERVAL_SEC = 120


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
    
    async def refresh_funding_meta_once(self) -> bool:
        """
        Fetch exchangeInfo + fundingInfo once to build exact USDT PERPETUAL TRADING whitelist.
        Returns True on success, False on error.
        """
        try:
            logger.info("Refreshing funding meta...")
            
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
                    interval_hours = info.get("fundingIntervalHours", 8)
                    new_interval_map[symbol] = interval_hours
                    adjusted_count += 1
            
            # Fill in defaults for unadjusted symbols
            for symbol in usdt_symbols:
                if symbol not in new_interval_map:
                    new_interval_map[symbol] = 8  # Default 8h
            
            self.interval_map = new_interval_map
            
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
        - Once loaded, refresh every 1 hour; if refresh fails, retry every 300s
        """
        sleep_sec = 3600 if self.interval_map else 10
        while self.running:
            await asyncio.sleep(sleep_sec)
            if not self.running:
                break
            ok = await self.refresh_funding_meta_once()
            if ok:
                sleep_sec = 3600
            else:
                sleep_sec = 300 if self.interval_map else 10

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
                price_window_store.record(symbol, item["mark"], now_ms)
                
                updates.append({
                    "symbol": symbol,
                    "rate": item["rate"],
                    "mark": item["mark"],
                    "next_funding_time": item["funding_time"],
                    "interval_hours": interval_hours
                })
            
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

