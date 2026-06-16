"""状态分数：anomaly / impulse / compression / mad / up_exhaustion / down_exhaustion。

每个分数 0-100，后面榜单直接按分数排序。
"""

from __future__ import annotations

from typing import Optional

from .types import (EnergyState, FundingState, LocationState, MadState, MoveState,
                    PeriodState, StateScores, SymbolState, VolState)


_UP_LOCATIONS = {LocationState.MID_HIGH, LocationState.UPPER_STRETCHED, LocationState.OUTSIDE_UP}
_DOWN_LOCATIONS = {LocationState.MID_LOW, LocationState.LOWER_STRETCHED, LocationState.OUTSIDE_DOWN}
_FUNDING_CROWDED = {FundingState.LONG_CROWDED, FundingState.LONG_CROWDED_EXTREME,
                    FundingState.SHORT_CROWDED, FundingState.SHORT_CROWDED_EXTREME}
_FUNDING_CROWDED_EXTREME = {FundingState.LONG_CROWDED_EXTREME, FundingState.SHORT_CROWDED_EXTREME}


def anomaly_score(p4h: PeriodState, p1h: PeriodState, symbol_state: SymbolState,
                  amp_rank_4h: Optional[float]) -> float:
    s = 0.0
    if p4h.vol_state == VolState.EXTREME_VOL:
        s += 25
    if p4h.move_state in (MoveState.UP_EXTREME, MoveState.DOWN_EXTREME):
        s += 20
    if amp_rank_4h is not None and amp_rank_4h >= 95:
        s += 20
    if p4h.location_state in (LocationState.OUTSIDE_UP, LocationState.OUTSIDE_DOWN):
        s += 15
    if (p1h.move_direction is not None and p4h.move_direction is not None
            and p1h.move_direction == p4h.move_direction):
        s += 10
    if symbol_state.funding_state in _FUNDING_CROWDED_EXTREME:
        s += 10
    return s


def impulse_score(p4h: PeriodState, p1h: PeriodState, p1d: PeriodState) -> float:
    s = 0.0
    if p4h.move_state in (MoveState.UP_IMPULSE, MoveState.DOWN_IMPULSE):
        s += 30
    if p4h.move_state in (MoveState.UP_EXTREME, MoveState.DOWN_EXTREME):
        s += 45
    if p4h.vol_state in (VolState.VOL_EXPANSION, VolState.EXTREME_VOL):
        s += 15
    d4h = p4h.move_direction
    if d4h == "up" and p4h.location_state in _UP_LOCATIONS:
        s += 15
    if d4h == "down" and p4h.location_state in _DOWN_LOCATIONS:
        s += 15
    if d4h is not None:
        if p1h.move_direction == d4h:
            s += 10
        if p1d.move_direction == d4h:
            s += 10
    return s


def compression_score(p4h: PeriodState, p1h: PeriodState,
                      symbol_state: SymbolState) -> float:
    s = 0.0
    if p4h.vol_state == VolState.LOW_VOL_COMPRESSION:
        s += 35
    if p1h.vol_state in (VolState.LOW_VOL_COMPRESSION, VolState.QUIET):
        s += 20
    if p4h.location_state in (LocationState.MID_LOW, LocationState.MID, LocationState.MID_HIGH):
        s += 15
    if symbol_state.mad_state == MadState.MAD_NEUTRAL:
        s += 15
    if symbol_state.funding_state == FundingState.FUNDING_NEUTRAL:
        s += 15
    return s


def mad_score(symbol_state: SymbolState, p1d: PeriodState,
              mad72_pct: Optional[float]) -> float:
    s = 0.0
    if symbol_state.mad_state in (MadState.MAD_HIGH_EXTREME, MadState.MAD_LOW_EXTREME):
        s += 40
    elif symbol_state.mad_state in (MadState.MAD_HIGH, MadState.MAD_LOW):
        s += 25
    if mad72_pct is not None and abs(mad72_pct) >= 10:
        s += 20
    if p1d.location_state in (LocationState.UPPER_STRETCHED, LocationState.LOWER_STRETCHED,
                              LocationState.OUTSIDE_UP, LocationState.OUTSIDE_DOWN):
        s += 15
    # 同方向 funding：MAD_HIGH + LONG_CROWDED 或 MAD_LOW + SHORT_CROWDED
    if symbol_state.mad_state in (MadState.MAD_HIGH, MadState.MAD_HIGH_EXTREME) and \
            symbol_state.funding_state in (FundingState.LONG_CROWDED,
                                           FundingState.LONG_CROWDED_EXTREME):
        s += 10
    elif symbol_state.mad_state in (MadState.MAD_LOW, MadState.MAD_LOW_EXTREME) and \
            symbol_state.funding_state in (FundingState.SHORT_CROWDED,
                                           FundingState.SHORT_CROWDED_EXTREME):
        s += 10
    return s


def up_exhaustion_score(p4h: PeriodState, p1h: PeriodState,
                        symbol_state: SymbolState) -> float:
    s = 0.0
    if p4h.location_state in (LocationState.UPPER_STRETCHED, LocationState.OUTSIDE_UP):
        s += 20
    if p4h.move_state in (MoveState.UP_IMPULSE, MoveState.UP_EXTREME):
        s += 15
    if p4h.energy_state in (EnergyState.OVER_EXTENDED, EnergyState.EXHAUSTED):
        s += 25
    if symbol_state.mad_state in (MadState.MAD_HIGH, MadState.MAD_HIGH_EXTREME):
        s += 20
    if symbol_state.funding_state in (FundingState.LONG_CROWDED,
                                       FundingState.LONG_CROWDED_EXTREME):
        s += 10
    if p1h.move_state in (MoveState.DOWN_IMPULSE, MoveState.DOWN_EXTREME):
        s += 10
    return s


def down_exhaustion_score(p4h: PeriodState, p1h: PeriodState,
                          symbol_state: SymbolState) -> float:
    s = 0.0
    if p4h.location_state in (LocationState.LOWER_STRETCHED, LocationState.OUTSIDE_DOWN):
        s += 20
    if p4h.move_state in (MoveState.DOWN_IMPULSE, MoveState.DOWN_EXTREME):
        s += 15
    if p4h.energy_state in (EnergyState.OVER_EXTENDED, EnergyState.EXHAUSTED):
        s += 25
    if symbol_state.mad_state in (MadState.MAD_LOW, MadState.MAD_LOW_EXTREME):
        s += 20
    if symbol_state.funding_state in (FundingState.SHORT_CROWDED,
                                       FundingState.SHORT_CROWDED_EXTREME):
        s += 10
    if p1h.move_state in (MoveState.UP_IMPULSE, MoveState.UP_EXTREME):
        s += 10
    return s


def compute_scores(p4h: PeriodState, p1h: PeriodState, p1d: PeriodState,
                   symbol_state: SymbolState, mad72_pct: Optional[float],
                   amp_rank_4h: Optional[float]) -> StateScores:
    return StateScores(
        anomaly_score=anomaly_score(p4h, p1h, symbol_state, amp_rank_4h),
        impulse_score=impulse_score(p4h, p1h, p1d),
        compression_score=compression_score(p4h, p1h, symbol_state),
        mad_score=mad_score(symbol_state, p1d, mad72_pct),
        up_exhaustion_score=up_exhaustion_score(p4h, p1h, symbol_state),
        down_exhaustion_score=down_exhaustion_score(p4h, p1h, symbol_state),
    )
