import asyncio
import time
import json
from typing import Dict, Set
from loguru import logger

from app.db import get_read_conn
import app.db as db_module
from app.config import load_settings
from app.services.registry import registry
from app.services.rules import AlertEvaluator
from app.repository.settings_repo import SettingsRepository
from app.repository.alerts_repo import AlertsRepository
from app.services.broadcaster import broadcaster


config = load_settings()


class AlertEvaluatorService:
    """
    Alert evaluator service:
    - Consume registry snapshots
    - Call rules.evaluate for breach/recovery
    - On breach: same transaction write alert_state + alerts + queue notification
    - On recovery: continuous 2 frames logic + TG only (not FD)
    """
    
    def __init__(self):
        self.running = False
        self.evaluator = None
        self.recovery_counters: Dict[str, int] = {}  # (symbol,kind,funding_time) -> consecutive recovery frames
        self.last_recovery_ts: Dict[str, int] = {}   # (symbol,kind,funding_time) -> last evaluated market updated_at
        self.notifier_queue = asyncio.Queue()
    
    async def run(self):
        """Main evaluator loop: triggered by market data updates"""
        self.running = True
        logger.info("Alert evaluator service started")
        try:
            await db_module.execute_write(AlertsRepository.expire_stale_breached)
        except Exception as e:
            logger.warning(f"Startup expire_stale_breached failed: {e}")
        
        while self.running:
            try:
                await asyncio.sleep(1)  # Check every second
                
                # 每轮单次读连接：批量加载配置与所有活跃告警状态（breached + 近7天 recovered），避免每秒开 500+ 次连接
                with get_read_conn(config.DB_PATH) as conn:
                    settings = SettingsRepository.get(conn)
                    state_rows = AlertsRepository.get_all_states(conn)
                
                if not settings:
                    continue
                
                state_map = {
                    (row["symbol"], row["kind"], row["funding_time"]): row
                    for row in state_rows
                }
                
                # Initialize evaluator with current settings
                self.evaluator = AlertEvaluator(settings)
                
                # Get all current rates from registry
                all_rates = registry.get_all()
                
                for symbol, rate_data in all_rates.items():
                    await self.evaluate_symbol(symbol, rate_data, settings, state_map)
            
            except Exception as e:
                logger.error(f"Evaluator loop error: {e}")
    
    async def evaluate_symbol(self, symbol: str, rate_data: dict, settings: dict,
                              state_map: dict | None = None):
        """Evaluate single symbol for breach and recovery"""
        try:
            rate = rate_data["rate"]
            funding_time = rate_data["funding_time"]
            interval_hours = rate_data.get("interval_hours", 8)
            
            # Check breach (per-interval switch & thresholds)
            is_breach, kind, is_dnd = self.evaluator.evaluate_breach(rate, interval_hours)
            
            if is_breach and kind:
                await self.handle_breach(
                    symbol, rate, kind, funding_time, interval_hours,
                    is_dnd, settings, state_map
                )
            
            # Check recovery for existing breached states
            for check_kind in ("neg", "pos"):
                if state_map is not None:
                    state = state_map.get((symbol, check_kind, funding_time))
                else:
                    with get_read_conn(config.DB_PATH) as conn:
                        state = AlertsRepository.get_alert_state(conn, symbol, check_kind, funding_time)
                
                if state and state["status"] == "breached":
                    is_recovered = self.evaluator.evaluate_recovery(rate, check_kind, interval_hours)
                    
                    if is_recovered:
                        await self.handle_recovery(
                            symbol, rate, check_kind, funding_time,
                            interval_hours, state, settings,
                            market_updated_at=rate_data.get("updated_at", 0)
                        )
                    else:
                        # Reset recovery counter if not recovered
                        counter_key = f"{symbol}:{check_kind}:{funding_time}"
                        self.recovery_counters[counter_key] = 0
                        self.last_recovery_ts.pop(counter_key, None)
        
        except Exception as e:
            logger.error(f"Symbol evaluation error {symbol}: {e}")
    
    async def handle_breach(self, symbol: str, rate: float, kind: str, 
                           funding_time: int, interval_hours: int, 
                           is_dnd: bool, settings: dict,
                           state_map: dict | None = None):
        """Handle breach detection"""
        try:
            # 优先使用主循环加载的内存状态快照，避免每次越线新开 DB 读连接
            if state_map is not None:
                existing = state_map.get((symbol, kind, funding_time))
            else:
                with get_read_conn(config.DB_PATH) as conn:
                    existing = AlertsRepository.get_alert_state(conn, symbol, kind, funding_time)
            
            if existing and existing["status"] in ("breached", "dismissed", "expired"):
                # Already breached (or dismissed/expired in this cycle), skip to avoid duplicate/UNIQUE errors
                return
            
            # If status='recovered', allow re-breach: update back to breached in same transaction
            is_rebreach = bool(existing and existing["status"] == "recovered")
            if is_rebreach:
                logger.info(f"Re-breach after recovery: {symbol} {kind}")
            
            # Write breach state + alert record in same transaction via serial write queue
            now = int(time.time() * 1000)
            ev = self.evaluator or AlertEvaluator(settings)
            threshold = ev.get_threshold(kind, interval_hours)
            
            if threshold is None:
                return
            
            alert_type = f"breach_{kind}"
            
            # Determine notification channels
            channels = {}
            
            # Telegram (always if enabled)
            if settings.get("tg_enabled"):
                channels["telegram"] = "queued"
            
            # FlashDuty (only if enabled and not DND)
            if settings.get("flashduty_enabled"):
                if is_dnd:
                    channels["flashduty"] = "muted_dnd"
                else:
                    channels["flashduty"] = "queued"
            
            channels_json = json.dumps(channels)

            def _write_breach_tx():
                db_module.write_connection.execute("BEGIN IMMEDIATE")
                try:
                    if is_rebreach:
                        # 重置 ok_sent=0 与 fired_at，确保二次触发后的 FlashDuty 关灯流程正常工作
                        db_module.write_connection.execute("""
                            UPDATE alert_state
                            SET status = 'breached', recovered_at = NULL,
                                fired_at = ?, ok_sent = 0,
                                last_rate = ?, updated_at = ?
                            WHERE symbol = ? AND kind = ? AND funding_time = ?
                        """, (now, rate, now, symbol, kind, funding_time))
                    else:
                        AlertsRepository.insert_alert_state(
                            symbol, kind, funding_time, now, rate, auto_commit=False
                        )
                    AlertsRepository.insert_alert(
                        symbol, rate, interval_hours, threshold, kind,
                        alert_type, channels_json, funding_time, now,
                        auto_commit=False
                    )
                    db_module.write_connection.commit()
                except Exception as tx_error:
                    db_module.write_connection.rollback()
                    logger.error(f"Transaction failed for {symbol} {kind}: {tx_error}")
                    raise

            await db_module.execute_write(_write_breach_tx)
            
            # Queue notification
            await self.notifier_queue.put({
                "type": "breach",
                "symbol": symbol,
                "rate": rate,
                "kind": kind,
                "threshold": threshold,
                "interval_hours": interval_hours,
                "funding_time": funding_time,
                "alert_type": alert_type,
                "channels": channels,
                "created_at": now
            })
            
            # Broadcast alert to frontend
            await broadcaster.broadcast("alert", {
                "symbol": symbol,
                "rate": rate,
                "alert_type": alert_type,
                "interval_hours": interval_hours,
                "created_at": now,
                "channels": channels
            })
            
            logger.info(f"Alert triggered: {symbol} {kind} breach (rate={rate:.4f}%, threshold={threshold:.4f}%)")
        
        except Exception as e:
            logger.error(f"Breach handling error: {e}")
    
    async def handle_recovery(self, symbol: str, rate: float, kind: str,
                             funding_time: int, interval_hours: int, state: dict,
                             settings: dict, market_updated_at: int = 0):
        """Handle recovery detection (requires 2 consecutive distinct market frames)"""
        try:
            counter_key = f"{symbol}:{kind}:{funding_time}"
            
            # Ignore unchanged stale market frame so one snapshot is not counted twice
            if market_updated_at > 0 and self.last_recovery_ts.get(counter_key) == market_updated_at:
                return
            if market_updated_at > 0:
                self.last_recovery_ts[counter_key] = market_updated_at
            
            # Increment recovery counter
            current_count = self.recovery_counters.get(counter_key, 0) + 1
            self.recovery_counters[counter_key] = current_count
            
            # Need 2 consecutive frames
            if current_count < 2:
                logger.debug(f"Recovery frame {current_count}/2 for {symbol} {kind}")
                return
            
            # Confirmed recovery after 2 frames
            now = int(time.time() * 1000)
            # 阈值来自当前周期配置（与 breach 一致）；state["last_rate"] 是触发时的费率，不是阈值
            ev = self.evaluator or AlertEvaluator(settings)
            threshold = ev.get_threshold(kind, interval_hours)
            if threshold is None:
                # 对应阈值被清空关闭时，用 0.0 兜底避免写入 REAL NOT NULL 列失败
                threshold = 0.0
            channels = {"telegram": "queued"} if settings.get("tg_enabled") else {}  # TG only, respect tg_enabled
            channels_json = json.dumps(channels)

            # 同事务更新 alert_state='recovered'（不改写 ok_sent）并落库 recover 记录
            def _write_recovery_tx():
                db_module.write_connection.execute("BEGIN IMMEDIATE")
                try:
                    AlertsRepository.update_alert_state_recovered(
                        symbol, kind, funding_time, now, rate, auto_commit=False
                    )
                    AlertsRepository.insert_alert(
                        symbol, rate, interval_hours, threshold, kind,
                        "recover", channels_json, funding_time, now,
                        auto_commit=False
                    )
                    db_module.write_connection.commit()
                except Exception as tx_error:
                    db_module.write_connection.rollback()
                    logger.error(f"Recovery transaction failed for {symbol} {kind}: {tx_error}")
                    raise

            await db_module.execute_write(_write_recovery_tx)
            self.last_recovery_ts.pop(counter_key, None)
            
            # Queue TG notification only if Telegram is enabled
            if channels:
                await self.notifier_queue.put({
                    "type": "recovery",
                    "symbol": symbol,
                    "rate": rate,
                    "kind": kind,
                    "threshold": threshold,
                    "interval_hours": interval_hours,
                    "funding_time": funding_time,
                    "alert_type": "recover",
                    "channels": channels,
                    "created_at": now
                })
            
            # Broadcast to frontend
            await broadcaster.broadcast("alert", {
                "symbol": symbol,
                "rate": rate,
                "alert_type": "recover",
                "interval_hours": interval_hours,
                "created_at": now,
                "channels": channels
            })
            
            # Reset counter
            self.recovery_counters[counter_key] = 0
            
            logger.info(f"Alert recovered: {symbol} {kind} (rate={rate:.4f}%)")
        
        except Exception as e:
            logger.error(f"Recovery handling error: {e}")
    
    async def stop(self):
        """Stop evaluator service"""
        self.running = False
        logger.info("Alert evaluator service stopped")


# Global singleton
evaluator_service = AlertEvaluatorService()
