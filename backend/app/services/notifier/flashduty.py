import httpx
import asyncio
from loguru import logger
from app.services.notifier.base import AlertMessage, SendResult


class FlashDutyNotifier:
    """
    FlashDuty notification channel for phone alerts.
    Sends Critical on breach, Ok after 20s delay (atomic CAS).
    """
    
    name = "flashduty"
    
    API_URL = "https://api.flashcat.cloud/event/push/alert/standard"
    
    def __init__(self, integration_key: str):
        self.integration_key = integration_key
        self.client = httpx.AsyncClient(timeout=10.0)
    
    def _get_alert_key(self, symbol: str, kind: str, funding_time: int) -> str:
        """Generate stable alert_key for FlashDuty deduplication"""
        return f"bnzf:{symbol}:{kind}:{funding_time}"
    
    async def _send_event(self, event_status: str, alert_key: str,
                         title: str, description: str, 
                         labels: dict = None) -> SendResult:
        """
        Send FlashDuty event.
        
        Args:
            event_status: Critical | Info | Ok
            alert_key: Stable deduplication key
            title: Alert title
            description: Alert description
            labels: Additional labels
        """
        url = f"{self.API_URL}?integration_key={self.integration_key}"
        
        payload = {
            "event_status": event_status,
            "alert_key": alert_key,
            "title_rule": "by_alert_key",
            "title": title,
            "description": description,
            "labels": labels or {}
        }
        
        try:
            response = await self.client.post(url, json=payload)
            
            if response.status_code == 429:
                logger.warning("FlashDuty rate limited (429)")
                return SendResult(success=False, channel=self.name, 
                                error="rate_limited")
            
            if response.status_code in [400, 401, 403]:
                # Configuration error, don't retry
                logger.error(f"FlashDuty config error: {response.status_code}")
                return SendResult(success=False, channel=self.name,
                                error=f"config_error:{response.status_code}")
            
            response.raise_for_status()
            return SendResult(success=True, channel=self.name)
        
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500:
                # Server error, retryable
                logger.error(f"FlashDuty server error: {e.response.status_code}")
                return SendResult(success=False, channel=self.name,
                                error="server_error")
            
            logger.error(f"FlashDuty send failed: {e.response.status_code}")
            return SendResult(success=False, channel=self.name,
                            error=f"http_{e.response.status_code}")
        
        except Exception as e:
            logger.error(f"FlashDuty send error: {e}")
            return SendResult(success=False, channel=self.name, error=str(e))
    
    async def send(self, msg: AlertMessage) -> SendResult:
        """Send alert notification (Critical only, not Ok)"""
        alert_key = self._get_alert_key(msg.symbol, msg.kind, msg.funding_time)
        
        direction = "负" if msg.kind == "neg" else "正"
        
        title = f"{msg.symbol} {direction}费率越限"
        description = (
            f"交易对: {msg.symbol}\n"
            f"当前费率: {msg.rate:.4f}%\n"
            f"阈值: {msg.threshold:.4f}%\n"
            f"周期: {msg.interval_hours}小时"
        )
        
        labels = {
            "symbol": msg.symbol,
            "interval": str(msg.interval_hours),
            "kind": msg.kind
        }
        
        return await self._send_event("Critical", alert_key, title, 
                                     description, labels)
    
    async def send_ok(self, symbol: str, kind: str, funding_time: int) -> SendResult:
        """
        Send Ok event to close alert (20s delay mechanism).
        This is the ONLY way to send Ok to FlashDuty.
        """
        alert_key = self._get_alert_key(symbol, kind, funding_time)
        
        title = f"{symbol} 告警已关闭"
        description = f"费率监控: {symbol} 告警已自动关闭 (20秒延迟)"
        
        return await self._send_event("Ok", alert_key, title, description)
    
    async def test(self) -> SendResult:
        """Send test Info event"""
        import time
        alert_key = f"bnzf:test:{int(time.time())}"
        
        title = "FlashDuty 测试"
        description = "币安合约资金费率监控系统 - 测试通知"
        
        return await self._send_event("Info", alert_key, title, description)
    
    async def close(self):
        """Close HTTP client"""
        await self.client.aclose()
