"""状态识别系统的所有类型定义。

层级结构：
    原始指标(SymbolMetrics) → 周期状态(PeriodState) → 单币状态(SymbolState)
                            → 综合状态(CompositeState) → 最终 9 + 1 状态
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Dict, List, Optional

from . import thresholds


def _compute_state_version() -> str:
    """从 thresholds 模块的所有大写常量自动派生版本字符串。

    任一阈值改变 → 版本字符串自动变化 → validation_summary 自动分桶，
    避免手动 bump 漏改导致新旧规则下的 hit_rate 被混算。

    格式：``state_v`` + sha1(thresholds 内容 JSON)[:8]。
    """
    payload = {
        k: getattr(thresholds, k)
        for k in sorted(dir(thresholds))
        if k.isupper() and not k.startswith("_")
    }
    blob = json.dumps(payload, sort_keys=True, default=str).encode()
    return "state_v" + hashlib.sha1(blob).hexdigest()[:8]


# 状态规则版本号。自动派生自 thresholds.py — 改阈值不必手动 bump。
STATE_RULE_VERSION = _compute_state_version()


# ============================================================================
# 周期级状态枚举
# ============================================================================
class VolState:
    LOW_VOL_COMPRESSION = "LOW_VOL_COMPRESSION"   # 压缩、蓄势
    QUIET = "QUIET"                                # 很安静
    NORMAL_VOL = "NORMAL_VOL"                      # 正常波动
    VOL_EXPANSION = "VOL_EXPANSION"                # 波动放大
    EXTREME_VOL = "EXTREME_VOL"                    # 极端波动


class MoveState:
    UP_EXTREME = "UP_EXTREME"
    UP_IMPULSE = "UP_IMPULSE"
    DOWN_EXTREME = "DOWN_EXTREME"
    DOWN_IMPULSE = "DOWN_IMPULSE"
    QUIET_MOVE = "QUIET_MOVE"
    MIXED_MOVE = "MIXED_MOVE"


class LocationState:
    OUTSIDE_UP = "OUTSIDE_UP"            # pctB >= 1.05
    UPPER_STRETCHED = "UPPER_STRETCHED"  # 0.85 ~ 1.05
    MID_HIGH = "MID_HIGH"                # 0.60 ~ 0.85
    MID = "MID"                          # 0.40 ~ 0.60
    MID_LOW = "MID_LOW"                  # 0.15 ~ 0.40
    LOWER_STRETCHED = "LOWER_STRETCHED"  # -0.05 ~ 0.15
    OUTSIDE_DOWN = "OUTSIDE_DOWN"        # pctB <= -0.05


class EnergyState:
    ENERGY_AVAILABLE = "ENERGY_AVAILABLE"   # 还没怎么跑
    ON_SCHEDULE = "ON_SCHEDULE"             # 正常进度
    ENERGY_USED = "ENERGY_USED"             # 跑掉不少
    OVER_EXTENDED = "OVER_EXTENDED"         # 跑过头
    EXHAUSTED = "EXHAUSTED"                 # 衰竭


# ============================================================================
# 单币级状态枚举
# ============================================================================
class DailyPositionState:
    ABOVE_BOTH_MA = "ABOVE_BOTH_MA"   # MA21+ MA72+
    BELOW_BOTH_MA = "BELOW_BOTH_MA"   # MA21- MA72-
    BULL_PULLBACK = "BULL_PULLBACK"   # MA21- MA72+
    BEAR_REBOUND = "BEAR_REBOUND"     # MA21+ MA72-
    MIDLINE = "MIDLINE"               # 均衡区


class MadState:
    MAD_HIGH_EXTREME = "MAD_HIGH_EXTREME"
    MAD_HIGH = "MAD_HIGH"
    MAD_LOW_EXTREME = "MAD_LOW_EXTREME"
    MAD_LOW = "MAD_LOW"
    MAD_TILT_UP = "MAD_TILT_UP"
    MAD_TILT_DOWN = "MAD_TILT_DOWN"
    MAD_NEUTRAL = "MAD_NEUTRAL"


class Mad72Context:
    MA72_HIGH_EXTREME = "MA72_HIGH_EXTREME"
    MA72_HIGH = "MA72_HIGH"
    MA72_LOW_EXTREME = "MA72_LOW_EXTREME"
    MA72_LOW = "MA72_LOW"
    MA72_NEUTRAL = "MA72_NEUTRAL"


class FundingState:
    LONG_CROWDED_EXTREME = "LONG_CROWDED_EXTREME"
    LONG_CROWDED = "LONG_CROWDED"
    SHORT_CROWDED_EXTREME = "SHORT_CROWDED_EXTREME"
    SHORT_CROWDED = "SHORT_CROWDED"
    FUNDING_NEUTRAL = "FUNDING_NEUTRAL"
    FUNDING_UNKNOWN = "FUNDING_UNKNOWN"   # 数据缺失（不导致 INSUFFICIENT_DATA）


# ============================================================================
# 最终状态枚举（9 个市场状态 + 1 个资料状态）
# ============================================================================
class FinalState:
    NORMAL_ROTATION = "NORMAL_ROTATION"
    LOW_VOL_COMPRESSION = "LOW_VOL_COMPRESSION"
    UP_IMPULSE_EXPANSION = "UP_IMPULSE_EXPANSION"
    DOWN_IMPULSE_EXPANSION = "DOWN_IMPULSE_EXPANSION"
    UP_EXHAUSTION = "UP_EXHAUSTION"
    DOWN_EXHAUSTION = "DOWN_EXHAUSTION"
    BLOWOFF_UP = "BLOWOFF_UP"
    PANIC_DOWN = "PANIC_DOWN"
    CHAOS_NO_TRADE = "CHAOS_NO_TRADE"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"  # 资料状态，非市场状态


# 看板/导航用的固定显示顺序
FINAL_STATE_ORDER = [
    FinalState.PANIC_DOWN,
    FinalState.BLOWOFF_UP,
    FinalState.CHAOS_NO_TRADE,
    FinalState.UP_EXHAUSTION,
    FinalState.DOWN_EXHAUSTION,
    FinalState.UP_IMPULSE_EXPANSION,
    FinalState.DOWN_IMPULSE_EXPANSION,
    FinalState.LOW_VOL_COMPRESSION,
    FinalState.NORMAL_ROTATION,
    FinalState.INSUFFICIENT_DATA,
]


# ============================================================================
# 数据类
# ============================================================================
@dataclass(frozen=True)
class PeriodState:
    timeframe: str
    vol_state: str
    move_state: str
    location_state: str
    energy_state: str
    move_direction: Optional[str]   # "up" / "down" / None（QUIET_MOVE/MIXED_MOVE → None）


@dataclass(frozen=True)
class SymbolState:
    daily_position_state: str
    mad_state: str
    mad72_context: str
    funding_state: str


@dataclass(frozen=True)
class StateScores:
    anomaly_score: float
    impulse_score: float
    compression_score: float
    mad_score: float
    up_exhaustion_score: float
    down_exhaustion_score: float


@dataclass(frozen=True)
class CompositeState:
    symbol: str
    exchange: Optional[str]
    final_state: str
    main_tf: str
    period_states: Dict[str, PeriodState]   # 键: "1h" / "4h" / "1d"
    symbol_state: SymbolState
    scores: StateScores
    state_version: str
    insufficient_reasons: List[str]

    @property
    def key(self) -> str:
        """与 SymbolMetrics.key 同口径：exchange:symbol 或 symbol。"""
        return f"{self.exchange}:{self.symbol}" if self.exchange else self.symbol
