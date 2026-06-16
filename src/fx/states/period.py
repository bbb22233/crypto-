"""周期级状态分类：vol / move / location / energy。

每个周期独立判断，输入 PeriodMetrics，输出 PeriodState。
"""

from __future__ import annotations

from typing import Optional

from ..models import PeriodMetrics
from . import thresholds as T
from .numbers import is_missing_number
from .types import (EnergyState, LocationState, MoveState, PeriodState, VolState)


def move_direction(state: str) -> Optional[str]:
    """方向 helper：QUIET_MOVE / MIXED_MOVE 返回 None（不参与方向冲突判断）。"""
    if state in (MoveState.UP_IMPULSE, MoveState.UP_EXTREME):
        return "up"
    if state in (MoveState.DOWN_IMPULSE, MoveState.DOWN_EXTREME):
        return "down"
    return None


def _classify_vol(atr_rank: float, bw_rank: Optional[float], amp_rank: float) -> str:
    """优先级：EXTREME_VOL > LOW_VOL_COMPRESSION > VOL_EXPANSION > QUIET > NORMAL_VOL。"""
    if is_missing_number(atr_rank) or is_missing_number(amp_rank):
        return VolState.NORMAL_VOL
    bw = bw_rank if bw_rank is not None else 50.0
    if is_missing_number(bw):
        bw = 50.0
    # EXTREME_VOL：任一极值
    if (atr_rank >= T.ATR_RANK_EXTREME or bw >= T.BANDWIDTH_RANK_EXTREME
            or amp_rank >= T.AMP_RANK_PANIC):
        return VolState.EXTREME_VOL
    # LOW_VOL_COMPRESSION：三项同时低
    if (bw <= T.LOW_VOL_BANDWIDTH_MAX and atr_rank <= T.LOW_VOL_ATR_MAX
            and amp_rank <= T.LOW_VOL_AMP_MAX):
        return VolState.LOW_VOL_COMPRESSION
    # VOL_EXPANSION：任一项偏高
    if (atr_rank >= T.VOL_EXPANSION_ATR or bw >= T.VOL_EXPANSION_BW
            or amp_rank >= T.VOL_EXPANSION_AMP):
        return VolState.VOL_EXPANSION
    # QUIET：ATR 与 amp 都低
    if atr_rank <= T.QUIET_ATR_MAX and amp_rank <= T.QUIET_AMP_MAX:
        return VolState.QUIET
    return VolState.NORMAL_VOL


def _classify_move(change_pct: Optional[float], change_rank: Optional[float],
                   amp_rank: Optional[float]) -> str:
    if (is_missing_number(change_pct) or is_missing_number(change_rank)
            or is_missing_number(amp_rank)):
        return MoveState.MIXED_MOVE
    if change_pct > 0:
        if change_rank >= T.CHANGE_RANK_EXTREME_UP and amp_rank >= T.MOVE_EXTREME_AMP_RANK:
            return MoveState.UP_EXTREME
        if change_rank >= T.CHANGE_RANK_STRONG_UP and amp_rank >= T.MOVE_IMPULSE_AMP_RANK:
            return MoveState.UP_IMPULSE
    elif change_pct < 0:
        if change_rank <= T.CHANGE_RANK_EXTREME_DOWN and amp_rank >= T.MOVE_EXTREME_AMP_RANK:
            return MoveState.DOWN_EXTREME
        if change_rank <= T.CHANGE_RANK_STRONG_DOWN and amp_rank >= T.MOVE_IMPULSE_AMP_RANK:
            return MoveState.DOWN_IMPULSE
    # QUIET_MOVE：振幅小且 change_rank 居中
    if (amp_rank <= T.QUIET_MOVE_AMP_RANK_MAX
            and T.QUIET_MOVE_CHANGE_RANK_LO <= change_rank <= T.QUIET_MOVE_CHANGE_RANK_HI):
        return MoveState.QUIET_MOVE
    return MoveState.MIXED_MOVE


def _classify_location(pctB: Optional[float]) -> str:
    if is_missing_number(pctB):
        return LocationState.MID
    if pctB >= T.PCTB_OUTSIDE_UP:
        return LocationState.OUTSIDE_UP
    if pctB >= T.PCTB_UPPER_STRETCHED:
        return LocationState.UPPER_STRETCHED
    if pctB >= T.PCTB_MID_HIGH:
        return LocationState.MID_HIGH
    if pctB >= T.PCTB_MID:
        return LocationState.MID
    if pctB >= T.PCTB_MID_LOW:
        return LocationState.MID_LOW
    if pctB > T.PCTB_OUTSIDE_DOWN:
        return LocationState.LOWER_STRETCHED
    return LocationState.OUTSIDE_DOWN


def _energy_ratio(remaining_energy_pct: Optional[float],
                  atr_pct: Optional[float]) -> Optional[float]:
    """energy_ratio = remaining_energy / max(atr%, 0.01)。"""
    if is_missing_number(remaining_energy_pct) or is_missing_number(atr_pct):
        return None
    return remaining_energy_pct / max(atr_pct, 0.01)


def _classify_energy(ratio: Optional[float], amp_rank: Optional[float]) -> str:
    if is_missing_number(ratio):
        return EnergyState.ON_SCHEDULE
    if ratio >= T.ENERGY_AVAILABLE_MIN:
        return EnergyState.ENERGY_AVAILABLE
    if ratio > T.ENERGY_USED_MAX:
        return EnergyState.ON_SCHEDULE
    if ratio > T.ENERGY_USED_MIN:
        return EnergyState.ENERGY_USED
    if ratio > T.OVER_EXTENDED_MIN:
        return EnergyState.OVER_EXTENDED
    # ratio <= -1.20
    if not is_missing_number(amp_rank) and amp_rank >= T.EXHAUSTED_AMP_RANK:
        return EnergyState.EXHAUSTED
    return EnergyState.OVER_EXTENDED


def classify_period_state(pm: PeriodMetrics) -> PeriodState:
    """主入口：一个 PeriodMetrics → 一个 PeriodState。"""
    vol = _classify_vol(pm.atr_pct_rank, pm.bandwidth_pct_rank, pm.amp_pct_rank)
    move = _classify_move(pm.change_pct, pm.change_pct_rank, pm.amp_pct_rank)
    loc = _classify_location(pm.pctB)
    ratio = _energy_ratio(pm.remaining_energy_pct, pm.atr_pct)
    energy = _classify_energy(ratio, pm.amp_pct_rank)
    return PeriodState(
        timeframe=pm.timeframe,
        vol_state=vol,
        move_state=move,
        location_state=loc,
        energy_state=energy,
        move_direction=move_direction(move),
    )
