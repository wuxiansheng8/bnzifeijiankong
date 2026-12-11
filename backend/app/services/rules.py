import json
from typing import Any, Dict, Optional, Tuple
from loguru import logger

# 默认按结算周期配置的告警开关与阈值（单位：%）：
# 8 小时：开，负阈值 -2.0%，正阈值关闭
# 4 小时：开，负阈值 -1.0%，正阈值关闭
# 1 小时：关，负阈值 -0.25%，正阈值关闭
DEFAULT_INTERVAL_THRESHOLDS: Dict[str, Dict[str, Any]] = {
    "8": {"enabled": True, "neg": -2.0, "pos": None},
    "4": {"enabled": True, "neg": -1.0, "pos": None},
    "1": {"enabled": False, "neg": -0.25, "pos": None},
}


def normalize_interval_thresholds(
    raw: Any,
    fallback_neg: float = -2.0,
    fallback_pos: Optional[float] = None,
) -> Dict[str, Dict[str, Any]]:
    """
    Parse and normalize per-interval threshold config from DB JSON string or dict.
    Always returns complete keys '8', '4', '1'.
    """
    parsed: Dict[str, Any] = {}
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                parsed = loaded
        except Exception as e:
            logger.warning(f"Invalid interval_thresholds JSON, using defaults: {e}")
    elif isinstance(raw, dict):
        parsed = raw

    result: Dict[str, Dict[str, Any]] = {}
    for key, default_cfg in DEFAULT_INTERVAL_THRESHOLDS.items():
        item = parsed.get(key) if isinstance(parsed.get(key), dict) else None
        if item is not None:
            enabled = bool(item.get("enabled", default_cfg["enabled"]))
            neg_val = item.get("neg", default_cfg["neg"])
            pos_val = item.get("pos", default_cfg["pos"])
            result[key] = {
                "enabled": enabled,
                "neg": float(neg_val) if neg_val is not None else None,
                "pos": float(pos_val) if pos_val is not None else None,
            }
        else:
            # 8h 未配置时继承老字段 neg_threshold/pos_threshold；4h/1h 使用预设默认值
            if key == "8":
                result[key] = {
                    "enabled": True,
                    "neg": float(fallback_neg) if fallback_neg is not None else None,
                    "pos": float(fallback_pos) if fallback_pos is not None else None,
                }
            else:
                result[key] = dict(default_cfg)
    return result


def sc(x: float) -> int:
    """
    Scale to fixed-point integer for comparison.
    Converts percentage to 0.01% precision (10000 scale).
    Example: -2.0 → -20000
    """
    return round(x * 10000)


def check_breach(rate: float, neg_threshold: Optional[float], 
                pos_threshold: Optional[float]) -> Optional[str]:
    """
    Check if rate breaches thresholds.
    Returns 'neg' or 'pos' if breached, None otherwise.
    """
    if neg_threshold is not None and sc(rate) <= sc(neg_threshold):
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

        raw_it = settings.get("interval_thresholds")
        self.interval_thresholds: Optional[Dict[str, Dict[str, Any]]] = (
            normalize_interval_thresholds(raw_it, self.neg_threshold, self.pos_threshold)
            if raw_it is not None
            else None
        )
        
        self.dnd_enabled = bool(settings.get("dnd_enabled", 0))
        self.dnd_start = settings.get("dnd_start", "00:00")
        self.dnd_end = settings.get("dnd_end", "08:00")

    def get_interval_rule(self, interval_hours: Optional[int] = None) -> Tuple[bool, Optional[float], Optional[float]]:
        """
        Return (enabled, neg_threshold, pos_threshold) for the given interval_hours.
        Falls back to legacy global neg_threshold/pos_threshold when interval_thresholds is unset.
        """
        if self.interval_thresholds is not None and interval_hours is not None:
            key = str(interval_hours)
            cfg = self.interval_thresholds.get(key) or self.interval_thresholds.get("8")
            if cfg is not None:
                return bool(cfg.get("enabled", True)), cfg.get("neg"), cfg.get("pos")
        return True, self.neg_threshold, self.pos_threshold

    def get_threshold(self, kind: str, interval_hours: Optional[int] = None) -> Optional[float]:
        """Return active threshold for (kind, interval_hours)."""
        _, neg_t, pos_t = self.get_interval_rule(interval_hours)
        return neg_t if kind == "neg" else pos_t
    
    def evaluate_breach(self, rate: float, interval_hours: Optional[int] = None) -> Tuple[bool, Optional[str], bool]:
        """
        Evaluate if rate breaches threshold for the given settlement interval.
        
        Returns:
            (is_breach, kind, is_dnd)
            - is_breach: True if threshold breached and interval enabled
            - kind: 'neg' or 'pos' if breached
            - is_dnd: True if currently in DND period
        """
        enabled, neg_t, pos_t = self.get_interval_rule(interval_hours)
        if not enabled:
            return False, None, False

        kind = check_breach(rate, neg_t, pos_t)
        is_breach = kind is not None
        is_dnd = is_dnd_active(self.dnd_enabled, self.dnd_start, self.dnd_end)
        
        return is_breach, kind, is_dnd
    
    def evaluate_recovery(self, rate: float, kind: str, interval_hours: Optional[int] = None) -> bool:
        """
        Evaluate if rate has recovered from breach.
        
        Args:
            rate: Current rate
            kind: 'neg' or 'pos' (breach type)
            interval_hours: Settlement interval (1, 4, or 8)
        
        Returns:
            True if recovered
        """
        threshold = self.get_threshold(kind, interval_hours)
        if threshold is None:
            return False
        
        return check_recovery(rate, threshold, self.recovery_ratio, kind)
