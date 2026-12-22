import httpx
import asyncio
import html
from typing import List
from loguru import logger
from app.services.notifier.base import AlertMessage, SendResult


class TelegramNotifier:
    """
    Telegram notification channel with rate limiting.
    Rate limit: 20 messages/minute/chat
    """
    
    name = "telegram"
    
    def __init__(self, bot_token: str, chat_id: str):
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.client = httpx.AsyncClient(timeout=10.0)
        self.rate_limiter = asyncio.Semaphore(20)  # 20 msg/min
        self.last_send_times: List[float] = []
    
    async def _rate_limit(self):
        """Rate limiting: 20 messages per minute"""
        import time
        
        now = time.time()
        # Remove timestamps older than 60 seconds
        self.last_send_times = [t for t in self.last_send_times if now - t < 60]
        
        if len(self.last_send_times) >= 20:
            # Wait until oldest message is 60s old
            oldest = self.last_send_times[0]
            wait_time = 60 - (now - oldest) + 1
            if wait_time > 0:
                logger.info(f"TG rate limit reached, waiting {wait_time:.1f}s")
                await asyncio.sleep(wait_time)
        
        self.last_send_times.append(now)
    
    async def _send_message(self, text: str) -> SendResult:
        """Send Telegram message with HTML parsing"""
        await self._rate_limit()
        
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        
        # Truncate if too long (Telegram limit 4096)
        if len(text) > 4096:
            text = text[:4090] + "..."
        
        try:
            response = await self.client.post(url, json={
                "chat_id": self.chat_id,
                "text": text,
                "parse_mode": "HTML"
            })
            
            response.raise_for_status()
            return SendResult(success=True, channel=self.name)
        
        except httpx.HTTPStatusError as e:
            logger.error(f"TG send failed: {e.response.status_code} {e.response.text}")
            return SendResult(success=False, channel=self.name, 
                            error=f"HTTP {e.response.status_code}")
        
        except Exception as e:
            logger.error(f"TG send error: {e}")
            return SendResult(success=False, channel=self.name, error=str(e))
    
    async def send(self, msg: AlertMessage) -> SendResult:
        """Send alert notification"""
        # Escape HTML
        symbol_esc = html.escape(msg.symbol)
        
        # Format message based on alert type
        if msg.alert_type in ("price_pump", "price_dump"):
            is_pump = msg.alert_type == "price_pump"
            emoji = "🚀" if is_pump else "🔻"
            label = "价格暴涨异动" if is_pump else "价格暴跌异动"
            sign = "+" if msg.rate > 0 else ""
            win_text = msg.window_label or ("今日(08:00)" if msg.window_minutes <= 0 else f"{msg.window_minutes}分钟")
            text = (
                f"{emoji} <b>{label}</b>\n\n"
                f"交易对: <code>{symbol_esc}</code>\n"
                f"{win_text}涨跌幅: <b>{sign}{msg.rate:.2f}%</b>\n"
                f"触发阈值: {msg.threshold:+.2f}%\n"
                f"价格变化: {msg.base_price:g} → <b>{msg.current_price:g}</b> USDT"
            )
        elif msg.alert_type in ["breach_neg", "breach_pos"]:
            direction = "负" if msg.kind == "neg" else "正"
            emoji = "🔴" if msg.kind == "neg" else "🟢"
            
            text = (
                f"{emoji} <b>资金费率告警</b>\n\n"
                f"交易对: <code>{symbol_esc}</code>\n"
                f"当前费率: <b>{msg.rate:.4f}%</b>\n"
                f"阈值: {msg.threshold:.4f}%\n"
                f"周期: {msg.interval_hours}小时\n"
                f"方向: {direction}费率越限"
            )
        
        else:  # recover
            text = (
                f"✅ <b>费率已恢复</b>\n\n"
                f"交易对: <code>{symbol_esc}</code>\n"
                f"当前费率: <b>{msg.rate:.4f}%</b>\n"
                f"周期: {msg.interval_hours}小时"
            )
        
        return await self._send_message(text)
    
    async def send_html(self, text: str) -> SendResult:
        """Send a pre-formatted HTML message directly (e.g. limit order fill notice)."""
        return await self._send_message(text)

    async def test(self) -> SendResult:
        """Send test message"""
        text = "✅ Telegram 通知测试成功\n币安合约监控"
        return await self._send_message(text)
    
    async def close(self):
        """Close HTTP client"""
        await self.client.aclose()
