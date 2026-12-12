"""
Price anomaly evaluator service:
- On startup: hydrates price_window_store from funding_history.mark (last 24h)
- Every 1s: evaluates all USDT perpetual symbols against price_alert_config
- On trigger (pump or dump): writes price_alert_state + alerts history and dispatches TG + FlashDuty
"""

import asyncio
import json
import time
from loguru import logger

import app.db as db_module
from app.config import load_settings
from app.db import get_read_conn
from app.repository.alerts_repo import AlertsRepository
from app.repository.price_alerts_repo import PriceAlertsRepository
from app.repository.settings_repo import SettingsRepository
from app.services.broadcaster import broadcaster
from app.services.evaluator import evaluator_service
from app.services.price_window import normalize_price_alert_config, price_window_store
from app.services.registry import registry
from app.services.rules import is_dnd_active

config = load_settings()


class PriceEvaluatorService:
    """Evaluates sliding-window price pump/dump anomalies."""

    def __init__(self):
        self.running = False

    def hydrate_window_from_db(self, window_minutes: int | None = None) -> int:
        """Load recent mark price snapshots from funding_history matching active retention."""
        try:
            with get_read_conn(config.DB_PATH) as conn:
                if window_minutes is None:
                    settings = SettingsRepository.get(conn)
                    p_cfg = normalize_price_alert_config(
                        settings.get("price_alert_config") if settings else None
                    )
                    window_minutes = int(p_cfg["window_minutes"])
                price_window_store.set_retention_minutes(window_minutes)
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
        """Run one evaluation pass across all symbols. Returns number of alerts fired."""
        with get_read_conn(config.DB_PATH) as conn:
            settings = SettingsRepository.get(conn)
            if not settings:
                return 0
            p_cfg = normalize_price_alert_config(settings.get("price_alert_config"))
            if not p_cfg["enabled"]:
                return 0
            window_minutes = int(p_cfg["window_minutes"])
            retention_expanded = price_window_store.set_retention_minutes(window_minutes)
            state_rows = PriceAlertsRepository.get_all_states(conn)

        if retention_expanded:
            # Run DB backfill off the event loop so large windows do not stall WS heartbeats
            await asyncio.to_thread(self.hydrate_window_from_db, window_minutes)

        up_threshold = p_cfg["up_threshold"]
        down_threshold = p_cfg["down_threshold"]
        cooldown_ms = int(p_cfg["cooldown_minutes"]) * 60 * 1000

        if up_threshold is None and down_threshold is None:
            return 0

        state_map = {(r["symbol"], r["direction"]): r for r in state_rows}
        all_rates = registry.get_all()
        now_ms = int(time.time() * 1000)
        is_dnd = is_dnd_active(
            bool(settings.get("dnd_enabled", 0)),
            settings.get("dnd_start", "00:00"),
            settings.get("dnd_end", "08:00"),
        )

        fired_count = 0
        for symbol, data in all_rates.items():
            mark = data.get("mark", 0.0)
            if not mark or mark <= 0:
                continue

            change = price_window_store.get_change(symbol, mark, window_minutes, now_ms=now_ms)
            if not change:
                continue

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

            existing = state_map.get((symbol, direction))
            if existing:
                last_ref_ts = max(
                    existing.get("fired_at") or 0,
                    existing.get("dismissed_at") or 0,
                )
                if now_ms - last_ref_ts < cooldown_ms:
                    continue

            alert_type = "price_pump" if direction == "up" else "price_dump"
            channels: dict[str, str] = {}
            if settings.get("tg_enabled"):
                channels["telegram"] = "queued"
            if settings.get("flashduty_enabled"):
                channels["flashduty"] = "muted_dnd" if is_dnd else "queued"
            channels_json = json.dumps(channels)

            base_price = change["base_price"]

            def _write_tx(
                _sym=symbol,
                _dir=direction,
                _win=window_minutes,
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
                        _sym, _dir, _win, _base, _cur, _pct, _thr, _now, auto_commit=False
                    )
                    AlertsRepository.insert_alert(
                        _sym, _pct, _win, _thr, _dir, _atype, _ch, _now, _now, auto_commit=False
                    )
                    db_module.write_connection.commit()
                except Exception:
                    db_module.write_connection.rollback()
                    raise

            await db_module.execute_write(_write_tx)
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
                "window_minutes": window_minutes,
                "base_price": base_price,
                "current_price": mark,
            })

            await broadcaster.broadcast("price_alert", {
                "symbol": symbol,
                "direction": direction,
                "window_minutes": window_minutes,
                "base_price": base_price,
                "current_price": mark,
                "change_pct": pct,
                "threshold": threshold,
                "fired_at": now_ms,
                "channels": channels,
            })

            logger.info(
                f"Price anomaly triggered: {symbol} {direction} {pct:+.2f}% "
                f"({window_minutes}m, {base_price:g} -> {mark:g}, threshold={threshold:+.2f}%)"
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
