"""
Price anomaly evaluator service:
- On startup: hydrates price_window_store from funding_history.mark (<= 60m + 10m buffer)
- Every 1s: evaluates all USDT perpetual symbols against all enabled rules in price_alert_config
  - Rolling rules <= 60m: O(log N) in-memory sliding window (10s precision, ~3.5 MB RAM)
  - Rolling rules > 60m & daily (08:00 BJT): indexed SQLite funding_history slice with short TTL cache (0 extra RAM)
- On trigger (pump or dump): writes price_alert_state + alerts history and dispatches TG + FlashDuty
"""

import asyncio
import json
import time
from typing import Dict, Optional, Tuple
from loguru import logger

import app.db as db_module
from app.config import load_settings
from app.db import get_read_conn
from app.repository.alerts_repo import AlertsRepository
from app.repository.funding_repo import FundingRepository
from app.repository.price_alerts_repo import PriceAlertsRepository
from app.repository.settings_repo import SettingsRepository
from app.services.broadcaster import broadcaster
from app.services.evaluator import evaluator_service
from app.services.price_window import (
    compute_daily_anchors_bjt,
    format_price_window_label,
    normalize_price_alert_config,
    price_rule_key,
    price_window_store,
)
from app.services.registry import registry
from app.services.rules import is_dnd_active

config = load_settings()

# Keep in-memory sliding window capped at 60m (+10m buffer = 70m) so long-window rules never inflate VPS RAM
_MEM_MAX_WINDOW_MINUTES = 60
_ROLLING_DB_CACHE_TTL_SEC = 10.0
_DAILY_DB_CACHE_TTL_SEC = 60.0


