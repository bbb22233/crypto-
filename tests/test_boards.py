"""Market Boards V1 测试。

覆盖用户硬性要求：
- 每个榜按对应 score 降序
- INSUFFICIENT_DATA 从全部榜单排除
- NORMAL_ROTATION 仅在 anomaly 榜被排除（其它榜可入）
- Top 20 限制
- snapshot 空时返回 5 个空榜（结构稳定）
- exhaustion 用 max(up, down) + 方向 tag
"""

from __future__ import annotations

import json

from fx.states.boards import (BOARD_NAMES, _exhaustion_direction,
                                _exhaustion_score, build_boards)
from fx.states.types import FinalState


def _snap(symbol, final_state, *, anomaly=0, impulse=0, mad=0,
          compression=0, up_ex=0, dn_ex=0, price=100.0,
          move_4h="MIXED_MOVE", loc_4h="MID", energy_4h="ON_SCHEDULE",
          mad_state="MAD_NEUTRAL", funding_state="FUNDING_NEUTRAL"):
    return {
        "symbol": symbol, "price": price, "final_state": final_state,
        "anomaly_score": anomaly, "impulse_score": impulse, "mad_score": mad,
        "compression_score": compression,
        "up_exhaustion_score": up_ex, "down_exhaustion_score": dn_ex,
        "period_states_json": json.dumps({"4h": {"move_state": move_4h,
                                                  "location_state": loc_4h,
                                                  "energy_state": energy_4h}}),
        "symbol_state_json": json.dumps({"mad_state": mad_state,
                                          "funding_state": funding_state}),
        "scores_json": "{}",
    }


# ============================================================================
# 1. 每个榜按对应分数降序
# ============================================================================
def test_each_board_sorted_descending():
    snaps = [
        _snap("A", FinalState.UP_IMPULSE_EXPANSION, anomaly=10, impulse=10, mad=10, compression=10),
        _snap("B", FinalState.DOWN_IMPULSE_EXPANSION, anomaly=90, impulse=90, mad=90, compression=90),
        _snap("C", FinalState.LOW_VOL_COMPRESSION, anomaly=50, impulse=50, mad=50, compression=50),
    ]
    b = build_boards(snaps)
    # 各榜首项应该是 B（最高分）
    assert b["anomaly_board"][0]["symbol"] == "B"
    assert b["impulse_board"][0]["symbol"] == "B"
    assert b["mad_board"][0]["symbol"] == "B"
    assert b["compression_board"][0]["symbol"] == "B"
    # 分数严格递减
    for name in ("anomaly_board", "impulse_board", "mad_board", "compression_board"):
        scores = [r["score"] for r in b[name]]
        assert scores == sorted(scores, reverse=True)


# ============================================================================
# 2. INSUFFICIENT_DATA 全部排除
# ============================================================================
def test_insufficient_data_excluded_from_all_boards():
    snaps = [
        _snap("INS", FinalState.INSUFFICIENT_DATA, anomaly=99, impulse=99,
              mad=99, compression=99, up_ex=99),
        _snap("OK", FinalState.UP_EXHAUSTION, anomaly=50, impulse=50,
              mad=50, compression=50, up_ex=50),
    ]
    b = build_boards(snaps)
    for name in BOARD_NAMES:
        syms = [r["symbol"] for r in b[name]]
        assert "INS" not in syms, f"INSUFFICIENT not excluded from {name}"


# ============================================================================
# 3. NORMAL_ROTATION 仅在 anomaly 被排除
# ============================================================================
def test_normal_rotation_excluded_only_from_anomaly_board():
    snaps = [
        _snap("NORM", FinalState.NORMAL_ROTATION,
              anomaly=80, impulse=80, mad=80, compression=80, up_ex=80),
    ]
    b = build_boards(snaps)
    assert b["anomaly_board"] == []                  # NORMAL 不进异常榜
    assert len(b["impulse_board"]) == 1
    assert len(b["mad_board"]) == 1
    assert len(b["compression_board"]) == 1
    assert len(b["exhaustion_board"]) == 1


# ============================================================================
# 4. Top N 限制
# ============================================================================
def test_top_n_limit_applies():
    snaps = [
        _snap(f"S{i}", FinalState.UP_IMPULSE_EXPANSION, anomaly=i, impulse=i,
               mad=i, compression=i, up_ex=i)
        for i in range(50)
    ]
    b = build_boards(snaps, top_n=20)
    for name in BOARD_NAMES:
        assert len(b[name]) == 20, f"{name} should cap at 20"


