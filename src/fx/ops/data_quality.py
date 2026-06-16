"""数据质量检查（系统状态页 / 运维告警用）。

每个 check 都是纯函数，输入 dict，输出 ``{ok, ...诊断字段}``。
聚合入口 ``run_all_checks(store)`` 一次拉数据跑全部。
"""

from __future__ import annotations

import time
from typing import Dict, List, Optional

from ..states.numbers import is_missing_number


# 阈值（保守起手值；后续按观察调整）
SNAPSHOT_STALE_MINUTES = 90          # 一小时一轮 + 30 分钟容差
INSUFFICIENT_RATIO_WARN = 0.10       # 超过 10% 数据不足视为可疑
FUNDING_MISSING_RATIO_WARN = 0.30    # 30% 以上 funding 缺失
RANK_MISSING_RATIO_WARN = 0.05       # 5% 以上 rank 缺失


def check_snapshot_freshness(latest_scan_ts_ms: Optional[int],
                              now_ms: int,
                              max_age_minutes: int = SNAPSHOT_STALE_MINUTES) -> dict:
    if latest_scan_ts_ms is None:
        return {"ok": False, "reason": "从未扫描", "age_minutes": None,
                 "threshold_minutes": max_age_minutes}
    age_min = (now_ms - latest_scan_ts_ms) / 60_000
    return {
        "ok": age_min < max_age_minutes,
        "age_minutes": round(age_min, 1),
        "threshold_minutes": max_age_minutes,
    }


def check_insufficient_data_ratio(snapshots: List[dict],
                                    threshold: float = INSUFFICIENT_RATIO_WARN
                                    ) -> dict:
    """最近一轮 INSUFFICIENT_DATA 占比是否异常。"""
    total = len(snapshots)
    if total == 0:
        return {"ok": True, "count": 0, "ratio": 0.0, "total": 0,
                 "threshold": threshold}
    insufficient = sum(1 for s in snapshots
                        if s.get("final_state") == "INSUFFICIENT_DATA")
    ratio = insufficient / total
    return {
        "ok": ratio < threshold,
        "count": insufficient,
        "ratio": round(ratio, 3),
        "total": total,
        "threshold": threshold,
    }


def check_funding_missing(metrics: Dict[str, dict],
                           threshold: float = FUNDING_MISSING_RATIO_WARN) -> dict:
    """funding_rate 为 None 的比例。"""
    total = len(metrics)
    if total == 0:
        return {"ok": True, "count": 0, "ratio": 0.0, "total": 0,
                 "threshold": threshold}
    missing = sum(1 for m in metrics.values()
                   if is_missing_number(m.get("funding_rate")))
    ratio = missing / total
    return {
        "ok": ratio < threshold,
        "count": missing,
        "ratio": round(ratio, 3),
        "total": total,
        "threshold": threshold,
    }


def _has_rank_missing(metric: dict) -> bool:
    """该 symbol 是否存在任一周期的 rank 缺失（rank 缺失 = INSUFFICIENT_DATA 的常因）。"""
    for tf in ("1h", "4h", "1d"):
        p = (metric.get("periods") or {}).get(tf) or {}
        for k in ("change_pct_rank", "amp_pct_rank", "atr_pct_rank",
                   "bandwidth_pct_rank"):
            if is_missing_number(p.get(k)):
                return True
    if is_missing_number(metric.get("mad21_pct_rank")):
        return True
    return False


def check_rank_missing(metrics: Dict[str, dict],
                        threshold: float = RANK_MISSING_RATIO_WARN) -> dict:
    total = len(metrics)
    if total == 0:
        return {"ok": True, "count": 0, "ratio": 0.0, "total": 0,
                 "threshold": threshold}
    missing = sum(1 for m in metrics.values() if _has_rank_missing(m))
    ratio = missing / total
    return {
        "ok": ratio < threshold,
        "count": missing,
        "ratio": round(ratio, 3),
        "total": total,
        "threshold": threshold,
    }


def check_stale_klines(snapshots: List[dict], now_ms: int,
                        max_age_hours: int = 3) -> dict:
    """最新 snapshot 的 timestamp（即最近一轮扫描时刻）是否过旧。"""
    if not snapshots:
        return {"ok": False, "reason": "无 snapshot 数据",
                 "latest_ts_ms": None, "age_minutes": None}
    latest_ts = max(s.get("timestamp") or 0 for s in snapshots)
    if not latest_ts:
        return {"ok": False, "reason": "无 timestamp",
                 "latest_ts_ms": None, "age_minutes": None}
    age_min = (now_ms - latest_ts) / 60_000
    return {
        "ok": age_min < max_age_hours * 60,
        "latest_ts_ms": latest_ts,
        "age_minutes": round(age_min, 1),
        "threshold_minutes": max_age_hours * 60,
    }


def run_all_checks(store, now_ms: Optional[int] = None) -> dict:
    """从 store 拉数据 → 跑全部 check → 返回汇总 dict。

    顶层 ``ok`` 字段：所有子检查都 ok 才为 True，否则 False。
    """
    now_ms = now_ms or int(time.time() * 1000)
    latest = store.load_result() or {}
    snapshots = store.fetch_latest_snapshots()
    metrics = latest.get("metrics") or {}

    # 解析 as_of → ms
    latest_scan_ts_ms = None
    as_of = latest.get("as_of")
    if as_of:
        try:
            from datetime import datetime
            latest_scan_ts_ms = int(
                datetime.fromisoformat(as_of.replace("Z", "+00:00")).timestamp()
                * 1000)
        except Exception:
            latest_scan_ts_ms = None

    checks = {
        "snapshot_freshness": check_snapshot_freshness(latest_scan_ts_ms, now_ms),
        "stale_klines": check_stale_klines(snapshots, now_ms),
        "insufficient_data": check_insufficient_data_ratio(snapshots),
        "funding_missing": check_funding_missing(metrics),
        "rank_missing": check_rank_missing(metrics),
    }
    return {
        "ok": all(c.get("ok") for c in checks.values()),
        "checks": checks,
    }
