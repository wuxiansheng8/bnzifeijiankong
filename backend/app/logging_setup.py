import sys
from loguru import logger
from collections import deque
from threading import Lock
from typing import Deque


# In-memory ring buffer for WebSocket log streaming (last 2000 entries)
log_buffer: Deque[dict] = deque(maxlen=2000)
log_buffer_lock = Lock()


def buffer_sink(message):
    """Custom Loguru sink to capture logs into memory ring buffer"""
    record = message.record
    
    log_entry = {
        "ts": int(record["time"].timestamp() * 1000),  # Unix milliseconds
        "level": record["level"].name,
        "module": record["name"],
        "message": record["message"],
        "detail": record.get("exception")
    }
    
    with log_buffer_lock:
        log_buffer.append(log_entry)


def setup_logging():
    """
    Configure Loguru:
    - File rotation: daily, 14 days retention
    - Stdout for Docker logs
    - In-memory ring buffer for WebSocket streaming
    """
    # Remove default handler
    logger.remove()
    
    # Add stdout handler
    logger.add(
        sys.stdout,
        format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan> - <level>{message}</level>",
        level="INFO"
    )
    
    # Add file handler with rotation
    logger.add(
        "logs/app.log",
        rotation="00:00",  # Rotate daily at midnight
        retention="14 days",
        compression="gz",
        format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | {name}:{function} - {message}",
        level="INFO",
        enqueue=True  # Thread-safe
    )
    
    # Add custom sink for in-memory buffer
    logger.add(buffer_sink, level="INFO")
    
    logger.info("Logging system initialized")


def get_recent_logs(limit: int = 200) -> list[dict]:
    """Retrieve recent logs from memory buffer (newest first for UI)"""
    with log_buffer_lock:
        # Return in reverse order (newest first)
        return list(reversed(list(log_buffer)))[-limit:]
