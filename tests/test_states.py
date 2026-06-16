"""市场状态识别系统的 golden tests。

为 9 个 final_state + INSUFFICIENT_DATA 各构造一个最小 fixture，断言分类正确。
还覆盖关键打分逻辑（衰竭打分、CHAOS direction 判定）。
"""

from __future__ import annotations

from fx.models import PeriodMetrics, SymbolMetrics
from fx.states import (FinalState, MoveState, VolState, LocationState, EnergyState,
                       MadState, FundingState, DailyPositionState,
                       classify_composite_state, classify_period_state,
                       classify_symbol_state, move_direction)
from fx.states.period import _classify_vol, _classify_move, _classify_location
from fx.states.symbol import _classify_mad_state, _classify_funding


# ============================================================================
# 工具：构造 PeriodMetrics / SymbolMetrics fixture
# ============================================================================
def _pm(tf="4h", *, change_pct=0.0, change_pct_rank=50.0,
        amp_pct_rank=50.0, atr_pct_rank=50.0, bandwidth_pct_rank=50.0,
        pctB=0.5, atr_pct=2.0, amplitude_pct=1.0,
        remaining_energy_pct=0.5, bandwidth_pct=2.5):
    return PeriodMetrics(
        timeframe=tf, open=100.0, high=101.0, low=99.0, close=100.0,
        amplitude_pct=amplitude_pct, atr_pct=atr_pct,
        remaining_energy_pct=remaining_energy_pct,
        amp_pct_rank=amp_pct_rank, atr_pct_rank=atr_pct_rank,
        pctB=pctB, bandwidth_pct=bandwidth_pct,
        bandwidth_pct_rank=bandwidth_pct_rank,
        prev_close=100.0, change_pct=change_pct,
        change_pct_rank=change_pct_rank,
    )


def _sm(*, p1h=None, p4h=None, p1d=None,
        mad21_pct=0.0, mad72_pct=0.0, mad21_pct_rank=50.0,
        funding_rate=0.0, funding_rate_pct_rank=50.0,
        symbol="TEST", exchange="okx"):
    sm = SymbolMetrics(symbol=symbol, exchange=exchange,
                       mad21_pct=mad21_pct, mad72_pct=mad72_pct,
                       mad21_pct_rank=mad21_pct_rank,
                       funding_rate=funding_rate,
                       funding_rate_pct_rank=funding_rate_pct_rank)
    sm.periods["1h"] = p1h or _pm("1h")
    sm.periods["4h"] = p4h or _pm("4h")
    sm.periods["1d"] = p1d or _pm("1d")
    return sm


# ============================================================================
# 单元：周期级
# ============================================================================
def test_vol_state_priorities():
    """EXTREME_VOL > LOW_VOL_COMPRESSION > VOL_EXPANSION > QUIET > NORMAL_VOL"""
    assert _classify_vol(95, 50, 50) == VolState.EXTREME_VOL    # atr 极端
    assert _classify_vol(50, 95, 50) == VolState.EXTREME_VOL    # bw 极端
    assert _classify_vol(50, 50, 96) == VolState.EXTREME_VOL    # amp panic
    assert _classify_vol(30, 20, 50) == VolState.LOW_VOL_COMPRESSION
    assert _classify_vol(80, 50, 50) == VolState.VOL_EXPANSION  # atr 高
    assert _classify_vol(30, 50, 30) == VolState.QUIET          # 安静
    assert _classify_vol(50, 50, 50) == VolState.NORMAL_VOL


def test_move_state_requires_amp_confirmation():
    """只有 change_rank 极端但 amp_rank 不够 → MIXED_MOVE，避免低波动幣误判。"""
    assert _classify_move(1.0, 96, 50) == MoveState.MIXED_MOVE   # amp 不够
    assert _classify_move(1.0, 96, 86) == MoveState.UP_EXTREME
    assert _classify_move(1.0, 86, 70) == MoveState.UP_IMPULSE
    assert _classify_move(-1.0, 4, 86) == MoveState.DOWN_EXTREME
    assert _classify_move(-1.0, 14, 70) == MoveState.DOWN_IMPULSE
    assert _classify_move(0.0, 50, 30) == MoveState.QUIET_MOVE


