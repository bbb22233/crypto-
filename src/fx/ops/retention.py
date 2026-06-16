"""数据保留策略（按表分别 TTL，watchlist 永不删除）。

默认：
- ``scan_snapshot``  保留 90 天
- ``state_outcome``  保留 180 天
- ``system_event``   保留 30 天
- ``alert_log``      保留 30 天
- ``alert_send_log`` 不主动清理（只是冷却 key，记录极少）
- ``symbol_watchlist`` 永久保留 —— 人工标注不能被自动清理

调用 ``cleanup(store)`` 即可；返回每表删除条数。
"""

from __future__ import annotations

import time
from typing import Dict, Optional

DEFAULT_SNAPSHOT_DAYS = 90
DEFAULT_OUTCOME_DAYS = 180
DEFAULT_EVENT_DAYS = 30
DEFAULT_ALERT_LOG_DAYS = 30

_DAY_MS = 86_400_000


def cleanup(store,
            snapshot_days: Optional[int] = None,
            outcome_days: Optional[int] = None,
            event_days: Optional[int] = None,
            alert_log_days: Optional[int] = None,
            now_ms: Optional[int] = None) -> Dict[str, int]:
    """清理超过 TTL 的旧行；返回 ``{table: 删除行数}``。

    ``symbol_watchlist`` 不参与（人工标注永久保留）。
    """
    snap_d = snapshot_days if snapshot_days is not None else DEFAULT_SNAPSHOT_DAYS
    out_d = outcome_days if outcome_days is not None else DEFAULT_OUTCOME_DAYS
    evt_d = event_days if event_days is not None else DEFAULT_EVENT_DAYS
    al_d = alert_log_days if alert_log_days is not None else DEFAULT_ALERT_LOG_DAYS
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)

    stats = {
        "scan_snapshot": store.delete_old_rows(
            "scan_snapshot", "timestamp", now_ms - snap_d * _DAY_MS),
        "state_outcome": store.delete_old_rows(
            "state_outcome", "snapshot_ts", now_ms - out_d * _DAY_MS),
        "system_event": store.delete_old_rows(
            "system_event", "created_at", now_ms - evt_d * _DAY_MS),
        "alert_log": store.delete_old_rows(
            "alert_log", "created_at", now_ms - al_d * _DAY_MS),
    }
    return stats
