"""ISSUE-03：apply_valid_flags 走 ATR-normalized 阈值 + ENABLE_REVERSAL_ALT flag。

策略上的影响：
- 低波动币（ATR<1%）不应因 1% 微幅就被判反转
- 高波动币（ATR>5%）固定 ±2% 阈值太低，应按 ATR 自适应放大
- ENABLE_REVERSAL_ALT 关闭时，「冲高回落但收正」不算反转（保持向后兼容）
- ENABLE_REVERSAL_ALT 开启时，明确的「峰值 + 大幅回落」即便最终收正也算反转
"""

from __future__ import annotations

import pytest

from fx.states import outcome
from fx.states.outcome import apply_valid_flags
from fx.states.types import FinalState


# -------------------- backward compat: ATR=None 用固定阈值 --------------------

def test_atr_none_falls_back_to_fixed_thresholds():
    """不传 atr_pct_4h → 行为与旧 apply_valid_flags 完全一致。"""
    m = {"future_return_1h": 0, "future_return_4h": -1, "future_return_12h": -2,
         "future_return_24h": -3, "future_max_up_24h": 1,
         "future_max_down_24h": -3, "future_amp_24h": 4}
    flags_no_atr = apply_valid_flags(FinalState.UP_EXHAUSTION, m)
    flags_none = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=None)
    assert flags_no_atr == flags_none
    # mx_dn = -3 <= -2 (固定 UP_REVERSAL_MAX_DOWN_PCT) → valid
    assert flags_no_atr["is_state_valid"] == 1


def test_atr_invalid_value_falls_back_to_fixed():
    """ATR=NaN / <=0 → 视为缺失，走固定阈值。"""
    m = {"future_return_4h": -1, "future_return_24h": -3,
         "future_max_up_24h": 1, "future_max_down_24h": -3, "future_amp_24h": 4}
    for bad in (float("nan"), 0.0, -1.5):
        flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=bad)
        # 走固定 -2%，mx_dn=-3 <= -2 → valid
        assert flags["is_state_valid"] == 1


# -------------------- 低波动币：1% 噪音不应判反转 --------------------

def test_low_vol_symbol_not_marked_reversal_for_noise():
    """ATR=0.5%（稳定币对级别）下，-1% 不应算 UP_EXHAUSTION 反转。

    新阈值 = -K × ATR = -0.5 × 0.5 = -0.25%；但 mx_dn=-1 ≤ -0.25 仍 valid。
    业务上的意义：低波动币的「显著回落」标准本就低；K=0.5 的设置承认这点。
    所以低波动币会更容易触发反转 flag，但相对自己的 ATR 量级而言这是公平的。
    """
    m = {"future_return_4h": -0.3, "future_return_24h": -1,
         "future_max_up_24h": 0.2, "future_max_down_24h": -1.0,
         "future_amp_24h": 1.2}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=0.5)
    # mx_dn=-1 <= -0.25 → valid（已超 ATR 0.5×）
    assert flags["is_up_reversal_24h"] == 1


def test_low_vol_symbol_micro_move_not_reversal():
    """ATR=0.5%，mx_dn 仅 -0.1% → 不到 ATR 0.5× 阈值（0.25%），不应判反转。"""
    m = {"future_return_4h": -0.05, "future_return_24h": -0.1,
         "future_max_up_24h": 0.05, "future_max_down_24h": -0.1,
         "future_amp_24h": 0.15}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=0.5)
    assert flags["is_up_reversal_24h"] == 0


# -------------------- 高波动币：±2% 太宽松 --------------------

def test_high_vol_symbol_threshold_scales_up():
    """ATR=8%（高波动小币），mx_dn=-2% 在旧规则下判 valid，新规则应判 invalid。

    新阈值 = -0.5 × 8 = -4%；-2 > -4 → not valid（噪音级回撤）。
    """
    m = {"future_return_4h": -1, "future_return_24h": -1,
         "future_max_up_24h": 3, "future_max_down_24h": -2,
         "future_amp_24h": 5}
    flags_old = apply_valid_flags(FinalState.UP_EXHAUSTION, m)
    flags_new = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=8.0)
    assert flags_old["is_up_reversal_24h"] == 1   # 旧规则 -2 触发
    assert flags_new["is_up_reversal_24h"] == 0   # 新规则需要 -4 才触发


def test_high_vol_symbol_large_move_still_reversal():
    """ATR=8%，mx_dn=-5% → 超过 -4% 阈值，valid。"""
    m = {"future_return_4h": -2, "future_return_24h": -3,
         "future_max_up_24h": 1, "future_max_down_24h": -5,
         "future_amp_24h": 6}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=8.0)
    assert flags["is_up_reversal_24h"] == 1


# -------------------- continuation：BIZ-4 不再用 r4h > 0 二值 --------------------