def test_location_state_buckets():
    assert _classify_location(1.10) == LocationState.OUTSIDE_UP
    assert _classify_location(0.90) == LocationState.UPPER_STRETCHED
    assert _classify_location(0.70) == LocationState.MID_HIGH
    assert _classify_location(0.50) == LocationState.MID
    assert _classify_location(0.25) == LocationState.MID_LOW
    assert _classify_location(0.05) == LocationState.LOWER_STRETCHED
    assert _classify_location(-0.10) == LocationState.OUTSIDE_DOWN


def test_move_direction_helper():
    assert move_direction(MoveState.UP_IMPULSE) == "up"
    assert move_direction(MoveState.UP_EXTREME) == "up"
    assert move_direction(MoveState.DOWN_IMPULSE) == "down"
    assert move_direction(MoveState.DOWN_EXTREME) == "down"
    assert move_direction(MoveState.QUIET_MOVE) is None
    assert move_direction(MoveState.MIXED_MOVE) is None


# ============================================================================
# 单元：单币级
# ============================================================================
def test_mad_state_requires_both_pct_and_rank():
    """高 rank 但绝对偏离小 → 不进 MAD_HIGH，落到 TILT 或 NEUTRAL。"""
    # rank 95 但只偏离 1.2% → 不够 MAD_HIGH（要 3%）
    assert _classify_mad_state(1.2, 95) == MadState.MAD_NEUTRAL
    # rank 95 + 偏离 6% → EXTREME
    assert _classify_mad_state(6.5, 96) == MadState.MAD_HIGH_EXTREME
    # rank 90 + 偏离 4% → HIGH
    assert _classify_mad_state(4.0, 90) == MadState.MAD_HIGH
    # rank 70 + 偏离 2% → TILT_UP
    assert _classify_mad_state(2.0, 70) == MadState.MAD_TILT_UP
    # 跌侧
    assert _classify_mad_state(-7.0, 3) == MadState.MAD_LOW_EXTREME
    assert _classify_mad_state(-4.0, 10) == MadState.MAD_LOW
    assert _classify_mad_state(-2.0, 30) == MadState.MAD_TILT_DOWN


def test_funding_state_requires_both_rate_and_rank():
    """funding 缺失 → FUNDING_UNKNOWN（不影响 INSUFFICIENT_DATA 判断）。"""
    assert _classify_funding(None, None) == FundingState.FUNDING_UNKNOWN
    assert _classify_funding(0.0003, 96) == FundingState.LONG_CROWDED_EXTREME
    assert _classify_funding(0.0001, 85) == FundingState.LONG_CROWDED
    assert _classify_funding(-0.0003, 4) == FundingState.SHORT_CROWDED_EXTREME
    assert _classify_funding(-0.0001, 15) == FundingState.SHORT_CROWDED
    assert _classify_funding(0.00005, 50) == FundingState.FUNDING_NEUTRAL


# ============================================================================
# Composite：9 个 final_state 各一个 golden case
# ============================================================================
def test_panic_down():
    p4h = _pm("4h", change_pct=-5, change_pct_rank=3, amp_pct_rank=97,
              atr_pct_rank=95, bandwidth_pct_rank=80, pctB=-0.1)
    sm = _sm(p4h=p4h, mad21_pct=-7, mad21_pct_rank=2,
             funding_rate=0.0003, funding_rate_pct_rank=96)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.PANIC_DOWN


def test_blowoff_up():
    p4h = _pm("4h", change_pct=8, change_pct_rank=98, amp_pct_rank=97,
              atr_pct_rank=95, pctB=1.10)
    sm = _sm(p4h=p4h, mad21_pct=7, mad21_pct_rank=97,
             funding_rate=0.0003, funding_rate_pct_rank=97)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.BLOWOFF_UP


def test_chaos_no_trade_via_extreme_vol_conflict():
    """4h 上、1h 下，且 4h+1h 都 EXTREME_VOL → CHAOS。"""
    p4h = _pm("4h", change_pct=3, change_pct_rank=96, amp_pct_rank=88,
              atr_pct_rank=93, pctB=0.7)
    p1h = _pm("1h", change_pct=-3, change_pct_rank=4, amp_pct_rank=92,
              atr_pct_rank=95)
    sm = _sm(p4h=p4h, p1h=p1h)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.CHAOS_NO_TRADE


