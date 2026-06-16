"""Market Boards V1 —— 市场观察榜（UNVALIDATED）。

定位：**情报榜，不是交易信号。** 仅用于快速看市场异常 / 偏离 / 蓄势分布，
不告诉买卖。等 30 天 outcome 验证累计够，才能升级成 VALIDATED 榜并接入推送。

5 个 Top 20 榜：
- anomaly_board     按 anomaly_score 降序；排除 INSUFFICIENT + NORMAL_ROTATION
- impulse_board     按 impulse_score 降序；排除 INSUFFICIENT
- mad_board         按 mad_score 降序；排除 INSUFFICIENT（NORMAL_ROTATION 可入）
- exhaustion_board  按 max(up_exhaustion, down_exhaustion) 降序；排除 INSUFFICIENT
- compression_board 按 compression_score 降序；排除 INSUFFICIENT
"""

from __future__ import annotations

import json
from typing import Callable, Dict, List, Optional, Set

from .quality import BLOCKED_FROM_BOARDS
from .types import FinalState

DEFAULT_TOP_N = 20

BOARD_NAMES = (
    "anomaly_board",
    "impulse_board",
    "mad_board",
    "exhaustion_board",
    "compression_board",
)

BOARD_LABELS = {
    "anomaly_board": "异常榜 / Anomaly",
    "impulse_board": "冲击榜 / Impulse",
    "mad_board": "MAD 榜 / Deviation",
    "exhaustion_board": "衰竭榜 / Exhaustion",
    "compression_board": "压缩榜 / Compression",
}

# 全部榜单一律排除 INSUFFICIENT_DATA（资料状态，不参与市场观察）
_EXCLUDED_GLOBAL: Set[str] = {FinalState.INSUFFICIENT_DATA}
# 异常榜额外排除 NORMAL_ROTATION：正常轮动不算异常
_EXCLUDED_ANOMALY: Set[str] = _EXCLUDED_GLOBAL | {FinalState.NORMAL_ROTATION}


def _safe_json(s) -> dict:
    """容忍 None / 已解析 dict / JSON string；非法 JSON 退化为 {}。"""
    if s is None:
        return {}
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s)
    except Exception:
        return {}


def _row_for(snapshot: dict, score: float,
             direction: Optional[str] = None,
             watchlist_entry: Optional[dict] = None,
             quality_entry: Optional[dict] = None) -> dict:
    """从 snapshot dict 构造一行 board row。

    附 ``watchlist_status``（人工标注）与 ``data_quality_status``（数据质量）
    两个独立 chip 供看板展示。
    """
    ps = _safe_json(snapshot.get("period_states_json"))
    ss = _safe_json(snapshot.get("symbol_state_json"))
    p4h = ps.get("4h") or {}
    row = {
        "symbol": snapshot.get("symbol"),
        "price": snapshot.get("price"),
        "final_state": snapshot.get("final_state"),
        "move_4h": p4h.get("move_state"),
        "location_4h": p4h.get("location_state"),
        "energy_4h": p4h.get("energy_state"),
        "mad_state": ss.get("mad_state"),
        "funding_state": ss.get("funding_state"),
        "score": round(float(score), 1) if score is not None else None,
        "watchlist_status": (watchlist_entry or {}).get("status"),
        "data_quality_status": (quality_entry or {}).get("status"),
    }
    if direction is not None:
        row["direction"] = direction
    return row


def _build_single(snapshots: List[dict],
                   score_fn: Callable[[dict], Optional[float]],
                   excluded_states: Set[str],
                   top_n: int,
                   direction_fn: Optional[Callable[[dict], Optional[str]]] = None,
                   watchlist_map: Optional[Dict[str, dict]] = None,
                   quality_map: Optional[Dict[str, dict]] = None,
                   ) -> List[dict]:
    rows = []
    watchlist_map = watchlist_map or {}
    quality_map = quality_map or {}
    for s in snapshots:
        if s.get("final_state") in excluded_states:
            continue
        sym = s.get("symbol")
        # 数据质量阻塞：STALE / QUARANTINED / RANK_INCOMPLETE 不进任何榜单
        q = quality_map.get(sym)
        if q and q.get("status") in BLOCKED_FROM_BOARDS:
            continue
        score = score_fn(s)
        if score is None or score <= 0:
            continue
        direction = direction_fn(s) if direction_fn else None
        watch = watchlist_map.get(sym)
        rows.append(_row_for(s, score, direction=direction,
                              watchlist_entry=watch,
                              quality_entry=q))
    rows.sort(key=lambda r: (r.get("score") or 0.0), reverse=True)
    return rows[:top_n]


def _exhaustion_score(s: dict) -> Optional[float]:
    up = s.get("up_exhaustion_score")
    dn = s.get("down_exhaustion_score")
    if up is None and dn is None:
        return None
    return max(up or 0.0, dn or 0.0)


def _exhaustion_direction(s: dict) -> Optional[str]:
    """衰竭榜：标注方向（up/down）让看板能区分多空两侧。"""
    up = s.get("up_exhaustion_score") or 0.0
    dn = s.get("down_exhaustion_score") or 0.0
    if up == 0.0 and dn == 0.0:
        return None
    return "up" if up >= dn else "down"


def build_boards(snapshots: List[dict], top_n: int = DEFAULT_TOP_N,
                  watchlist_map: Optional[Dict[str, dict]] = None,
                  quality_map: Optional[Dict[str, dict]] = None) -> Dict[str, list]:
    """从最新一轮 scan_snapshot 行构造 5 个榜单。

    ``watchlist_map``: 若传入，每行附 ``watchlist_status``。
    ``quality_map``: 若传入，STALE/QUARANTINED/RANK_INCOMPLETE 一律不上榜；
        WARMING_UP / FUNDING_INCOMPLETE 可上榜但带 ``data_quality_status`` chip。
    """
    snapshots = list(snapshots) if snapshots else []
    common = dict(watchlist_map=watchlist_map, quality_map=quality_map)
    return {
        "anomaly_board": _build_single(
            snapshots, lambda s: s.get("anomaly_score"), _EXCLUDED_ANOMALY, top_n,
            **common),
        "impulse_board": _build_single(
            snapshots, lambda s: s.get("impulse_score"), _EXCLUDED_GLOBAL, top_n,
            **common),
        "mad_board": _build_single(
            snapshots, lambda s: s.get("mad_score"), _EXCLUDED_GLOBAL, top_n,
            **common),
        "exhaustion_board": _build_single(
            snapshots, _exhaustion_score, _EXCLUDED_GLOBAL, top_n,
            direction_fn=_exhaustion_direction, **common),
        "compression_board": _build_single(
            snapshots, lambda s: s.get("compression_score"), _EXCLUDED_GLOBAL, top_n,
            **common),
    }
