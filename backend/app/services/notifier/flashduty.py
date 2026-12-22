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
        if msg.alert_type in ("price_pump", "price_dump"):
            alert_key = (
                f"bnprice:{msg.symbol}:{msg.kind}:{msg.rule_key}:{msg.created_at}"
                if msg.rule_key
                else f"bnprice:{msg.symbol}:{msg.kind}:{msg.created_at}"
            )
            label = "暴涨" if msg.alert_type == "price_pump" else "暴跌"
            sign = "+" if msg.rate > 0 else ""
            win_text = msg.window_label or ("今日(08:00)" if msg.window_minutes <= 0 else f"{msg.window_minutes}分钟")
            title = f"{msg.symbol} {win_text}{label} {sign}{msg.rate:.2f}%"
            description = (
                f"交易对: {msg.symbol}\n"
                f"窗口: {win_text}\n"
                f"涨跌幅: {sign}{msg.rate:.2f}% (阈值 {msg.threshold:+.2f}%)\n"
                f"价格: {msg.base_price:g} -> {msg.current_price:g} USDT"
            )
            labels = {
                "symbol": msg.symbol,
                "window_minutes": str(msg.window_minutes),
                "rule_key": msg.rule_key or f"m{msg.window_minutes}",
                "kind": msg.kind,
            }
            return await self._send_event("Critical", alert_key, title, description, labels)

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
    
    async def send_price_ok(self, symbol: str, kind: str, created_at: int, rule_key: str = "") -> SendResult:
        """Send Ok event to close a price anomaly Critical alert after delay."""
        alert_key = (
            f"bnprice:{symbol}:{kind}:{rule_key}:{created_at}"
            if rule_key
            else f"bnprice:{symbol}:{kind}:{created_at}"
        )
        title = f"{symbol} 价格异动告警已关闭"
        description = f"价格监控: {symbol} 异动告警已自动关闭 (20秒延迟)"
        return await self._send_event("Ok", alert_key, title, description)

    async def test(self) -> SendResult:
        """Send test Info event"""
        import time
        alert_key = f"bnzf:test:{int(time.time())}"
        
        title = "FlashDuty 测试"
        description = "币安合约监控 - 测试通知"
        
        return await self._send_event("Info", alert_key, title, description)
    
    async def close(self):
        """Close HTTP client"""
        await self.client.aclose()