def test_chaos_does_not_trigger_when_direction_is_neutral():
    """4h 上行 + 1h QUIET_MOVE 不算冲突，即使两边都 EXTREME_VOL 也不进 CHAOS。"""
    p4h = _pm("4h", change_pct=3, change_pct_rank=96, amp_pct_rank=88,
              atr_pct_rank=93, pctB=0.75)
    p1h = _pm("1h", change_pct=0.0, change_pct_rank=50, amp_pct_rank=30,
              atr_pct_rank=95)
    sm = _sm(p4h=p4h, p1h=p1h)
    c = classify_composite_state(sm)
    assert c.final_state != FinalState.CHAOS_NO_TRADE


def test_up_exhaustion():
    # 4h 在上轨 + 上行 impulse + energy 用尽 + MAD 高 + funding 拥挤 → 70+ 分
    p4h = _pm("4h", change_pct=1, change_pct_rank=88, amp_pct_rank=72,
              atr_pct_rank=60, bandwidth_pct_rank=55, pctB=0.92,
              remaining_energy_pct=-3.0, atr_pct=2.0)   # ratio = -1.5 → EXHAUSTED
    sm = _sm(p4h=p4h, mad21_pct=5, mad21_pct_rank=92,
             funding_rate=0.0001, funding_rate_pct_rank=88)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.UP_EXHAUSTION
    assert c.scores.up_exhaustion_score >= 70


def test_down_exhaustion():
    p4h = _pm("4h", change_pct=-1, change_pct_rank=12, amp_pct_rank=72,
              atr_pct_rank=60, bandwidth_pct_rank=55, pctB=0.08,
              remaining_energy_pct=-3.0, atr_pct=2.0)
    sm = _sm(p4h=p4h, mad21_pct=-5, mad21_pct_rank=8,
             funding_rate=-0.0001, funding_rate_pct_rank=12)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.DOWN_EXHAUSTION
    assert c.scores.down_exhaustion_score >= 70


def test_up_impulse_expansion():
    p4h = _pm("4h", change_pct=2, change_pct_rank=88, amp_pct_rank=75,
              atr_pct_rank=75, pctB=0.75)
    sm = _sm(p4h=p4h, mad21_pct=2, mad21_pct_rank=72,
             funding_rate=0.0001, funding_rate_pct_rank=60)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.UP_IMPULSE_EXPANSION


def test_down_impulse_expansion():
    p4h = _pm("4h", change_pct=-2, change_pct_rank=12, amp_pct_rank=75,
              atr_pct_rank=75, pctB=0.25)
    sm = _sm(p4h=p4h, mad21_pct=-2, mad21_pct_rank=28,
             funding_rate=-0.0001, funding_rate_pct_rank=40)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.DOWN_IMPULSE_EXPANSION


def test_low_vol_compression():
    p4h = _pm("4h", change_pct=0, change_pct_rank=50, amp_pct_rank=30,
              atr_pct_rank=25, bandwidth_pct_rank=15, pctB=0.5)
    sm = _sm(p4h=p4h)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.LOW_VOL_COMPRESSION


def test_normal_rotation_falls_through():
    """中位、没异常的幣 → NORMAL_ROTATION。"""
    sm = _sm()
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.NORMAL_ROTATION


def test_insufficient_data_when_required_field_missing():
    """4h.bandwidth_pct_rank 缺 → INSUFFICIENT_DATA，但 reasons 详细列出。"""
    p4h_bad = PeriodMetrics(
        timeframe="4h", open=100, high=101, low=99, close=100,
        amplitude_pct=1.0, atr_pct=2.0, remaining_energy_pct=0.5,
        amp_pct_rank=50, atr_pct_rank=50, pctB=0.5,
        bandwidth_pct=2.5, bandwidth_pct_rank=None,
        prev_close=100, change_pct=0.0, change_pct_rank=50,
    )
    sm = _sm(p4h=p4h_bad)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.INSUFFICIENT_DATA
    assert any("bandwidth_pct_rank" in r for r in c.insufficient_reasons)


