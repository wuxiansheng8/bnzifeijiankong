from typing import Dict, Optional, Tuple
from loguru import logger


def sc(x: float) -> int:
    """
    Scale to fixed-point integer for comparison.
    Converts percentage to 0.01% precision (10000 scale).
    Example: -2.0 → -20000
    """
    return round(x * 10000)


def check_breach(rate: float, neg_threshold: float, 
                pos_threshold: Optional[float]) -> Optional[str]:
    """
    Check if rate breaches thresholds.
    Returns 'neg' or 'pos' if breached, None otherwise.
    """
    if sc(rate) <= sc(neg_threshold):
        return "neg"
    
    if pos_threshold is not None and sc(rate) >= sc(pos_threshold):
        return "pos"
    
    return None


def check_recovery(rate: float, threshold: float, 
                  recovery_ratio: float, kind: str) -> bool:
    """
    Check if rate has recovered from breach.
    Recovery threshold = threshold * recovery_ratio (default 0.75)
    
    For negative breach: rate >= neg_threshold * 0.75
    For positive breach: rate <= pos_threshold * 0.75
    """
    recovery_threshold = threshold * recovery_ratio
    
    if kind == "neg":
        return sc(rate) >= sc(recovery_threshold)
    else:  # pos
        return sc(rate) <= sc(recovery_threshold)


def is_dnd_active(dnd_enabled: bool, dnd_start: str, dnd_end: str,
                 tz_name: str = "Asia/Shanghai") -> bool:
    """
    Check if current time is within DND (Do Not Disturb) period.
    Uses Asia/Shanghai timezone for DND calculation.
    
    Args:
        dnd_enabled: Whether DND is enabled
        dnd_start: Start time in HH:MM format
        dnd_end: End time in HH:MM format
        tz_name: Timezone name (default Asia/Shanghai)
    
    Returns:
        True if currently in DND period
    """
    if not dnd_enabled:
        return False
    
    try:
        from datetime import datetime
        import zoneinfo
        
        # Get current time in specified timezone
        tz = zoneinfo.ZoneInfo(tz_name)
        now = datetime.now(tz)
        current_minutes = now.hour * 60 + now.minute
        
        # Parse start and end times
        start_hour, start_min = map(int, dnd_start.split(":"))
        end_hour, end_min = map(int, dnd_end.split(":"))
        
        start_minutes = start_hour * 60 + start_min
        end_minutes = end_hour * 60 + end_min
        
        # Check if in DND period (handle cross-midnight)
        if start_minutes < end_minutes:
            # Same day: 09:00 - 18:00
            return start_minutes <= current_minutes < end_minutes
        else:
            # Cross midnight: 23:00 - 08:00
            return current_minutes >= start_minutes or current_minutes < end_minutes
    
    except Exception as e:
        logger.error(f"DND check error: {e}")
        return False


class AlertEvaluator:
    """
    Pure function alert engine for rule evaluation.
    Stateless and unit-testable.
    """
    
    def __init__(self, settings: dict):
        """
        Initialize with settings dict containing:
        - neg_threshold, pos_threshold, recovery_ratio
        - dnd_enabled, dnd_start, dnd_end
        """
        self.neg_threshold = settings.get("neg_threshold", -2.0)
        self.pos_threshold = settings.get("pos_threshold")
        self.recovery_ratio = settings.get("recovery_ratio", 0.75)
        
        self.dnd_enabled = bool(settings.get("dnd_enabled", 0))
        self.dnd_start = settings.get("dnd_start", "00:00")
        self.dnd_end = settings.get("dnd_end", "08:00")
    
    def evaluate_breach(self, rate: float) -> Tuple[bool, Optional[str], bool]:
        """
        Evaluate if rate breaches threshold.
        
        Returns:
            (is_breach, kind, is_dnd)
            - is_breach: True if threshold breached
            - kind: 'neg' or 'pos' if breached
            - is_dnd: True if currently in DND period
        """
        kind = check_breach(rate, self.neg_threshold, self.pos_threshold)
        is_breach = kind is not None
        is_dnd = is_dnd_active(self.dnd_enabled, self.dnd_start, self.dnd_end)
        
        return is_breach, kind, is_dnd
    
    def evaluate_recovery(self, rate: float, kind: str) -> bool:
        """
        Evaluate if rate has recovered from breach.
        
        Args:
            rate: Current rate
            kind: 'neg' or 'pos' (breach type)
        
        Returns:
            True if recovered
        """
        if kind == "neg":
            threshold = self.neg_threshold
        elif kind == "pos":
            threshold = self.pos_threshold
            if threshold is None:
                return False
        else:
            return False
        
        return check_recovery(rate, threshold, self.recovery_ratio, kind)
