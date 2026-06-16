"""市场状态识别系统。

层级：原始指标 → 周期状态(PeriodState) → 单币状态(SymbolState)
                → 综合状态(CompositeState) → 9+1 个 final_state

主入口：``classify_composite_state(SymbolMetrics) -> CompositeState``。
"""

from .boards import BOARD_LABELS, BOARD_NAMES, build_boards
from .composite import classify_composite_state
from .quality import (ALL_STATUSES, BLOCKED_FROM_BOARDS, SymbolDataStatus,
                       classify_symbol_quality, classify_universe_quality)
from .outcome import (OUTCOME_RULE_VERSION, apply_valid_flags,
                       build_outcome_record, compute_outcome_from_bars,
                       fetch_future_bars, split_symbol_key, validate_pending)
from .period import classify_period_state, move_direction
from .symbol import classify_symbol_state
from .types import (CompositeState, DailyPositionState, EnergyState, FinalState,
                    FINAL_STATE_ORDER, FundingState, LocationState, Mad72Context,
                    MadState, MoveState, PeriodState, STATE_RULE_VERSION,
                    StateScores, SymbolState, VolState)

__all__ = [
    "classify_composite_state",
    "classify_period_state",
    "classify_symbol_state",
    "move_direction",
    "compute_outcome_from_bars",
    "apply_valid_flags",
    "build_outcome_record",
    "fetch_future_bars",
    "split_symbol_key",
    "validate_pending",
    "CompositeState",
    "PeriodState",
    "SymbolState",
    "StateScores",
    "FinalState",
    "VolState",
    "MoveState",
    "LocationState",
    "EnergyState",
    "DailyPositionState",
    "MadState",
    "Mad72Context",
    "FundingState",
    "STATE_RULE_VERSION",
    "OUTCOME_RULE_VERSION",
    "FINAL_STATE_ORDER",
    "BOARD_NAMES",
    "BOARD_LABELS",
    "build_boards",
    "SymbolDataStatus",
    "ALL_STATUSES",
    "BLOCKED_FROM_BOARDS",
    "classify_symbol_quality",
    "classify_universe_quality",
]
