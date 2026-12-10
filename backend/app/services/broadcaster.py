import asyncio
import json
from collections import defaultdict
from typing import Set, Dict
from loguru import logger


class Broadcaster:
    """
    WebSocket broadcaster with 1-second throttling.
    Merges multiple updates within 1s and broadcasts once.
    """
    
    def __init__(self):
        self.connections: Set[asyncio.Queue] = set()
        self.pending_messages: Dict[str, dict] = {}
        self.lock = asyncio.Lock()
        self.running = False
    
    async def register(self, queue: asyncio.Queue):
        """Register new WebSocket connection"""
        async with self.lock:
            self.connections.add(queue)
            logger.info(f"WS client connected, total: {len(self.connections)}")
    
    async def unregister(self, queue: asyncio.Queue):
        """Unregister WebSocket connection"""
        async with self.lock:
            self.connections.discard(queue)
            logger.info(f"WS client disconnected, total: {len(self.connections)}")
    
    async def broadcast(self, message_type: str, data, status: dict = None):
        """
        Queue message for broadcast.
        Messages are throttled and merged by type.

        Frame shape (per 开发文档 §8.3):
            {"type": "...", "ts": <ms>, "data": <payload>, "status": {...}?}
        """
        frame = {
            "type": message_type,
            "data": data,
            "ts": int(asyncio.get_event_loop().time() * 1000),
        }
        if status is not None:
            frame["status"] = status
        async with self.lock:
            self.pending_messages[message_type] = frame
    
    async def _broadcast_worker(self):
        """Background worker that broadcasts pending messages every 1s"""
        while self.running:
            try:
                await asyncio.sleep(1.0)
                
                async with self.lock:
                    if not self.pending_messages:
                        continue
                    
                    messages = list(self.pending_messages.values())
                    self.pending_messages.clear()
                    
                    # Remove dead connections
                    dead_connections = set()
                    
                    for conn_queue in self.connections:
                        for msg in messages:
                            try:
                                # Non-blocking put with size limit
                                if conn_queue.qsize() < 100:
                                    conn_queue.put_nowait(json.dumps(msg))
                                else:
                                    logger.warning("WS client queue full, dropping")
                                    dead_connections.add(conn_queue)
                            except Exception as e:
                                logger.warning(f"WS send failed: {e}")
                                dead_connections.add(conn_queue)
                    
                    # Clean up dead connections
                    self.connections -= dead_connections
            
            except Exception as e:
                logger.error(f"Broadcast worker error: {e}")
    
    async def start(self):
        """Start broadcaster"""
        self.running = True
        asyncio.create_task(self._broadcast_worker())
        logger.info("Broadcaster started")
    
    async def stop(self):
        """Stop broadcaster"""
        self.running = False
        logger.info("Broadcaster stopped")


# Global singleton
broadcaster = Broadcaster()
