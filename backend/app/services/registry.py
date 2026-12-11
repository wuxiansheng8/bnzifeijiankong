import time
from typing import Dict, Optional
from threading import Lock


class MarketRegistry:
    """
    In-memory registry for latest market funding rates.
    Thread-safe singleton accessed by multiple services.
    """
    
    def __init__(self):
        self._rates: Dict[str, dict] = {}
        self._lock = Lock()
        self._last_update = 0
        self._stale = False
    
    def update(self, symbol: str, rate: float, mark: float,
               funding_time: int, interval_hours: int):
        """Update single symbol rate"""
        with self._lock:
            self._rates[symbol] = {
                "rate": rate,  # percentage
                "mark": mark,
                "funding_time": funding_time,
                "interval_hours": interval_hours,
                "updated_at": int(time.time() * 1000)
            }
            self._last_update = int(time.time() * 1000)
            self._stale = False
    
    def bulk_update(self, updates: list):
        """Bulk update multiple symbols"""
        with self._lock:
            for item in updates:
                self._rates[item["symbol"]] = {
                    "rate": item["rate"],
                    "mark": item["mark"],
                    "funding_time": item["funding_time"],
                    "interval_hours": item.get("interval_hours", 8),
                    "updated_at": int(time.time() * 1000)
                }
            self._last_update = int(time.time() * 1000)
            self._stale = False
    
    def get(self, symbol: str) -> Optional[dict]:
        """Get rate for a symbol"""
        with self._lock:
            return self._rates.get(symbol)
    
    def get_all(self) -> dict:
        """Get all rates (copy)"""
        with self._lock:
            return dict(self._rates)
    
    def get_by_interval(self, interval_hours: int) -> dict:
        """Get all symbols with specific interval"""
        with self._lock:
            return {
                symbol: data for symbol, data in self._rates.items()
                if data.get("interval_hours") == interval_hours
            }
    
    def prune_except(self, valid_symbols: set[str]) -> int:
        """Remove symbols not in valid_symbols (e.g. delisted / SETTLING / non-USDT). Returns removed count."""
        with self._lock:
            stale_keys = [sym for sym in self._rates.keys() if sym not in valid_symbols]
            for sym in stale_keys:
                del self._rates[sym]
            return len(stale_keys)

    def mark_stale(self):
        """Mark data as stale (no update for 60s)"""
        with self._lock:
            self._stale = True
    
    def is_stale(self) -> bool:
        """Check if data is stale"""
        with self._lock:
            # Stale if no update for 60 seconds
            if int(time.time() * 1000) - self._last_update > 60000:
                self._stale = True
            return self._stale
    
    def get_status(self) -> dict:
        """Get registry status"""
        with self._lock:
            return {
                "symbol_count": len(self._rates),
                "last_update": self._last_update,
                "stale": self._stale
            }


# Global singleton
registry = MarketRegistry()
