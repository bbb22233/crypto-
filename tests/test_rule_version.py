"""ISSUE-02：STATE_RULE_VERSION / OUTCOME_RULE_VERSION 自动派生测试。

核心保证：
- 版本字符串格式稳定（``state_v`` / ``outcome_v`` + 8 字符 hex）
- 派生是确定性的（同输入 → 同输出，可重入）
- thresholds.py 任一常量改变 → STATE_RULE_VERSION 自动变化
- outcome.py 任一影响判定的常量改变 → OUTCOME_RULE_VERSION 自动变化
- 不影响判定的常量（如 batch size）改变 → OUTCOME_RULE_VERSION 不变
"""

from __future__ import annotations

import re

from fx.states import outcome, thresholds, types
from fx.states.outcome import OUTCOME_RULE_VERSION, _compute_outcome_version
from fx.states.types import STATE_RULE_VERSION, _compute_state_version


def test_state_version_format():
    assert re.match(r"^state_v[0-9a-f]{8}$", STATE_RULE_VERSION), STATE_RULE_VERSION


def test_outcome_version_format():
    assert re.match(r"^outcome_v[0-9a-f]{8}$", OUTCOME_RULE_VERSION), OUTCOME_RULE_VERSION


def test_state_version_deterministic():
    """连续调用同输入产生同输出，无随机性。"""
    a = _compute_state_version()
    b = _compute_state_version()
    assert a == b == STATE_RULE_VERSION


def test_outcome_version_deterministic():
    a = _compute_outcome_version()
    b = _compute_outcome_version()
    assert a == b == OUTCOME_RULE_VERSION


def test_state_version_changes_when_threshold_changes(monkeypatch):
    """改 thresholds 任一常量 → STATE_RULE_VERSION 必须变。"""
    original = _compute_state_version()
    # 改一个不会被其他测试用到的阈值
    monkeypatch.setattr(thresholds, "AMP_RANK_PANIC", 999, raising=False)
    changed = _compute_state_version()
    assert changed != original


def test_state_version_unchanged_when_private_constant_added(monkeypatch):
    """添加私有变量（_开头）或非大写变量不应触发 version 变化。"""
    original = _compute_state_version()
    monkeypatch.setattr(thresholds, "_internal_helper", 42, raising=False)
    monkeypatch.setattr(thresholds, "some_lowercase", 99, raising=False)
    assert _compute_state_version() == original


def test_outcome_version_changes_when_threshold_changes(monkeypatch):
    """改 outcome 阈值常量 → OUTCOME_RULE_VERSION 必须变。"""
    original = _compute_outcome_version()
    monkeypatch.setattr(outcome, "UP_REVERSAL_MAX_DOWN_PCT", -3.0)
    changed = _compute_outcome_version()
    assert changed != original


def test_outcome_version_unchanged_when_batch_size_changes(monkeypatch):
    """改不影响判定的常量（如 BATCH_LIMIT）→ OUTCOME_RULE_VERSION 不变。"""
    original = _compute_outcome_version()
    monkeypatch.setattr(outcome, "DEFAULT_BATCH_LIMIT", 1234)
    monkeypatch.setattr(outcome, "LOOKAHEAD_BUFFER_HOURS", 99)
    assert _compute_outcome_version() == original


def test_outcome_version_changes_when_lookahead_changes(monkeypatch):
    """LOOKAHEAD_HOURS 改变（影响取样窗口）→ OUTCOME_RULE_VERSION 必须变。"""
    original = _compute_outcome_version()
    monkeypatch.setattr(outcome, "LOOKAHEAD_HOURS", 48)
    assert _compute_outcome_version() != original


def test_outcome_version_changes_when_return_offsets_change(monkeypatch):
    original = _compute_outcome_version()
    monkeypatch.setattr(outcome, "RETURN_OFFSETS",
                        {"1h": 1, "4h": 4, "12h": 12, "24h": 24, "48h": 48})
    assert _compute_outcome_version() != original


def test_versions_are_independent(monkeypatch):
    """改 state 阈值不影响 outcome 版本，反之亦然。"""
    s_original = _compute_state_version()
    o_original = _compute_outcome_version()

    monkeypatch.setattr(thresholds, "AMP_RANK_PANIC", 999, raising=False)
    assert _compute_state_version() != s_original
    assert _compute_outcome_version() == o_original

    monkeypatch.undo()
    monkeypatch.setattr(outcome, "UP_REVERSAL_MAX_DOWN_PCT", -5.0)
    assert _compute_state_version() == s_original
    assert _compute_outcome_version() != o_original


def test_module_level_constants_match_function_call():
    """模块导入时计算的常量与重新调用函数结果一致（无懒计算 / 副作用）。"""
    from fx.states.types import STATE_RULE_VERSION as v1
    from fx.states.outcome import OUTCOME_RULE_VERSION as v2
    assert v1 == _compute_state_version()
    assert v2 == _compute_outcome_version()
