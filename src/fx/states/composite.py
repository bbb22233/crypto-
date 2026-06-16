"""综合状态：根据 1h/4h/1d PeriodState + SymbolState + scores 得出 final_state。

主入口 ``classify_composite_state(SymbolMetrics) -> CompositeState``。
优先级（高→低）：
  1. PANIC_DOWN
  2. BLOWOFF_UP
  3. CHAOS_NO_TRADE
  4. UP_EXHAUSTION   (up_exhaustion_score >= 70)
  5. DOWN_EXHAUSTION (down_exhaustion_score >= 70)
  6. UP_IMPULSE_EXPANSION
  7. DOWN_IMPULSE_EXPANSION
  8. LOW_VOL_COMPRESSION
  9. NORMAL_ROTATION

数据不足 → INSUFFICIENT_DATA（不是市场状态，是资料状态）。
"""

from __future__ import annotations

from typing import List, Optional

from ..models import SymbolMetrics
from . import period as period_module
from . import scores as scores_module
from . import symbol as symbol_module
from . import thresholds as T
from .numbers import is_missing_number
from .types import (CompositeState, FinalState, LocationState, MoveState,
                    PeriodState, STATE_RULE_VERSION, StateScores, VolState)


_REQUIRED_PERIOD_FIELDS = ("change_pct_rank", "amp_pct_rank", "atr_pct_rank",
                            "bandwidth_pct_rank")
_REQUIRED_SYMBOL_FIELDS = ("mad21_pct", "mad72_pct", "mad21_pct_rank")
_TIMEFRAMES = ("1h", "4h", "1d")


def _insufficient_reasons(sm: SymbolMetrics) -> List[str]:
    """检查必要字段是否齐全。funding 可缺（降级 FUNDING_UNKNOWN，不算 INSUFFICIENT）。"""
    reasons = []
    for tf in _TIMEFRAMES:
        pm = sm.periods.get(tf)
        if pm is None:
            reasons.append(f"missing_timeframe:{tf}")
            continue
        for f in _REQUIRED_PERIOD_FIELDS:
            v = getattr(pm, f, None)
            if is_missing_number(v):
                reasons.append(f"missing:{tf}.{f}")
    for f in _REQUIRED_SYMBOL_FIELDS:
        v = getattr(sm, f, None)
        if is_missing_number(v):
            reasons.append(f"missing:{f}")
    return reasons


# ---------------------------------------------------------------------------
# 各 final_state 触发条件
# ---------------------------------------------------------------------------
def _is_panic_down(p4h: PeriodState, amp_rank_4h: Optional[float]) -> bool:
    return (
        p4h.move_state == MoveState.DOWN_EXTREME
        and p4h.location_state in (LocationState.OUTSIDE_DOWN, LocationState.LOWER_STRETCHED)
        and p4h.vol_state == VolState.EXTREME_VOL
        and amp_rank_4h is not None and amp_rank_4h >= T.AMP_RANK_PANIC
    )


def _is_blowoff_up(p4h: PeriodState, amp_rank_4h: Optional[float]) -> bool:
    return (
        p4h.move_state == MoveState.UP_EXTREME
        and p4h.location_state in (LocationState.OUTSIDE_UP, LocationState.UPPER_STRETCHED)
        and p4h.vol_state == VolState.EXTREME_VOL
        and amp_rank_4h is not None and amp_rank_4h >= T.AMP_RANK_PANIC
    )


def _is_chaos(p4h: PeriodState, p1h: PeriodState,
              amp_rank_4h: Optional[float], amp_rank_1h: Optional[float]) -> bool:
    d1h, d4h = p1h.move_direction, p4h.move_direction
    if d1h is None or d4h is None or d1h == d4h:
        return False
    # 路径 A：两边都 EXTREME_VOL
    if p4h.vol_state == VolState.EXTREME_VOL and p1h.vol_state == VolState.EXTREME_VOL:
        return True
    # 路径 B：两边都 amp panic
    if (amp_rank_4h is not None and amp_rank_4h >= T.AMP_RANK_PANIC
            and amp_rank_1h is not None and amp_rank_1h >= T.AMP_RANK_PANIC):
        return True
    return False


