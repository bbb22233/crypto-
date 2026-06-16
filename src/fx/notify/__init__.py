"""Discord 推送等高阶告警编排（与 ``fx.output.notify`` 的底层 Notifier 区别开）。"""

from .discord import (ALERT_ANOMALY_TOP, ALERT_BLOWOFF_UP, ALERT_CHAOS_NO_TRADE,
                       ALERT_EXHAUSTION_TOP, ALERT_PANIC_DOWN, AlertRouter,
                       format_alert_text, select_candidates)

__all__ = [
    "AlertRouter",
    "format_alert_text",
    "select_candidates",
    "ALERT_PANIC_DOWN",
    "ALERT_BLOWOFF_UP",
    "ALERT_CHAOS_NO_TRADE",
    "ALERT_ANOMALY_TOP",
    "ALERT_EXHAUSTION_TOP",
]
