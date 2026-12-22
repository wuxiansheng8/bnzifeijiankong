"""
In-memory sliding price window for all USDT perpetual symbols.
Samples mark prices every 10 seconds using compact C arrays (array('q') + array('d'),
16 bytes/sample) with dynamic retention (max(window_minutes, 60) + 10m) and O(log N)
bisect lookups to keep memory usage ~3.5 MB on low-RAM VPS hosts.
"""

from array import array
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from threading import Lock
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple
from loguru import logger


BJT = timezone(timedelta(hours=8))
DAILY_DAYS = 5
MAX_PRICE_ALERT_RULES = 5


def compute_daily_anchors_bjt(now_ms: int, days: int = DAILY_DAYS) -> List[Tuple[str, int]]:
    """
    Compute `days` consecutive 08:00 (UTC+8) anchor timestamps ending at the most recent 08:00 <= now.
    - Before 08:00 BJT (e.g. 12-22 02:39): anchor_0 is 12-21 08:00 -> col 0 is "今日(08:00)",
      col 1 is "12-20" (12-21 08:00 vs 12-20 08:00), ..., col 4 is "12-17".
    - At/after 08:00 BJT (e.g. 12-22 14:00): anchor_0 is 12-22 08:00 -> col 0 is "今日(08:00)",
      col 1 is "12-21" (12-22 08:00 vs 12-21 08:00), ..., col 4 is "12-18".
    Returns [(label, anchor_ts_ms), ...] of length `days`.
    """
    now_bjt = datetime.fromtimestamp(now_ms / 1000.0, tz=BJT)
    today_8am = now_bjt.replace(hour=8, minute=0, second=0, microsecond=0)
    anchor_0 = today_8am if now_bjt >= today_8am else (today_8am - timedelta(days=1))

    anchors: List[Tuple[str, int]] = []
    for k in range(days):
        dt = anchor_0 - timedelta(days=k)
        label = "今日(08:00)" if k == 0 else dt.strftime("%m-%d")
        anchors.append((label, int(dt.timestamp() * 1000)))
    return anchors

DEFAULT_PRICE_ALERT_RULE: Dict[str, Any] = {
    "id": "r1",
    "mode": "rolling",  # "rolling" | "daily"
    "window_minutes": 30,
    "enabled": True,
    "up_threshold": 30.0,
    "down_threshold": -30.0,
    "cooldown_minutes": 5,
}

DEFAULT_PRICE_ALERT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "rules": [dict(DEFAULT_PRICE_ALERT_RULE)],
    # Legacy top-level mirror fields for backward compatibility
    "window_minutes": 30,
    "up_threshold": 30.0,
    "down_threshold": -30.0,
    "cooldown_minutes": 5,
}


def price_rule_key(mode: str, window_minutes: int) -> str:
    """Stable deterministic key for price_alert_state per (symbol, direction, rule_key)."""
    if mode == "daily" or window_minutes <= 0:
        return "daily"
    return f"m{int(window_minutes)}"


def format_price_window_label(window_minutes: int, mode: str = "rolling") -> str:
    """Human-readable label for a price alert window."""
    if mode == "daily" or window_minutes <= 0:
        return "今日(08:00)"
    m = int(window_minutes)
    if m >= 60 and m % 60 == 0:
        return f"{m // 60}小时"
    return f"{m}分钟"


