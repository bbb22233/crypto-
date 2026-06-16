"""所有状态分类与打分的阈值常量。

集中管理，避免散落。第一版反复迭代用，等参数稳定再迁移到 config/states.yaml。
任何阈值变更必须同时 bump types.STATE_RULE_VERSION。
"""

# ---------------------------------------------------------------------------
# change_pct 方向衝擊
# ---------------------------------------------------------------------------
CHANGE_RANK_STRONG_UP = 85
CHANGE_RANK_EXTREME_UP = 95
CHANGE_RANK_STRONG_DOWN = 15
CHANGE_RANK_EXTREME_DOWN = 5

# UP_IMPULSE / DOWN_IMPULSE 要求的 amp_rank
MOVE_IMPULSE_AMP_RANK = 70
# UP_EXTREME / DOWN_EXTREME 要求的 amp_rank
MOVE_EXTREME_AMP_RANK = 85

# QUIET_MOVE 范围
QUIET_MOVE_AMP_RANK_MAX = 35
QUIET_MOVE_CHANGE_RANK_LO = 35
QUIET_MOVE_CHANGE_RANK_HI = 65


# ---------------------------------------------------------------------------
# 振幅 / ATR / 带宽 百分位
# ---------------------------------------------------------------------------
AMP_RANK_HIGH = 70
AMP_RANK_EXTREME = 90
AMP_RANK_PANIC = 95

ATR_RANK_LOW = 30
ATR_RANK_HIGH = 70
ATR_RANK_EXTREME = 90

BANDWIDTH_RANK_LOW = 25
BANDWIDTH_RANK_HIGH = 70
BANDWIDTH_RANK_EXTREME = 90


# ---------------------------------------------------------------------------
# vol_state 复合条件
# ---------------------------------------------------------------------------
# LOW_VOL_COMPRESSION
LOW_VOL_BANDWIDTH_MAX = 25
LOW_VOL_ATR_MAX = 40
LOW_VOL_AMP_MAX = 60

# QUIET
QUIET_ATR_MAX = 35
QUIET_AMP_MAX = 40

# NORMAL_VOL 边界
NORMAL_VOL_ATR_LO = 30
NORMAL_VOL_ATR_HI = 70
NORMAL_VOL_BW_LO = 30
NORMAL_VOL_BW_HI = 70
NORMAL_VOL_AMP_MAX = 80

# VOL_EXPANSION 触发阈值
VOL_EXPANSION_ATR = 70
VOL_EXPANSION_BW = 70
VOL_EXPANSION_AMP = 80


# ---------------------------------------------------------------------------
# location 边界（pctB）
# ---------------------------------------------------------------------------
PCTB_OUTSIDE_UP = 1.05
PCTB_UPPER_STRETCHED = 0.85
PCTB_MID_HIGH = 0.60
PCTB_MID = 0.40
PCTB_MID_LOW = 0.15
PCTB_OUTSIDE_DOWN = -0.05


# ---------------------------------------------------------------------------
# energy_state（energy_ratio 阈值）
# ---------------------------------------------------------------------------
ENERGY_AVAILABLE_MIN = 0.35
ENERGY_USED_MAX = -0.35
ENERGY_USED_MIN = -0.80
OVER_EXTENDED_MIN = -1.20
# EXHAUSTED 要求 ratio <= -1.20 且 amp_rank >= 85
EXHAUSTED_AMP_RANK = 85


# ---------------------------------------------------------------------------
# MAD 状态（mad21）
# ---------------------------------------------------------------------------
MAD21_TILT_ABS = 1.5
MAD21_HIGH_ABS = 3.0
MAD21_EXTREME_ABS = 6.0

MAD21_TILT_RANK_HIGH = 65
MAD21_TILT_RANK_LOW = 35
MAD21_HIGH_RANK = 85
MAD21_EXTREME_RANK = 95
MAD21_LOW_RANK = 15
MAD21_LOW_EXTREME_RANK = 5


# ---------------------------------------------------------------------------
# MAD72 背景
# ---------------------------------------------------------------------------
MAD72_HIGH_ABS = 6.0
MAD72_EXTREME_ABS = 12.0


# ---------------------------------------------------------------------------
# 日线位置 MIDLINE 边界
# ---------------------------------------------------------------------------
MIDLINE_MAD21_ABS = 1.5
MIDLINE_MAD72_ABS = 3.0


# ---------------------------------------------------------------------------
# Funding rate 阈值（OKX 8h 资金费率，绝对值 0.0002 = 0.02%/8h ≈ 21.9% 年化）
# ---------------------------------------------------------------------------
FUNDING_EXTREME_ABS = 0.0002
FUNDING_LONG_CROWDED_RANK = 80
FUNDING_LONG_CROWDED_EXTREME_RANK = 95
FUNDING_SHORT_CROWDED_RANK = 20
FUNDING_SHORT_CROWDED_EXTREME_RANK = 5


# ---------------------------------------------------------------------------
# 衰竭分数门槛
# ---------------------------------------------------------------------------
EXHAUSTION_WATCH = 50
EXHAUSTION = 70
EXHAUSTION_EXTREME = 85
