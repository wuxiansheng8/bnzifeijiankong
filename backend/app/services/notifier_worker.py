import asyncio
import time
import json
from typing import Dict
from loguru import logger

from app.db import get_read_conn, execute_write
from app.config import load_settings
from app.security import AESCipher
from app.services.notifier.telegram import TelegramNotifier
from app.services.notifier.flashduty import FlashDutyNotifier
from app.repository.settings_repo import SettingsRepository
from app.repository.alerts_repo import AlertsRepository


config = load_settings()


class NotifierWorkerService:
    """
    Notifier worker service:
    - Consume notification queue
    - Dispatch to TG/FD channels
    - Handle 20s delay Ok scheduling for FlashDuty
    - Startup scan for pending Ok messages
    """
    
    def __init__(self, queue: asyncio.Queue):
        self.queue = queue
        self.running = False
        self.cipher = AESCipher(config.MASTER_KEY_PATH)
        self.ok_tasks: Dict[str, asyncio.Task] = {}  # Track scheduled Ok tasks
    
    async def startup_scan(self):
        """
        Startup scan: find alerts that need Ok to be sent.
        Scan last 24 hours for ok_sent=0 AND status='breached' alerts.
        Only send Ok if Critical was actually sent (not muted_dnd).
        """
        logger.info("Running startup FlashDuty Ok scan...")
        
        try:
            with get_read_conn(config.DB_PATH) as conn:
                # Get pending Ok from last 24 hours with status='breached'
                pending = AlertsRepository.get_pending_ok(conn, minutes_ago=1440)
            
            if not pending:
                logger.info("No pending Ok messages found")
                return
            
            logger.info(f"Found {len(pending)} pending Ok candidates")
            
            # Check each one: only send if actually sent Critical (not muted_dnd)
            with get_read_conn(config.DB_PATH) as conn:
                for alert_state in pending:
                    if alert_state["status"] != "breached":
                        continue  # Only send Ok for breached alerts
                    
                    # Check if Critical was actually sent (query alerts table)
                    cursor = conn.execute("""
                        SELECT channels FROM alerts
                        WHERE symbol = ? AND kind = ? AND funding_time = ?
                          AND alert_type LIKE 'breach_%'
                        ORDER BY created_at DESC LIMIT 1
                    """, (alert_state["symbol"], alert_state["kind"], alert_state["funding_time"]))
                    
                    row = cursor.fetchone()
                    if row:
                        import json
                        channels = json.loads(row[0])
                        fd_status = channels.get("flashduty", "")
                        
                        # Only send Ok if Critical was sent (not muted_dnd)
                        if fd_status not in ["muted_dnd", ""]:
                            await self.send_flashduty_ok(
                                alert_state["symbol"],
                                alert_state["kind"],
                                alert_state["funding_time"]
                            )
        
        except Exception as e:
            logger.error(f"Startup Ok scan error: {e}")
    
    async def run(self):
        """Main notifier worker loop"""
        self.running = True
        logger.info("Notifier worker service started")
        
        # Run startup scan
        await self.startup_scan()
        
        while self.running:
            try:
                # Get message from queue with timeout
                try:
                    message = await asyncio.wait_for(self.queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    continue
                
                await self.process_message(message)
                self.queue.task_done()
            
            except Exception as e:
                logger.error(f"Notifier worker error: {e}")
    
    async def process_message(self, message: dict):
        """Process notification message"""
        try:
            msg_type = message.get("type")
            channels = message.get("channels", {})
            
            # Build alert message
            from app.services.notifier.base import AlertMessage
            
            alert_msg = AlertMessage(
                symbol=message["symbol"],
                rate=message["rate"],
                interval_hours=message.get("interval_hours", 0),
                threshold=message["threshold"],
                kind=message["kind"],
                alert_type=message["alert_type"],
                funding_time=message.get("funding_time", 0),
                created_at=message["created_at"],
                window_minutes=message.get("window_minutes", 0),
                window_label=message.get("window_label", ""),
                rule_key=message.get("rule_key", ""),
                base_price=message.get("base_price", 0.0),
                current_price=message.get("current_price", 0.0),
            )
            
            # Send to Telegram if queued
            if channels.get("telegram") == "queued":
                await self.send_telegram(alert_msg)
            
            # Send to FlashDuty if queued (breach or price anomaly)
            if channels.get("flashduty") == "queued" and msg_type in ("breach", "price_anomaly"):
                result = await self.send_flashduty(alert_msg)
                
                # Schedule 20s Ok task if Critical sent successfully
                if result:
                    if msg_type == "price_anomaly":
                        self.schedule_price_ok_task(
                            message["symbol"],
                            message["kind"],
                            message["created_at"],
                            rule_key=message.get("rule_key", ""),
                        )
                    else:
                        self.schedule_ok_task(
                            message["symbol"],
                            message["kind"],
                            message["funding_time"]
                        )
        
        except Exception as e:
            logger.error(f"Message processing error: {e}")
    
    async def send_telegram(self, alert_msg):
        """Send Telegram notification"""
        try:
            with get_read_conn(config.DB_PATH) as conn:
                settings = SettingsRepository.get(conn)
            
            if not settings or not settings.get("tg_bot_token_enc"):
                logger.warning("Telegram not configured")
                return False
            
            token = self.cipher.decrypt(settings["tg_bot_token_enc"], settings["tg_bot_token_nonce"])
            chat_id = settings.get("tg_chat_id")
            
            if not chat_id:
                logger.warning("Telegram chat_id not configured")
                return False
            
            notifier = TelegramNotifier(token, chat_id)
            try:
                result = await notifier.send(alert_msg)
            finally:
                await notifier.close()
            
            if result.success:
                logger.info(f"Telegram sent: {alert_msg.symbol} {alert_msg.alert_type}")
                return True
            else:
                logger.error(f"Telegram failed: {result.error}")
                return False
        
        except Exception as e:
            logger.error(f"Telegram send error: {e}")
            return False
    
    async def send_flashduty(self, alert_msg):
        """Send FlashDuty Critical notification"""
        try:
            with get_read_conn(config.DB_PATH) as conn:
                settings = SettingsRepository.get(conn)
            
            if not settings or not settings.get("flashduty_key_enc"):
                logger.warning("FlashDuty not configured")
                return False
            
            key = self.cipher.decrypt(settings["flashduty_key_enc"], settings["flashduty_key_nonce"])
            
            notifier = FlashDutyNotifier(key)
            try:
                result = await notifier.send(alert_msg)
            finally:
                await notifier.close()
            
            if result.success:
                logger.info(f"FlashDuty sent: {alert_msg.symbol} {alert_msg.alert_type}")
                return True
            else:
                logger.error(f"FlashDuty failed: {result.error}")
                return False
        
        except Exception as e:
            logger.error(f"FlashDuty send error: {e}")
            return False
    
    def schedule_ok_task(self, symbol: str, kind: str, funding_time: int):
        """Schedule 20s delay Ok task for FlashDuty"""
        task_key = f"{symbol}:{kind}:{funding_time}"
        
        # Cancel existing task if any
        if task_key in self.ok_tasks:
            self.ok_tasks[task_key].cancel()
        
        # Get delay from settings (default 20s)
        with get_read_conn(config.DB_PATH) as conn:
            settings = SettingsRepository.get(conn)
            delay = settings.get("fd_ok_delay_sec", 20) if settings else 20
        
        # Schedule new task
        task = asyncio.create_task(
            self.delayed_ok_task(symbol, kind, funding_time, delay)
        )
        self.ok_tasks[task_key] = task
        
        logger.info(f"Scheduled FlashDuty Ok in {delay}s for {symbol} {kind}")
    
    async def delayed_ok_task(self, symbol: str, kind: str, funding_time: int, delay: int):
        """Delayed task to send FlashDuty Ok"""
        try:
            await asyncio.sleep(delay)
            await self.send_flashduty_ok(symbol, kind, funding_time)
        
        except asyncio.CancelledError:
            logger.debug(f"Ok task cancelled: {symbol} {kind}")
        
        except Exception as e:
            logger.error(f"Delayed Ok task error: {e}")
    
    async def send_flashduty_ok(self, symbol: str, kind: str, funding_time: int):
        """
        Send FlashDuty Ok with atomic CAS.
        Mark ok_sent ONLY after successful send (prevent long-lit lamps).
        """
        try:
            # First check if we should send (CAS check without marking yet)
            with get_read_conn(config.DB_PATH) as conn:
                cursor = conn.execute("""
                    SELECT ok_sent FROM alert_state
                    WHERE symbol = ? AND kind = ? AND funding_time = ?
                """, (symbol, kind, funding_time))
                row = cursor.fetchone()
            
            if not row or row[0] == 1:
                logger.debug(f"Ok already sent for {symbol} {kind}, skipping")
                return
            
            # Attempt to send Ok
            with get_read_conn(config.DB_PATH) as conn:
                settings = SettingsRepository.get(conn)
            
            if not settings or not settings.get("flashduty_key_enc"):
                logger.warning("FlashDuty not configured for Ok")
                return
            
            key = self.cipher.decrypt(settings["flashduty_key_enc"], settings["flashduty_key_nonce"])
            
            notifier = FlashDutyNotifier(key)
            try:
                result = await notifier.send_ok(symbol, kind, funding_time)
            finally:
                await notifier.close()
            
            if result.success:
                # Only mark ok_sent after successful send (via serial write queue)
                updated = await execute_write(AlertsRepository.mark_ok_sent, symbol, kind, funding_time)
                if updated:
                    logger.info(f"FlashDuty Ok sent and marked: {symbol} {kind}")
                else:
                    logger.warning(f"Ok sent but CAS failed (race): {symbol} {kind}")
            else:
                logger.error(f"FlashDuty Ok failed: {result.error} - will retry on next restart")
        
        except Exception as e:
            logger.error(f"FlashDuty Ok send error: {e} - ok_sent remains 0 for retry")
    
    def schedule_price_ok_task(self, symbol: str, kind: str, created_at: int, rule_key: str = ""):
        """Schedule 20s delay Ok task for a price anomaly FlashDuty Critical alert."""
        task_key = f"price:{symbol}:{kind}:{rule_key}:{created_at}" if rule_key else f"price:{symbol}:{kind}:{created_at}"
        with get_read_conn(config.DB_PATH) as conn:
            settings = SettingsRepository.get(conn)
            delay = settings.get("fd_ok_delay_sec", 20) if settings else 20

        async def _delayed():
            try:
                await asyncio.sleep(delay)
                with get_read_conn(config.DB_PATH) as conn:
                    st = SettingsRepository.get(conn)
                if not st or not st.get("flashduty_key_enc"):
                    return
                key = self.cipher.decrypt(st["flashduty_key_enc"], st["flashduty_key_nonce"])
                notifier = FlashDutyNotifier(key)
                try:
                    await notifier.send_price_ok(symbol, kind, created_at, rule_key=rule_key)
                finally:
                    await notifier.close()
            except asyncio.CancelledError:
                pass
            except Exception as e:
                logger.error(f"Price FlashDuty Ok error: {e}")
            finally:
                self.ok_tasks.pop(task_key, None)

        prev_task = self.ok_tasks.pop(task_key, None)
        if prev_task and not prev_task.done():
            prev_task.cancel()
        self.ok_tasks[task_key] = asyncio.create_task(_delayed())

    async def stop(self):
        """Stop notifier worker"""
        self.running = False
        
        # Cancel all pending Ok tasks
        for task in self.ok_tasks.values():
            task.cancel()
        
        logger.info("Notifier worker service stopped")
