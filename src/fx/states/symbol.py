"""单币级状态：daily_position / mad_state / mad72_context / funding_state。

输入 SymbolMetrics（单值字段），输出 SymbolState。
funding 缺失不导致 INSUFFICIENT_DATA，只降级为 FUNDING_UNKNOWN。
"""

from __future__ import annotations

from typing import Optional

from ..models import SymbolMetrics
from . import thresholds as T
from .numbers import is_missing_number
from .types import (DailyPositionState, FundingState, Mad72Context, MadState,
                    SymbolState)


def _classify_daily_position(mad21: Optional[float], mad72: Optional[float]) -> str:
    if is_missing_number(mad21) or is_missing_number(mad72):
        return DailyPositionState.MIDLINE
    if abs(mad21) <= T.MIDLINE_MAD21_ABS and abs(mad72) <= T.MIDLINE_MAD72_ABS:
        return DailyPositionState.MIDLINE
    if mad21 > 0 and mad72 > 0:
        return DailyPositionState.ABOVE_BOTH_MA
    if mad21 < 0 and mad72 < 0:
        return DailyPositionState.BELOW_BOTH_MA
    if mad21 < 0 and mad72 > 0:
        return DailyPositionState.BULL_PULLBACK
    if mad21 > 0 and mad72 < 0:
        return DailyPositionState.BEAR_REBOUND
    return DailyPositionState.MIDLINE


def _classify_mad_state(mad21: Optional[float], mad21_rank: Optional[float]) -> str:
    """优先级：EXTREME > HIGH/LOW > TILT > NEUTRAL。
    严格要求百分位和绝对偏离同时满足，避免低波动幣 rank 高但绝对偏离很小的误判。
    """
    if is_missing_number(mad21) or is_missing_number(mad21_rank):
        return MadState.MAD_NEUTRAL
    if mad21 >= T.MAD21_EXTREME_ABS and mad21_rank >= T.MAD21_EXTREME_RANK:
        return MadState.MAD_HIGH_EXTREME
    if mad21 <= -T.MAD21_EXTREME_ABS and mad21_rank <= T.MAD21_LOW_EXTREME_RANK:
        return MadState.MAD_LOW_EXTREME
    if mad21 >= T.MAD21_HIGH_ABS and mad21_rank >= T.MAD21_HIGH_RANK:
        return MadState.MAD_HIGH
    if mad21 <= -T.MAD21_HIGH_ABS and mad21_rank <= T.MAD21_LOW_RANK:
        return MadState.MAD_LOW
    if mad21 >= T.MAD21_TILT_ABS and mad21_rank >= T.MAD21_TILT_RANK_HIGH:
        return MadState.MAD_TILT_UP
    if mad21 <= -T.MAD21_TILT_ABS and mad21_rank <= T.MAD21_TILT_RANK_LOW:
        return MadState.MAD_TILT_DOWN
    return MadState.MAD_NEUTRAL


def _classify_mad72_context(mad72: Optional[float]) -> str:
    if is_missing_number(mad72):
        return Mad72Context.MA72_NEUTRAL
    if mad72 >= T.MAD72_EXTREME_ABS:
        return Mad72Context.MA72_HIGH_EXTREME
    if mad72 <= -T.MAD72_EXTREME_ABS:
        return Mad72Context.MA72_LOW_EXTREME
    if mad72 >= T.MAD72_HIGH_ABS:
        return Mad72Context.MA72_HIGH
    if mad72 <= -T.MAD72_HIGH_ABS:
        return Mad72Context.MA72_LOW
    return Mad72Context.MA72_NEUTRAL


def _classify_funding(rate: Optional[float], rank: Optional[float]) -> str:
    if is_missing_number(rate) or is_missing_number(rank):
        return FundingState.FUNDING_UNKNOWN
    if rate > 0:
        if rank >= T.FUNDING_LONG_CROWDED_EXTREME_RANK and rate >= T.FUNDING_EXTREME_ABS:
            return FundingState.LONG_CROWDED_EXTREME
        if rank >= T.FUNDING_LONG_CROWDED_RANK:
            return FundingState.LONG_CROWDED
    elif rate < 0:
        if rank <= T.FUNDING_SHORT_CROWDED_EXTREME_RANK and rate <= -T.FUNDING_EXTREME_ABS:
            return FundingState.SHORT_CROWDED_EXTREME
        if rank <= T.FUNDING_SHORT_CROWDED_RANK:
            return FundingState.SHORT_CROWDED
    return FundingState.FUNDING_NEUTRAL


def classify_symbol_state(sm: SymbolMetrics) -> SymbolState:
    return SymbolState(
        daily_position_state=_classify_daily_position(sm.mad21_pct, sm.mad72_pct),
        mad_state=_classify_mad_state(sm.mad21_pct, sm.mad21_pct_rank),
        mad72_context=_classify_mad72_context(sm.mad72_pct),
        funding_state=_classify_funding(sm.funding_rate, sm.funding_rate_pct_rank),
    )
