from typing import Protocol, Dict, Any
from dataclasses import dataclass


@dataclass
class AlertMessage:
    """Alert message structure"""
    symbol: str
    rate: float
    interval_hours: int
    threshold: float
    kind: str  # neg | pos | up | down
    alert_type: str  # breach_neg | breach_pos | recover | price_pump | price_dump
    funding_time: int
    created_at: int
    window_minutes: int = 0
    window_label: str = ""
    rule_key: str = ""
    base_price: float = 0.0
    current_price: float = 0.0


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