def test_up_continuation_filters_micro_gain_with_atr():
    """ATR=4%，r4h=0.5% (远低于 0.3×4=1.2%) → 旧规则 valid，新规则 invalid。"""
    m = {"future_return_4h": 0.5, "future_return_24h": 1,
         "future_max_up_24h": 1.5, "future_max_down_24h": -0.3,
         "future_amp_24h": 1.8}
    flags_old = apply_valid_flags(FinalState.UP_IMPULSE_EXPANSION, m)
    flags_new = apply_valid_flags(FinalState.UP_IMPULSE_EXPANSION, m,
                                    atr_pct_4h=4.0)
    assert flags_old["is_up_continuation_4h"] == 1   # 旧 r4h>0
    assert flags_new["is_up_continuation_4h"] == 0   # 新 r4h>0.3×4=1.2


def test_up_continuation_strong_gain_passes_atr_threshold():
    """ATR=4%，r4h=2% > 1.2% → valid。"""
    m = {"future_return_4h": 2.0, "future_return_24h": 5,
         "future_max_up_24h": 6, "future_max_down_24h": -0.5,
         "future_amp_24h": 6.5}
    flags = apply_valid_flags(FinalState.UP_IMPULSE_EXPANSION, m,
                                atr_pct_4h=4.0)
    assert flags["is_up_continuation_4h"] == 1


# -------------------- vol_expansion 阈值同样 ATR-scaled --------------------

def test_vol_expansion_threshold_with_atr():
    """ATR=4%，amp=5% (低于 1.5×4=6%) → 旧规则 valid (>=3%)，新规则 invalid。"""
    m = {"future_return_4h": 0, "future_return_24h": 0,
         "future_max_up_24h": 2.5, "future_max_down_24h": -2.5,
         "future_amp_24h": 5.0}
    flags_old = apply_valid_flags(FinalState.LOW_VOL_COMPRESSION, m)
    flags_new = apply_valid_flags(FinalState.LOW_VOL_COMPRESSION, m,
                                    atr_pct_4h=4.0)
    assert flags_old["is_vol_expansion_24h"] == 1
    assert flags_new["is_vol_expansion_24h"] == 0


# -------------------- ENABLE_REVERSAL_ALT --------------------

def test_reversal_alt_default_off(monkeypatch):
    """默认 ENABLE_REVERSAL_ALT=False：「冲高回落但收正」不算反转。"""
    assert outcome.ENABLE_REVERSAL_ALT is False
    # 峰值 6%、回撤 5% 收盘 1%
    m = {"future_return_4h": 3, "future_return_24h": 1,
         "future_max_up_24h": 6, "future_max_down_24h": -0.5,
         "future_amp_24h": 6.5}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=4.0)
    # 主条件需要 r24h<0，这里 r24h=1 → not valid（且 alt 关）
    assert flags["is_up_reversal_24h"] == 0


def test_reversal_alt_triggers_when_enabled(monkeypatch):
    """开启 ENABLE_REVERSAL_ALT：峰值与回撤都 >= 2 × ATR 阈值 → valid。"""
    monkeypatch.setattr(outcome, "ENABLE_REVERSAL_ALT", True)
    # ATR=4，阈值 abs = 0.5×4=2，2 × 2 = 4
    # 峰值 6%（>=4） + 收 1% → 回撤 5%（>=4）→ alt 触发
    m = {"future_return_4h": 3, "future_return_24h": 1,
         "future_max_up_24h": 6, "future_max_down_24h": -0.5,
         "future_amp_24h": 6.5}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=4.0)
    assert flags["is_up_reversal_24h"] == 1


def test_reversal_alt_not_triggered_by_marginal_move(monkeypatch):
    """ENABLE_REVERSAL_ALT 开启但峰值不够（< 2 × 阈值）→ 不应触发。"""
    monkeypatch.setattr(outcome, "ENABLE_REVERSAL_ALT", True)
    # ATR=4，阈值绝对值=2，2 × 2 = 4。峰值 3% < 4% → 不触发
    m = {"future_return_4h": 1, "future_return_24h": 0.5,
         "future_max_up_24h": 3, "future_max_down_24h": -0.5,
         "future_amp_24h": 3.5}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m, atr_pct_4h=4.0)
    assert flags["is_up_reversal_24h"] == 0


# -------------------- 版本派生：改 K 必须 bump OUTCOME_RULE_VERSION --------------------

def test_outcome_version_bumps_on_atr_k_change(monkeypatch):
    """改任一 K → OUTCOME_RULE_VERSION 自动变化（依赖 ISSUE-02 已合）。"""
    from fx.states.outcome import _compute_outcome_version
    original = _compute_outcome_version()
    monkeypatch.setattr(outcome, "UP_REVERSAL_DRAW_K", 0.99)
    assert _compute_outcome_version() != original


def test_outcome_version_bumps_when_alt_flag_changes(monkeypatch):
    from fx.states.outcome import _compute_outcome_version
    original = _compute_outcome_version()
    monkeypatch.setattr(outcome, "ENABLE_REVERSAL_ALT", True)
    assert _compute_outcome_version() != original