def test_missing_rank_becomes_insufficient_data():
    """硬验证：任一周期的 change_pct_rank 缺 → INSUFFICIENT_DATA。
    防止 rank=None 被默默当成 0 / 50。"""
    p4h_bad = PeriodMetrics(
        timeframe="4h", open=100, high=101, low=99, close=100,
        amplitude_pct=1.0, atr_pct=2.0, remaining_energy_pct=0.5,
        amp_pct_rank=80, atr_pct_rank=80, pctB=0.7,
        bandwidth_pct=2.5, bandwidth_pct_rank=70,
        prev_close=100, change_pct=2.0, change_pct_rank=None,    # ← 缺
    )
    sm = _sm(p4h=p4h_bad)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.INSUFFICIENT_DATA
    assert "missing:4h.change_pct_rank" in c.insufficient_reasons


def test_missing_mad_rank_becomes_insufficient_data():
    """mad21_pct_rank 缺 → INSUFFICIENT_DATA。"""
    sm = _sm(mad21_pct_rank=None)
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.INSUFFICIENT_DATA
    assert "missing:mad21_pct_rank" in c.insufficient_reasons


def test_nan_required_fields_become_insufficient_data():
    """NaN 与 None 一样是缺失；不能穿透成 NORMAL_ROTATION。"""
    bad = _pm("4h", atr_pct_rank=float("nan"),
              bandwidth_pct_rank=float("nan"))
    sm = _sm(p4h=bad, mad21_pct=float("nan"),
             mad72_pct=float("nan"), mad21_pct_rank=float("nan"))
    c = classify_composite_state(sm)
    assert c.final_state == FinalState.INSUFFICIENT_DATA
    assert "missing:4h.atr_pct_rank" in c.insufficient_reasons
    assert "missing:4h.bandwidth_pct_rank" in c.insufficient_reasons
    assert "missing:mad21_pct" in c.insufficient_reasons
    assert "missing:mad72_pct" in c.insufficient_reasons
    assert "missing:mad21_pct_rank" in c.insufficient_reasons


def test_missing_funding_does_not_make_insufficient_data():
    """funding 缺 → FUNDING_UNKNOWN（不是 INSUFFICIENT_DATA）。
    funding 是软依赖，不应该让整个币失效。"""
    sm = _sm(funding_rate=None, funding_rate_pct_rank=None)
    c = classify_composite_state(sm)
    assert c.final_state != FinalState.INSUFFICIENT_DATA
    assert c.symbol_state.funding_state == FundingState.FUNDING_UNKNOWN


def test_funding_state_alone_does_not_promote_to_insufficient():
    """只有 funding 一项缺，funding_state = FUNDING_UNKNOWN 但 final_state 仍可正常分类。"""
    sm = _sm(funding_rate=None, funding_rate_pct_rank=None)
    state = classify_symbol_state(sm)
    assert state.funding_state == FundingState.FUNDING_UNKNOWN
    # 同时 mad / position 仍按各自规则分类，不被 funding 影响
    assert state.mad_state == MadState.MAD_NEUTRAL
    assert state.daily_position_state == DailyPositionState.MIDLINE


def test_nan_funding_is_unknown_not_neutral():
    """funding NaN 是缺失，不应被默默归为 FUNDING_NEUTRAL。"""
    sm = _sm(funding_rate=float("nan"), funding_rate_pct_rank=float("nan"))
    state = classify_symbol_state(sm)
    assert state.funding_state == FundingState.FUNDING_UNKNOWN


# ============================================================================
# Priority: PANIC_DOWN 优于 DOWN_EXHAUSTION（即便 down_exhaustion_score 也很高）
# ============================================================================
def test_panic_down_wins_over_down_exhaustion():
    p4h = _pm("4h", change_pct=-8, change_pct_rank=2, amp_pct_rank=97,
              atr_pct_rank=95, pctB=-0.1, remaining_energy_pct=-4, atr_pct=2)
    sm = _sm(p4h=p4h, mad21_pct=-8, mad21_pct_rank=2,
             funding_rate=0.0003, funding_rate_pct_rank=96)
    c = classify_composite_state(sm)
    # 两个都成立，但 PANIC_DOWN 优先
    assert c.final_state == FinalState.PANIC_DOWN
    assert c.scores.down_exhaustion_score >= 70   # 衰竭分依然高


def test_state_version_present():
    sm = _sm()
    c = classify_composite_state(sm)
    assert c.state_version.startswith("state_v")
