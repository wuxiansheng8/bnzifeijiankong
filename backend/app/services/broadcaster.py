import asyncio
import json
from collections import defaultdict
from typing import Set, Dict
from loguru import logger


class Broadcaster:
    """
    WebSocket broadcaster with 1-second throttling.
    - Coalesces high-frequency snapshot frames (`rates`, `positions`) by type.
    - Queues discrete event frames (`alert`, `price_alert`, `log`) in order so multiple
      alerts firing within the same second do not overwrite each other.
    """

    COALESCED_TYPES = frozenset({"rates", "positions"})
    MAX_EVENT_BATCH = 200
    
    def __init__(self):
        self.connections: Set[asyncio.Queue] = set()
        self.pending_messages: Dict[str, dict] = {}
        self.pending_events: list[dict] = []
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
            if message_type in self.COALESCED_TYPES:
                self.pending_messages[message_type] = frame
            else:
                if len(self.pending_events) >= self.MAX_EVENT_BATCH:
                    self.pending_events.pop(0)
                self.pending_events.append(frame)
    
    async def _broadcast_worker(self):
        """Background worker that broadcasts pending messages every 1s"""
        while self.running:
            try:
                await asyncio.sleep(1.0)
                
                async with self.lock:
                    if not self.pending_messages and not self.pending_events:
                        continue
                    
                    messages = list(self.pending_messages.values()) + list(self.pending_events)
                    self.pending_messages.clear()
                    self.pending_events.clear()
                    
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
                    
                    # Clean up dead connections and notify their WS handlers to close
                    self.connections -= dead_connections
                    for dead_q in dead_connections:
                        try:
                            while not dead_q.empty():
                                dead_q.get_nowait()
                        except Exception:
                            pass
                        try:
                            dead_q.put_nowait(None)
                        except Exception:
                            pass
            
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
