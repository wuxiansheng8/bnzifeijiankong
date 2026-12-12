"""
In-memory sliding price window for all USDT perpetual symbols.
Samples mark prices every 10 seconds using compact C arrays (array('q') + array('d'),
16 bytes/sample) with dynamic retention (max(window_minutes, 60) + 10m) and O(log N)
bisect lookups to keep memory usage ~3.5 MB on low-RAM VPS hosts.
"""

from array import array
from bisect import bisect_left, bisect_right
from threading import Lock
import time
from typing import Dict, Iterable, Optional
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
    Thread-safe, memory-compact sliding window store for mark prices.
    - Sample interval: 10 seconds per symbol (unchanged precision)
    - Storage: parallel C arrays array('q') (ms timestamp) + array('d') (float64 price)
      => 16 bytes/sample (~7.5x smaller than Python (int, float) tuples)
    - Retention: dynamic max(configured_window_minutes, 60) + 10 minutes (clamped to <= 24h + 10m)
    - Lookup: O(log N) bisect_right instead of O(N) linear scan from oldest point
    """

    SAMPLE_INTERVAL_MS = 10_000
    MIN_RETENTION_MINUTES = 70          # >= 60m UI tab + 10m buffer
    MAX_RETENTION_MINUTES = 24 * 60 + 10  # 24h max window + 10m buffer
    TRIM_BATCH_MS = 5 * 60_000          # batch-trim every ~5 minutes to keep appends O(1)

    def __init__(self, retention_minutes: int = MIN_RETENTION_MINUTES):
        self._lock = Lock()
        self._ts: Dict[str, array] = {}
        self._prices: Dict[str, array] = {}
        self._last_sample_ts: Dict[str, int] = {}
        self._retention_ms: int = self._clamp_retention_ms(retention_minutes)

    @classmethod
    def _clamp_retention_ms(cls, window_minutes: int) -> int:
        target_min = max(cls.MIN_RETENTION_MINUTES, min(cls.MAX_RETENTION_MINUTES, int(window_minutes) + 10))
        return target_min * 60 * 1000

    @property
    def retention_ms(self) -> int:
        return self._retention_ms

    def set_retention_minutes(self, window_minutes: int) -> bool:
        """
        Update dynamic retention based on configured window_minutes.
        Trims excess history immediately if retention shrinks.
        Returns True if retention increased (caller may re-hydrate older rows from DB).
        """
        new_ms = self._clamp_retention_ms(window_minutes)
        with self._lock:
            old_ms = self._retention_ms
            if new_ms == old_ms:
                return False
            self._retention_ms = new_ms
            if new_ms < old_ms:
                now = int(time.time() * 1000)
                cutoff = now - new_ms
                for sym, ts_arr in self._ts.items():
                    if ts_arr and ts_arr[0] < cutoff:
                        idx = bisect_left(ts_arr, cutoff)
                        if idx > 0:
                            del ts_arr[:idx]
                            del self._prices[sym][:idx]
            return new_ms > old_ms

    def record(self, symbol: str, price: float, ts_ms: Optional[int] = None) -> None:
        """Record a mark price sample if >= SAMPLE_INTERVAL_MS since last sample."""
        if not symbol or price is None or price <= 0:
            return
        now = int(ts_ms) if ts_ms is not None else int(time.time() * 1000)

        with self._lock:
            last_ts = self._last_sample_ts.get(symbol, 0)
            if now - last_ts < self.SAMPLE_INTERVAL_MS:
                return

            ts_arr = self._ts.get(symbol)
            if ts_arr is None:
                ts_arr = array("q")
                price_arr = array("d")
                self._ts[symbol] = ts_arr
                self._prices[symbol] = price_arr
            else:
                price_arr = self._prices[symbol]

            ts_arr.append(now)
            price_arr.append(float(price))
            self._last_sample_ts[symbol] = now

            cutoff = now - self._retention_ms
            if ts_arr and (cutoff - ts_arr[0]) >= self.TRIM_BATCH_MS:
                idx = bisect_left(ts_arr, cutoff)
                if idx > 0:
                    del ts_arr[:idx]
                    del price_arr[:idx]

    def hydrate_from_rows(self, rows: Iterable) -> int:
        """
        Hydrate sliding window from historical funding_history rows (sorted by ts ASC).
        Accepts any iterable of either (symbol, mark, ts) tuples/sqlite3.Row or dicts
        so DB cursors can stream directly without materializing a large list of dicts.
        Supports both cold start (empty store) and window enlargement (prepending older
        rows before existing live samples).
        """
        loaded = 0
        now = int(time.time() * 1000)
        cutoff = now - self._retention_ms

        grouped_ts: Dict[str, array] = {}
        grouped_prices: Dict[str, array] = {}
        for row in rows:
            if isinstance(row, dict):
                sym = row.get("symbol")
                mark = row.get("mark")
                ts = row.get("ts")
            else:
                sym, mark, ts = row[0], row[1], row[2]
            if not sym or mark is None or mark <= 0 or not ts or ts < cutoff:
                continue
            ts_int = int(ts)
            gts = grouped_ts.get(sym)
            if gts is None:
                gts = array("q")
                gpx = array("d")
                grouped_ts[sym] = gts
                grouped_prices[sym] = gpx
            else:
                gpx = grouped_prices[sym]
            if not gts or ts_int > gts[-1]:
                gts.append(ts_int)
                gpx.append(float(mark))

        with self._lock:
            for sym, gts in grouped_ts.items():
                gpx = grouped_prices[sym]
                ts_arr = self._ts.get(sym)
                if ts_arr is None or len(ts_arr) == 0:
                    self._ts[sym] = gts
                    self._prices[sym] = gpx
                    self._last_sample_ts[sym] = gts[-1]
                    loaded += len(gts)
                else:
                    # Prepend only strictly older rows before earliest live sample
                    first_existing = ts_arr[0]
                    cut = bisect_left(gts, first_existing)
                    if cut > 0:
                        merged_ts = gts[:cut]
                        merged_ts.extend(ts_arr)
                        merged_px = gpx[:cut]
                        merged_px.extend(self._prices[sym])
                        self._ts[sym] = merged_ts
                        self._prices[sym] = merged_px
                        loaded += cut
        return loaded

    def prune_except(self, valid_symbols: set[str]) -> int:
        with self._lock:
            stale = [s for s in self._ts.keys() if s not in valid_symbols]
            for s in stale:
                del self._ts[s]
                del self._prices[s]
                self._last_sample_ts.pop(s, None)
            return len(stale)

    def clear(self) -> None:
        with self._lock:
            self._ts.clear()
            self._prices.clear()
            self._last_sample_ts.clear()
            self._retention_ms = self.MIN_RETENTION_MINUTES * 60 * 1000

    def get_change(
        self,
        symbol: str,
        current_price: float,
        window_minutes: int,
        now_ms: Optional[int] = None,
    ) -> Optional[Dict[str, float]]:
        """
        Calculate percentage change: (current_price - price_N_min_ago) / price_N_min_ago * 100.
        Uses O(log N) bisect_right to find the latest sample <= (now - window_minutes).
        Returns None if insufficient history exists for the window (requires data covering
        at least 50% of window or at least 1 sample at/before target timestamp).
        """
        if current_price <= 0 or window_minutes <= 0:
            return None

        now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        window_ms = window_minutes * 60 * 1000
        target_ts = now - window_ms

        with self._lock:
            ts_arr = self._ts.get(symbol)
            if not ts_arr:
                return None
            price_arr = self._prices[symbol]

            idx = bisect_right(ts_arr, target_ts) - 1
            if idx >= 0:
                base_ts = ts_arr[idx]
                base_price = price_arr[idx]
            else:
                # History does not fully reach window_minutes yet; allow if >= 50% covered
                base_ts = ts_arr[0]
                if now - base_ts < max(10_000, window_ms // 2):
                    return None
                base_price = price_arr[0]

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