def _normalize_single_rule(raw_rule: Any, fallback_id: str) -> Dict[str, Any]:
    r = raw_rule if isinstance(raw_rule, dict) else {}

    rule_id = str(r.get("id") or "").strip() or fallback_id
    raw_mode = str(r.get("mode") or "rolling").strip().lower()
    mode = "daily" if raw_mode == "daily" else "rolling"

    if mode == "daily":
        window_minutes = 0
    else:
        raw_win = r.get("window_minutes", DEFAULT_PRICE_ALERT_RULE["window_minutes"])
        try:
            window_minutes = max(1, min(1440, int(raw_win)))
        except (TypeError, ValueError):
            window_minutes = 30

    raw_cd = r.get("cooldown_minutes", DEFAULT_PRICE_ALERT_RULE["cooldown_minutes"])
    try:
        cooldown_minutes = max(1, min(1440, int(raw_cd)))
    except (TypeError, ValueError):
        cooldown_minutes = 5

    raw_up = r.get("up_threshold") if "up_threshold" in r else DEFAULT_PRICE_ALERT_RULE["up_threshold"]
    raw_down = r.get("down_threshold") if "down_threshold" in r else DEFAULT_PRICE_ALERT_RULE["down_threshold"]

    up_threshold: Optional[float] = None
    if raw_up is not None and raw_up != "":
        try:
            val = float(raw_up)
            up_threshold = abs(val) if val != 0 else None
        except (TypeError, ValueError):
            up_threshold = None

    down_threshold: Optional[float] = None
    if raw_down is not None and raw_down != "":
        try:
            val = float(raw_down)
            down_threshold = -abs(val) if val != 0 else None
        except (TypeError, ValueError):
            down_threshold = None

    enabled = bool(r.get("enabled", True))

    return {
        "id": rule_id,
        "mode": mode,
        "window_minutes": window_minutes,
        "enabled": enabled,
        "up_threshold": up_threshold,
        "down_threshold": down_threshold,
        "cooldown_minutes": cooldown_minutes,
    }


def normalize_price_alert_config(raw: object) -> Dict[str, Any]:
    """
    Normalize price_alert_config from JSON string or dict with safe bounds.
    Supports both new multi-rule format (`rules: [...]`) and legacy single-rule format
    (auto-migrated into a 1-item `rules` list). Always populates top-level legacy mirror
    fields (`window_minutes`, `up_threshold`, `down_threshold`, `cooldown_minutes`).
    """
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

    raw_rules = parsed.get("rules")
    rules: List[Dict[str, Any]] = []
    if isinstance(raw_rules, list) and len(raw_rules) > 0:
        seen_ids: set[str] = set()
        seen_rule_keys: set[str] = set()
        for idx, item in enumerate(raw_rules):
            if len(rules) >= MAX_PRICE_ALERT_RULES:
                break
            norm = _normalize_single_rule(item, fallback_id=f"r{idx + 1}")
            r_key = price_rule_key(norm["mode"], norm["window_minutes"])
            if r_key in seen_rule_keys:
                continue
            seen_rule_keys.add(r_key)
            if norm["id"] in seen_ids:
                norm["id"] = f"r{idx + 1}"
            seen_ids.add(norm["id"])
            rules.append(norm)
    else:
        # Legacy single-rule config -> migrate transparently into rules[0]
        legacy_rule = {
            "id": "r1",
            "mode": "rolling",
            "window_minutes": parsed.get("window_minutes", DEFAULT_PRICE_ALERT_RULE["window_minutes"]),
            "enabled": True,
            "up_threshold": parsed.get("up_threshold", DEFAULT_PRICE_ALERT_RULE["up_threshold"])
            if "up_threshold" in parsed
            else DEFAULT_PRICE_ALERT_RULE["up_threshold"],
            "down_threshold": parsed.get("down_threshold", DEFAULT_PRICE_ALERT_RULE["down_threshold"])
            if "down_threshold" in parsed
            else DEFAULT_PRICE_ALERT_RULE["down_threshold"],
            "cooldown_minutes": parsed.get("cooldown_minutes", DEFAULT_PRICE_ALERT_RULE["cooldown_minutes"]),
        }
        rules.append(_normalize_single_rule(legacy_rule, fallback_id="r1"))

    # Pick primary rolling rule for legacy top-level mirror fields
    primary = next(
        (r for r in rules if r["enabled"] and r["mode"] == "rolling"),
        next((r for r in rules if r["mode"] == "rolling"), rules[0]),
    )

    return {
        "enabled": enabled,
        "rules": rules,
        "window_minutes": primary["window_minutes"] if primary["window_minutes"] > 0 else 60,
        "up_threshold": primary["up_threshold"],
        "down_threshold": primary["down_threshold"],
        "cooldown_minutes": primary["cooldown_minutes"],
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
