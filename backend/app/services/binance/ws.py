import asyncio
import websockets
import json
import random
from typing import Callable, Awaitable
from loguru import logger


class BinanceWebSocketClient:
    """
    Binance WebSocket client for !markPrice@arr@1s stream.
    Features:
    - Exponential backoff reconnection
    - Dual-path fallback
    - Heartbeat monitoring
    """
    
    PRIMARY_URL = "wss://fstream.binance.com/market/stream?streams=!markPrice@arr@1s"
    FALLBACK_URL = "wss://fstream.binance.com/stream?streams=!markPrice@arr@1s"
    
    def __init__(self, on_message: Callable[[dict], Awaitable[None]]):
        self.on_message = on_message
        self.ws = None
        self.running = False
        self.reconnect_count = 0
        self.use_fallback = False
    
    async def connect(self):
        """Connect to WebSocket with fallback logic"""
        url = self.FALLBACK_URL if self.use_fallback else self.PRIMARY_URL
        
        try:
            logger.info(f"Connecting to Binance WS: {url}")
            self.ws = await asyncio.wait_for(
                websockets.connect(url, ping_interval=30, ping_timeout=10),
                timeout=10
            )
            logger.info("Binance WS connected")
            self.reconnect_count = 0
            return True
        
        except asyncio.TimeoutError:
            logger.warning(f"WS connection timeout, switching to fallback")
            self.use_fallback = not self.use_fallback
            return False
        
        except Exception as e:
            logger.error(f"WS connection failed: {e}")
            return False
    
    async def run(self):
        """Main WebSocket loop with reconnection"""
        self.running = True
        
        while self.running:
            if not await self.connect():
                await self._backoff_delay()
                continue
            
            try:
                await self._message_loop()
            
            except websockets.ConnectionClosed:
                logger.warning("WS connection closed, reconnecting...")
            
            except Exception as e:
                logger.error(f"WS error: {e}")
            
            finally:
                if self.ws:
                    await self.ws.close()
                    self.ws = None
            
            if self.running:
                await self._backoff_delay()
    
    async def _message_loop(self):
        """Process incoming messages"""
        async for message in self.ws:
            try:
                data = json.loads(message)
                
                # Extract data from stream wrapper
                if "data" in data:
                    await self.on_message(data["data"])
                else:
                    await self.on_message(data)
            
            except Exception as e:
                logger.error(f"Message processing error: {e}")
    
    async def _backoff_delay(self):
        """Exponential backoff with jitter: min(30, 2^n) ± 20%"""
        base_delay = min(30, 2 ** self.reconnect_count)
        jitter = random.uniform(0.8, 1.2)
        delay = base_delay * jitter
        
        logger.info(f"Reconnecting in {delay:.1f}s (attempt {self.reconnect_count + 1})")
        await asyncio.sleep(delay)
        
        self.reconnect_count += 1
    
    async def stop(self):
        """Stop WebSocket client"""
        self.running = False
        if self.ws:
            await self.ws.close()
        logger.info("Binance WS stopped")
