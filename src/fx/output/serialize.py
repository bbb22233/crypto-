"""把 SymbolMetrics / ScanResult / CompositeState 转成可展示/可持久化的 dict。

看板、Discord、SQLite snapshot 都通过这层共享同一份 JSON 结构。
"""

from __future__ import annotations

import math
from dataclasses import asdict
from typing import Optional

from ..models import ScanResult, SymbolMetrics
from ..states import CompositeState, FINAL_STATE_ORDER


def _round(x: Optional[float], n: int = 4) -> Optional[float]:
    """安全四舍五入：None/NaN/inf → None（JSON 不接受 NaN/inf，前端按 — 显示）。"""
    if x is None:
        return None
    f = float(x)
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, n)


def symbol_summary(m: SymbolMetrics) -> dict:
    """单币的关键指标快照（用于 /symbol 与看板表格）。"""
    out = {
        "symbol": m.symbol,
        "exchange": m.exchange,
        "mad21_pct": _round(m.mad21_pct, 2),
        "mad72_pct": _round(m.mad72_pct, 2),
        "mad21_pct_rank": _round(m.mad21_pct_rank, 1),
        "funding_rate": _round(m.funding_rate, 6),
        "funding_rate_pct_rank": _round(m.funding_rate_pct_rank, 1),
        "periods": {},
    }
    for tf, p in m.periods.items():
        out["periods"][tf] = {
            "close": _round(p.close),
            "prev_close": _round(p.prev_close),
            "change_pct": _round(p.change_pct, 2),
            "change_pct_rank": _round(p.change_pct_rank, 1),
            "amplitude_pct": _round(p.amplitude_pct, 2),
            "atr_pct": _round(p.atr_pct, 2),
            "remaining_energy_pct": _round(p.remaining_energy_pct, 2),
            "amp_pct_rank": _round(p.amp_pct_rank, 1),
            "atr_pct_rank": _round(p.atr_pct_rank, 1),
            "pctB": _round(p.pctB, 3),
            "bandwidth_pct": _round(p.bandwidth_pct, 2),
            "bandwidth_pct_rank": _round(p.bandwidth_pct_rank, 1),
        }
    return out


def composite_summary(c: CompositeState) -> dict:
    """CompositeState → JSON-friendly dict（展示与持久化都吃这份结构）。"""
    return {
        "symbol": c.symbol,
        "exchange": c.exchange,
        "final_state": c.final_state,
        "main_tf": c.main_tf,
        "state_version": c.state_version,
        "insufficient_reasons": list(c.insufficient_reasons),
        "period_states": {tf: asdict(ps) for tf, ps in c.period_states.items()},
        "symbol_state": asdict(c.symbol_state),
        "scores": {
            "anomaly_score": _round(c.scores.anomaly_score, 1),
            "impulse_score": _round(c.scores.impulse_score, 1),
            "compression_score": _round(c.scores.compression_score, 1),
            "mad_score": _round(c.scores.mad_score, 1),
            "up_exhaustion_score": _round(c.scores.up_exhaustion_score, 1),
            "down_exhaustion_score": _round(c.scores.down_exhaustion_score, 1),
        },
    }


def result_summary(result: ScanResult) -> dict:
    """整轮扫描结果：as_of + metrics + composites + state_counts。"""
    composites = {sym: composite_summary(c) for sym, c in result.composites.items()}
    counts = {s: 0 for s in FINAL_STATE_ORDER}
    for c in composites.values():
        counts[c["final_state"]] = counts.get(c["final_state"], 0) + 1
    return {
        "as_of": result.as_of.isoformat(),
        "metrics": {sym: symbol_summary(m) for sym, m in result.metrics.items()},
        "composites": composites,
        "state_counts": counts,
        "state_order": list(FINAL_STATE_ORDER),
    }
