from typing import Protocol, Dict, Any
from dataclasses import dataclass


@dataclass
class AlertMessage:
    """Alert message structure"""
    symbol: str
    rate: float
    interval_hours: int
    threshold: float
    kind: str  # neg | pos
    alert_type: str  # breach_neg | breach_pos | recover
    funding_time: int
    created_at: int


@dataclass
class SendResult:
    """Notification send result"""
    success: bool
    channel: str
    message: str = ""
    error: str = ""


class Notifier(Protocol):
    """Protocol for notification channels"""
    
    name: str
    
    async def send(self, msg: AlertMessage) -> SendResult:
        """Send alert notification"""
        ...
    
    async def test(self) -> SendResult:
        """Send test notification"""
        ...
