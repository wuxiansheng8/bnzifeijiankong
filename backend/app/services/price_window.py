"""
In-memory sliding price window for all USDT perpetual symbols.
Samples mark prices every 10 seconds (up to 24h retention) and hydrates from
funding_history.mark on startup so custom windows work immediately after restart.
"""

from collections import deque
from threading import Lock
import time
from typing import Deque, Dict, List, Optional, Tuple
from loguru import logger


DEFAULT_PRICE_ALERT_CONFIG: Dict[str, object] = {
    "enabled": False,
    "window_minutes": 30,
    "up_threshold": 30.0,
    "down_threshold": -30.0,
    "cooldown_minutes": 5,
}


def normalize_price_alert_config(raw: object) -> Dict[str, object]:
    """Normalize price_alert_config from JSON string or dict with safe bounds."""
    import json

    parsed: dict = {}
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                parsed = loaded
        except Exception as e:
            logger.warning(f"Invalid price_alert_config JSON, using defaults: {e}")
    elif isinstance(raw, dict):
        parsed = raw

    enabled = bool(parsed.get("enabled", DEFAULT_PRICE_ALERT_CONFIG["enabled"]))

    raw_win = parsed.get("window_minutes", DEFAULT_PRICE_ALERT_CONFIG["window_minutes"])
    try:
        window_minutes = max(1, min(1440, int(raw_win)))
    except (TypeError, ValueError):
        window_minutes = 30

    raw_cd = parsed.get("cooldown_minutes", DEFAULT_PRICE_ALERT_CONFIG["cooldown_minutes"])
    try:
        cooldown_minutes = max(1, min(1440, int(raw_cd)))
    except (TypeError, ValueError):
        cooldown_minutes = 5

    raw_up = parsed.get("up_threshold", DEFAULT_PRICE_ALERT_CONFIG["up_threshold"])
    raw_down = parsed.get("down_threshold", DEFAULT_PRICE_ALERT_CONFIG["down_threshold"])

    up_threshold = float(raw_up) if raw_up is not None else None
    down_threshold = float(raw_down) if raw_down is not None else None
    if up_threshold is not None and up_threshold <= 0:
        up_threshold = abs(up_threshold) or None
    if down_threshold is not None and down_threshold > 0:
        down_threshold = -abs(down_threshold)

    return {
        "enabled": enabled,
        "window_minutes": window_minutes,
        "up_threshold": up_threshold,
        "down_threshold": down_threshold,
        "cooldown_minutes": cooldown_minutes,
    }


class PriceWindowStore:
    """
    Thread-safe sliding window store for mark prices.
    - Sample interval: 10 seconds per symbol
    - Retention: 24 hours (8640 points max per symbol; ~522 symbols => low memory footprint)
    """

    SAMPLE_INTERVAL_MS = 10_000
    MAX_RETENTION_MS = 24 * 3600 * 1000

    def __init__(self):
        self._lock = Lock()
        self._series: Dict[str, Deque[Tuple[int, float]]] = {}
        self._last_sample_ts: Dict[str, int] = {}

    def record(self, symbol: str, price: float, ts_ms: Optional[int] = None) -> None:
        """Record a mark price sample if >= SAMPLE_INTERVAL_MS since last sample."""
        if not symbol or price is None or price <= 0:
            return
        now = ts_ms if ts_ms is not None else int(time.time() * 1000)

        with self._lock:
            last_ts = self._last_sample_ts.get(symbol, 0)
            if now - last_ts < self.SAMPLE_INTERVAL_MS:
                return

            dq = self._series.get(symbol)
            if dq is None:
                dq = deque()
                self._series[symbol] = dq

            dq.append((now, float(price)))
            self._last_sample_ts[symbol] = now

            cutoff = now - self.MAX_RETENTION_MS
            while dq and dq[0][0] < cutoff:
                dq.popleft()

    def hydrate_from_rows(self, rows: List[dict]) -> int:
        """
        Hydrate sliding window from historical funding_history rows (sorted by ts ASC).
        Each row: {symbol, mark, ts}
        """
        loaded = 0
        now = int(time.time() * 1000)
        cutoff = now - self.MAX_RETENTION_MS

        with self._lock:
            for row in rows:
                sym = row.get("symbol")
                mark = row.get("mark")
                ts = row.get("ts")
                if not sym or mark is None or mark <= 0 or not ts or ts < cutoff:
                    continue
                dq = self._series.get(sym)
                if dq is None:
                    dq = deque()
                    self._series[sym] = dq
                if not dq or ts > dq[-1][0]:
                    dq.append((int(ts), float(mark)))
                    self._last_sample_ts[sym] = int(ts)
                    loaded += 1
        return loaded

    def prune_except(self, valid_symbols: set[str]) -> int:
        with self._lock:
            stale = [s for s in self._series.keys() if s not in valid_symbols]
            for s in stale:
                del self._series[s]
                self._last_sample_ts.pop(s, None)
            return len(stale)

    def clear(self) -> None:
        with self._lock:
            self._series.clear()
            self._last_sample_ts.clear()

    def get_change(
        self,
        symbol: str,
        current_price: float,
        window_minutes: int,
        now_ms: Optional[int] = None,
    ) -> Optional[Dict[str, float]]:
        """
        Calculate percentage change: (current_price - price_N_min_ago) / price_N_min_ago * 100.
        Returns None if insufficient history exists for the window (requires data covering at least 50% of window
        or at least 1 sample at/before target timestamp).
        """
        if current_price <= 0 or window_minutes <= 0:
            return None

        now = now_ms if now_ms is not None else int(time.time() * 1000)
        window_ms = window_minutes * 60 * 1000
        target_ts = now - window_ms

        with self._lock:
            dq = self._series.get(symbol)
            if not dq:
                return None

            # Find the sample closest to target_ts (prefer latest sample <= target_ts;
            # if oldest sample is slightly newer than target_ts but covers >= 50% of window, use oldest)
            base_ts, base_price = dq[0]
            if base_ts > target_ts:
                # History does not fully reach window_minutes yet
                elapsed = now - base_ts
                if elapsed < max(10_000, window_ms // 2):
                    return None
            else:
                # Walk forward to get the last sample <= target_ts
                for ts, p in dq:
                    if ts <= target_ts:
                        base_ts, base_price = ts, p
                    else:
                        break

        if base_price <= 0:
            return None

        change_pct = ((current_price - base_price) / base_price) * 100.0
        return {
            "base_price": base_price,
            "base_ts": base_ts,
            "current_price": current_price,
            "change_pct": change_pct,
        }


# Global singleton
price_window_store = PriceWindowStore()