def test_top_n_can_be_overridden():
    snaps = [
        _snap(f"S{i}", FinalState.UP_IMPULSE_EXPANSION, anomaly=i, impulse=i,
               mad=i, compression=i, up_ex=i)
        for i in range(50)
    ]
    b = build_boards(snaps, top_n=5)
    assert all(len(b[n]) == 5 for n in BOARD_NAMES)


# ============================================================================
# 5. 没有 snapshot 时返回 5 个空榜（结构稳定，不报错）
# ============================================================================
def test_empty_snapshots_returns_all_empty_boards():
    b = build_boards([])
    assert set(b.keys()) == set(BOARD_NAMES)
    for name in BOARD_NAMES:
        assert b[name] == []


def test_none_snapshots_returns_all_empty_boards():
    b = build_boards(None)
    assert all(b[name] == [] for name in BOARD_NAMES)


# ============================================================================
# 6. exhaustion_board 用 max(up, down) + direction tag
# ============================================================================
def test_exhaustion_score_uses_max_of_up_down():
    snaps = [
        _snap("UP_BIG", FinalState.UP_EXHAUSTION, up_ex=85, dn_ex=10),
        _snap("DN_BIG", FinalState.DOWN_EXHAUSTION, up_ex=5, dn_ex=88),
        _snap("MID", FinalState.UP_EXHAUSTION, up_ex=50, dn_ex=50),
    ]
    b = build_boards(snaps)
    # 排序：DN_BIG(88) > UP_BIG(85) > MID(50)
    syms = [r["symbol"] for r in b["exhaustion_board"]]
    assert syms == ["DN_BIG", "UP_BIG", "MID"]


def test_exhaustion_direction_tag_correct():
    snaps = [
        _snap("U", FinalState.UP_EXHAUSTION, up_ex=80, dn_ex=20),
        _snap("D", FinalState.DOWN_EXHAUSTION, up_ex=15, dn_ex=75),
    ]
    b = build_boards(snaps)
    row_by_sym = {r["symbol"]: r for r in b["exhaustion_board"]}
    assert row_by_sym["U"]["direction"] == "up"
    assert row_by_sym["D"]["direction"] == "down"


def test_exhaustion_both_zero_returns_none_direction():
    """没有衰竭分（up=0, dn=0）的 snapshot 不应出现在 exhaustion 榜。"""
    snaps = [_snap("Z", FinalState.NORMAL_ROTATION, up_ex=0, dn_ex=0)]
    b = build_boards(snaps)
    assert b["exhaustion_board"] == []


# ============================================================================
# 7. row 字段齐全（9 项 + 可选 direction）
# ============================================================================
def test_row_contains_all_required_fields():
    snaps = [_snap("X", FinalState.UP_IMPULSE_EXPANSION, anomaly=50,
                    move_4h="UP_IMPULSE", loc_4h="MID_HIGH",
                    energy_4h="ON_SCHEDULE", mad_state="MAD_TILT_UP",
                    funding_state="LONG_CROWDED")]
    row = build_boards(snaps)["anomaly_board"][0]
    expected = {"symbol", "price", "final_state", "move_4h", "location_4h",
                "energy_4h", "mad_state", "funding_state", "score"}
    assert expected <= set(row.keys())
    assert row["move_4h"] == "UP_IMPULSE"
    assert row["mad_state"] == "MAD_TILT_UP"
    assert row["funding_state"] == "LONG_CROWDED"


def test_row_robust_against_malformed_json():
    """period_states_json / symbol_state_json 是垃圾字符串也不应该崩。"""
    snaps = [{
        "symbol": "BROKEN", "price": 100.0,
        "final_state": FinalState.UP_IMPULSE_EXPANSION,
        "anomaly_score": 30, "impulse_score": 30, "mad_score": 30,
        "compression_score": 30,
        "up_exhaustion_score": 30, "down_exhaustion_score": 30,
        "period_states_json": "{not valid json",
        "symbol_state_json": None,
        "scores_json": "{}",
    }]
    b = build_boards(snaps)
    # 不崩，且字段是 None 而不是抛 JSONDecodeError
    row = b["impulse_board"][0]
    assert row["move_4h"] is None
    assert row["mad_state"] is None