def _is_up_impulse_expansion(p4h: PeriodState) -> bool:
    return (
        p4h.move_state in (MoveState.UP_IMPULSE, MoveState.UP_EXTREME)
        and p4h.vol_state in (VolState.VOL_EXPANSION, VolState.EXTREME_VOL)
        and p4h.location_state in (LocationState.MID_HIGH, LocationState.UPPER_STRETCHED,
                                    LocationState.OUTSIDE_UP)
    )


def _is_down_impulse_expansion(p4h: PeriodState) -> bool:
    return (
        p4h.move_state in (MoveState.DOWN_IMPULSE, MoveState.DOWN_EXTREME)
        and p4h.vol_state in (VolState.VOL_EXPANSION, VolState.EXTREME_VOL)
        and p4h.location_state in (LocationState.MID_LOW, LocationState.LOWER_STRETCHED,
                                    LocationState.OUTSIDE_DOWN)
    )


def _is_low_vol_compression(p4h: PeriodState) -> bool:
    return (
        p4h.vol_state == VolState.LOW_VOL_COMPRESSION
        and p4h.move_state in (MoveState.QUIET_MOVE, MoveState.MIXED_MOVE)
        and p4h.location_state in (LocationState.MID_LOW, LocationState.MID,
                                    LocationState.MID_HIGH)
    )


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------
def classify_composite_state(sm: SymbolMetrics) -> CompositeState:
    reasons = _insufficient_reasons(sm)

    # 即便资料不足，仍尽力填充已可计算的字段供查阅
    period_states = {tf: period_module.classify_period_state(sm.periods[tf])
                     for tf in _TIMEFRAMES if sm.periods.get(tf) is not None}
    symbol_state = symbol_module.classify_symbol_state(sm)

    if reasons:
        return CompositeState(
            symbol=sm.symbol,
            exchange=sm.exchange,
            final_state=FinalState.INSUFFICIENT_DATA,
            main_tf="4h",
            period_states=period_states,
            symbol_state=symbol_state,
            scores=StateScores(0, 0, 0, 0, 0, 0),
            state_version=STATE_RULE_VERSION,
            insufficient_reasons=reasons,
        )

    p1h = period_states["1h"]
    p4h = period_states["4h"]
    p1d = period_states["1d"]
    amp_rank_4h = sm.periods["4h"].amp_pct_rank
    amp_rank_1h = sm.periods["1h"].amp_pct_rank

    scores = scores_module.compute_scores(p4h, p1h, p1d, symbol_state,
                                           sm.mad72_pct, amp_rank_4h)

    # 按优先级确定 final_state
    if _is_panic_down(p4h, amp_rank_4h):
        final = FinalState.PANIC_DOWN
    elif _is_blowoff_up(p4h, amp_rank_4h):
        final = FinalState.BLOWOFF_UP
    elif _is_chaos(p4h, p1h, amp_rank_4h, amp_rank_1h):
        final = FinalState.CHAOS_NO_TRADE
    elif scores.up_exhaustion_score >= T.EXHAUSTION:
        final = FinalState.UP_EXHAUSTION
    elif scores.down_exhaustion_score >= T.EXHAUSTION:
        final = FinalState.DOWN_EXHAUSTION
    elif _is_up_impulse_expansion(p4h):
        final = FinalState.UP_IMPULSE_EXPANSION
    elif _is_down_impulse_expansion(p4h):
        final = FinalState.DOWN_IMPULSE_EXPANSION
    elif _is_low_vol_compression(p4h):
        final = FinalState.LOW_VOL_COMPRESSION
    else:
        final = FinalState.NORMAL_ROTATION

    return CompositeState(
        symbol=sm.symbol,
        exchange=sm.exchange,
        final_state=final,
        main_tf="4h",
        period_states=period_states,
        symbol_state=symbol_state,
        scores=scores,
        state_version=STATE_RULE_VERSION,
        insufficient_reasons=[],
    )