class PriceEvaluatorService:
    """Evaluates multi-rule sliding-window & 08:00-daily price pump/dump anomalies."""

    def __init__(self):
        self.running = False
        self._rolling_db_cache: Dict[int, Tuple[float, Dict[str, float]]] = {}
        self._daily_db_cache: Optional[Tuple[int, float, Dict[str, float]]] = None

    def clear_caches(self) -> None:
        self._rolling_db_cache.clear()
        self._daily_db_cache = None

    def _get_rolling_db_snapshot(self, conn, window_minutes: int, now_ms: int) -> Dict[str, float]:
        now_mono = time.monotonic()
        cached = self._rolling_db_cache.get(window_minutes)
        if cached and (now_mono - cached[0]) < _ROLLING_DB_CACHE_TTL_SEC:
            return cached[1]
        target_ts = now_ms - window_minutes * 60 * 1000
        snap = FundingRepository.get_mark_snapshot_near(conn, target_ts)
        if snap:
            self._rolling_db_cache[window_minutes] = (now_mono, snap)
        return snap

    def _get_daily_anchor_snapshot(self, conn, now_ms: int) -> Tuple[int, Dict[str, float]]:
        anchors = compute_daily_anchors_bjt(now_ms, days=1)
        anchor_0_ts = anchors[0][1]
        now_mono = time.monotonic()
        if (
            self._daily_db_cache is not None
            and self._daily_db_cache[0] == anchor_0_ts
            and (now_mono - self._daily_db_cache[1]) < _DAILY_DB_CACHE_TTL_SEC
        ):
            return anchor_0_ts, self._daily_db_cache[2]
        snap = FundingRepository.get_mark_snapshot_near(conn, anchor_0_ts)
        if snap:
            self._daily_db_cache = (anchor_0_ts, now_mono, snap)
        return anchor_0_ts, snap

    def hydrate_window_from_db(self, window_minutes: int | None = None) -> int:
        """Load recent mark price snapshots from funding_history (capped at 60m + 10m buffer)."""
        try:
            with get_read_conn(config.DB_PATH) as conn:
                if window_minutes is None:
                    settings = SettingsRepository.get(conn)
                    p_cfg = normalize_price_alert_config(
                        settings.get("price_alert_config") if settings else None
                    )
                    rolling_wins = [
                        int(r["window_minutes"])
                        for r in p_cfg.get("rules", [])
                        if r.get("mode") == "rolling" and int(r.get("window_minutes", 0)) <= _MEM_MAX_WINDOW_MINUTES
                    ]
                    window_minutes = max(rolling_wins) if rolling_wins else _MEM_MAX_WINDOW_MINUTES
                capped_win = min(int(window_minutes), _MEM_MAX_WINDOW_MINUTES)
                price_window_store.set_retention_minutes(capped_win)
                cutoff = int(time.time() * 1000) - price_window_store.retention_ms
                # Use tuple cursor (row_factory=None) and stream directly into C arrays to avoid
                # materializing hundreds of thousands of temporary Python dicts on low-RAM VPS.
                conn.row_factory = None
                cursor = conn.execute(
                    """
                    SELECT symbol, mark, ts
                    FROM funding_history
                    WHERE mark IS NOT NULL AND mark > 0 AND ts >= ?
                    ORDER BY ts ASC
                    """,
                    (cutoff,),
                )
                loaded = price_window_store.hydrate_from_rows(cursor)
            logger.info(
                f"Price window hydrated with {loaded} mark samples "
                f"(retention={price_window_store.retention_ms // 60_000}m)"
            )
            return loaded
        except Exception as e:
            logger.warning(f"Price window hydration skipped: {e}")
            return 0

    async def evaluate_once(self) -> int:
        """Run one evaluation pass across all symbols & enabled rules. Returns number of alerts fired."""
        now_ms = int(time.time() * 1000)

        with get_read_conn(config.DB_PATH) as conn:
            settings = SettingsRepository.get(conn)
            if not settings:
                return 0
            p_cfg = normalize_price_alert_config(settings.get("price_alert_config"))
            if not p_cfg["enabled"]:
                return 0

            active_rules = [
                r
                for r in p_cfg.get("rules", [])
                if r.get("enabled")
                and (r.get("up_threshold") is not None or r.get("down_threshold") is not None)
            ]
            if not active_rules:
                return 0

            # Keep in-memory retention bounded to <= 60m (+10m buffer)
            price_window_store.set_retention_minutes(_MEM_MAX_WINDOW_MINUTES)
            state_rows = PriceAlertsRepository.get_all_states(conn)

            # Preload DB snapshot slices for any long-window (>60m) or daily (08:00) rules
            db_snapshots: Dict[str, Dict[str, float]] = {}
            daily_anchor_0_ts = 0
            for rule in active_rules:
                r_mode = rule["mode"]
                r_win = int(rule["window_minutes"])
                r_key = price_rule_key(r_mode, r_win)
                if r_key in db_snapshots:
                    continue
                if r_mode == "daily":
                    daily_anchor_0_ts, db_snapshots[r_key] = self._get_daily_anchor_snapshot(conn, now_ms)
                elif r_win > _MEM_MAX_WINDOW_MINUTES:
                    db_snapshots[r_key] = self._get_rolling_db_snapshot(conn, r_win, now_ms)

        state_map = {
            (
                r["symbol"],
                r["direction"],
                r.get("rule_key") or ("daily" if int(r["window_minutes"]) <= 0 else f"m{int(r['window_minutes'])}"),
            ): r
            for r in state_rows
        }
        all_rates = registry.get_all()
        is_dnd = is_dnd_active(
            bool(settings.get("dnd_enabled", 0)),
            settings.get("dnd_start", "00:00"),
            settings.get("dnd_end", "08:00"),
        )

        fired_count = 0
        for rule in active_rules:
            r_mode = rule["mode"]
            r_win = int(rule["window_minutes"])
            r_key = price_rule_key(r_mode, r_win)
            r_label = format_price_window_label(r_win, r_mode)
            up_threshold = rule["up_threshold"]
            down_threshold = rule["down_threshold"]
            cooldown_ms = int(rule["cooldown_minutes"]) * 60 * 1000
            snap_map = db_snapshots.get(r_key)

            for symbol, data in all_rates.items():
                mark = data.get("mark", 0.0)
                if not mark or mark <= 0:
                    continue

                if snap_map is not None:
                    base_price = snap_map.get(symbol)
                    if not base_price or base_price <= 0:
                        continue
                    pct = ((mark - base_price) / base_price) * 100.0
                else:
                    change = price_window_store.get_change(symbol, mark, r_win, now_ms=now_ms)
                    if not change:
                        continue
                    base_price = change["base_price"]
                    pct = change["change_pct"]

                direction = None
                threshold = None
                if up_threshold is not None and pct >= up_threshold:
                    direction = "up"
                    threshold = up_threshold
                elif down_threshold is not None and pct <= down_threshold:
                    direction = "down"
                    threshold = down_threshold

                if direction is None or threshold is None:
                    continue

                existing = state_map.get((symbol, direction, r_key))
                if existing:
                    last_ref_ts = max(
                        existing.get("fired_at") or 0,
                        existing.get("dismissed_at") or 0,
                    )
                    # For daily (08:00 BJT) rule, pre-08:00 triggers/dismissals belonged to yesterday's daily bar
                    if r_mode == "daily" and daily_anchor_0_ts > 0 and last_ref_ts < daily_anchor_0_ts:
                        pass
                    elif now_ms - last_ref_ts < cooldown_ms:
                        continue

                alert_type = "price_pump" if direction == "up" else "price_dump"
                channels: dict[str, str] = {}
                if settings.get("tg_enabled"):
                    channels["telegram"] = "queued"
                if settings.get("flashduty_enabled"):
                    channels["flashduty"] = "muted_dnd" if is_dnd else "queued"
                channels_json = json.dumps(channels)

                def _write_tx(
                    _sym=symbol,
                    _dir=direction,
                    _win=r_win,
                    _rkey=r_key,
                    _base=base_price,
                    _cur=mark,
                    _pct=pct,
                    _thr=threshold,
                    _atype=alert_type,
                    _ch=channels_json,
                    _now=now_ms,
                ):
                    db_module.write_connection.execute("BEGIN IMMEDIATE")
                    try:
                        PriceAlertsRepository.upsert_triggered(
                            _sym, _dir, _win, _base, _cur, _pct, _thr, _now,
                            rule_key=_rkey, auto_commit=False,
                        )
                        AlertsRepository.insert_alert(
                            _sym, _pct, _win, _thr, _dir, _atype, _ch, _now, _now, auto_commit=False
                        )
                        db_module.write_connection.commit()
                    except Exception:
                        db_module.write_connection.rollback()
                        raise

                await db_module.execute_write(_write_tx)
                # Update in-memory state_map immediately to guard against duplicate rules with same rule_key
                state_map[(symbol, direction, r_key)] = {
                    "symbol": symbol,
                    "direction": direction,
                    "rule_key": r_key,
                    "fired_at": now_ms,
                    "dismissed_at": None,
                }
                fired_count += 1

                await evaluator_service.notifier_queue.put({
                    "type": "price_anomaly",
                    "symbol": symbol,
                    "rate": pct,
                    "kind": direction,
                    "threshold": threshold,
                    "interval_hours": 0,
                    "funding_time": now_ms,
                    "alert_type": alert_type,
                    "channels": channels,
                    "created_at": now_ms,
                    "window_minutes": r_win,
                    "window_label": r_label,
                    "rule_key": r_key,
                    "base_price": base_price,
                    "current_price": mark,
                })

                await broadcaster.broadcast("price_alert", {
                    "symbol": symbol,
                    "direction": direction,
                    "rule_key": r_key,
                    "window_minutes": r_win,
                    "window_label": r_label,
                    "base_price": base_price,
                    "current_price": mark,
                    "change_pct": pct,
                    "threshold": threshold,
                    "fired_at": now_ms,
                    "channels": channels,
                })

                logger.info(
                    f"Price anomaly triggered: {symbol} {direction} {pct:+.2f}% "
                    f"({r_label}, {base_price:g} -> {mark:g}, threshold={threshold:+.2f}%)"
                )

        return fired_count

    async def run(self):
        self.running = True
        await asyncio.to_thread(self.hydrate_window_from_db)
        logger.info("Price anomaly evaluator service started")
        while self.running:
            try:
                await asyncio.sleep(1)
                await self.evaluate_once()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Price evaluator loop error: {e}")

    async def stop(self):
        self.running = False
        logger.info("Price anomaly evaluator service stopped")


# Global singleton
price_evaluator_service = PriceEvaluatorService()
