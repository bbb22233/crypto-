"""Single Symbol Drilldown V1 测试。

覆盖用户硬性要求：
- detail API 返回最新 snapshot
- history 按时间升序
- board membership rank 正确
- symbol 不存在返回 404 或 empty detail
- state_path 去重连续相同 state
- history_hours 限制有效
"""

from __future__ import annotations

import json
import time

import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.output.store import Store
from fx.service import ScanService
from fx.states.types import FinalState, STATE_RULE_VERSION


class _Fake(DataProvider):
    async def fetch_top_volume(self, n): return []
    async def fetch_ohlcv(self, *a, **kw): return None
    async def fetch_funding_history(self, *a): return []
    async def fetch_last_price(self, *a): return 0.0


def _seed(store, *, ts_ms, symbol, final_state=FinalState.NORMAL_ROTATION,
          price=100.0, anomaly=0.0, impulse=0.0, mad=0.0, compression=0.0,
          up_ex=0.0, dn_ex=0.0,
          p4h_move="MIXED_MOVE", p4h_loc="MID", p4h_energy="ON_SCHEDULE",
          mad_state="MAD_NEUTRAL", funding_state="FUNDING_NEUTRAL",
          state_version=STATE_RULE_VERSION) -> int:
    period_states = {
        "1h": {"timeframe": "1h", "vol_state": "NORMAL_VOL",
                "move_state": "MIXED_MOVE", "location_state": "MID",
                "energy_state": "ON_SCHEDULE", "move_direction": None},
        "4h": {"timeframe": "4h", "vol_state": "NORMAL_VOL",
                "move_state": p4h_move, "location_state": p4h_loc,
                "energy_state": p4h_energy, "move_direction": None},
        "1d": {"timeframe": "1d", "vol_state": "NORMAL_VOL",
                "move_state": "MIXED_MOVE", "location_state": "MID",
                "energy_state": "ON_SCHEDULE", "move_direction": None},
    }
    symbol_state = {"daily_position_state": "MIDLINE",
                     "mad_state": mad_state,
                     "mad72_context": "MA72_NEUTRAL",
                     "funding_state": funding_state}
    scores = {"anomaly_score": anomaly, "impulse_score": impulse,
               "mad_score": mad, "compression_score": compression,
               "up_exhaustion_score": up_ex, "down_exhaustion_score": dn_ex}
    with store._lock:
        cur = store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, "
            "final_state, main_tf, anomaly_score, impulse_score, compression_score, "
            "mad_score, up_exhaustion_score, down_exhaustion_score, "
            "period_states_json, symbol_state_json, scores_json, "
            "state_version, current_4h_atr_pct, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("r", ts_ms, symbol, price, final_state, "4h",
             anomaly, impulse, compression, mad, up_ex, dn_ex,
             json.dumps(period_states), json.dumps(symbol_state), json.dumps(scores),
             state_version, 2.5, int(time.time())),
        )
        store._conn.commit()
        return cur.lastrowid


def _svc(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    return s, ScanService(Settings(), s, provider=_Fake())


# ============================================================================
# 1. detail API 返回最新 snapshot
# ============================================================================
def test_detail_returns_latest_snapshot(tmp_path):
    store, svc = _svc(tmp_path)
    now = int(time.time() * 1000)
    _seed(store, ts_ms=now - 5_000, symbol="okx:X",
           final_state=FinalState.NORMAL_ROTATION, price=100.0, anomaly=10)
    _seed(store, ts_ms=now - 2_000, symbol="okx:X",
           final_state=FinalState.UP_IMPULSE_EXPANSION, price=105.0, anomaly=55)
    _seed(store, ts_ms=now - 100, symbol="okx:X",
           final_state=FinalState.BLOWOFF_UP, price=110.0, anomaly=85)

    d = svc.get_symbol_detail("okx:X")
    assert d is not None
    assert d["latest"]["final_state"] == FinalState.BLOWOFF_UP
    assert d["latest"]["scores"]["anomaly_score"] == 85
    assert d["latest"]["price"] == 110.0
    store.close()


def test_detail_includes_decoded_period_and_symbol_states(tmp_path):
    """latest.period_states / symbol_state 应该是已解析的 dict（而非 JSON 字符串）。"""
    store, svc = _svc(tmp_path)
    _seed(store, ts_ms=int(time.time() * 1000), symbol="okx:DEC",
           p4h_move="UP_EXTREME", p4h_loc="OUTSIDE_UP",
           mad_state="MAD_HIGH_EXTREME", funding_state="LONG_CROWDED")
    d = svc.get_symbol_detail("okx:DEC")
    assert isinstance(d["latest"]["period_states"], dict)
    assert d["latest"]["period_states"]["4h"]["move_state"] == "UP_EXTREME"
    assert d["latest"]["symbol_state"]["mad_state"] == "MAD_HIGH_EXTREME"
    assert d["latest"]["symbol_state"]["funding_state"] == "LONG_CROWDED"
    store.close()


# ============================================================================
# 2. history 按时间升序
# ============================================================================
def test_history_sorted_ascending(tmp_path):
    store, svc = _svc(tmp_path)
    now = int(time.time() * 1000)
    # 故意乱序插入
    for offset in (-1_000, -5_000, -3_000):
        _seed(store, ts_ms=now + offset, symbol="okx:H", price=100 + offset)
    d = svc.get_symbol_detail("okx:H")
    timestamps = [h["timestamp"] for h in d["history"]]
    assert timestamps == sorted(timestamps), f"history 应升序，实际 {timestamps}"
    store.close()


# ============================================================================
# 3. state_path 去重连续相同 state
# ============================================================================
def test_state_path_dedupes_consecutive_same_states(tmp_path):
    store, svc = _svc(tmp_path)
    now = int(time.time() * 1000)
    seq = [
        (FinalState.NORMAL_ROTATION, -7_000),
        (FinalState.NORMAL_ROTATION, -6_000),         # 重复
        (FinalState.LOW_VOL_COMPRESSION, -5_000),
        (FinalState.LOW_VOL_COMPRESSION, -4_000),     # 重复
        (FinalState.LOW_VOL_COMPRESSION, -3_000),     # 重复
        (FinalState.UP_IMPULSE_EXPANSION, -2_000),
        (FinalState.UP_EXHAUSTION, -1_000),
    ]
    for st, off in seq:
        _seed(store, ts_ms=now + off, symbol="okx:P", final_state=st)
    d = svc.get_symbol_detail("okx:P")
    path = [p["final_state"] for p in d["state_path"]]
    assert path == [FinalState.NORMAL_ROTATION,
                     FinalState.LOW_VOL_COMPRESSION,
                     FinalState.UP_IMPULSE_EXPANSION,
                     FinalState.UP_EXHAUSTION]
    store.close()


# ============================================================================
# 4. board membership rank 正确
# ============================================================================
def test_board_membership_rank_matches_actual_position(tmp_path):
    """在同一时刻 3 个 symbol，anomaly 80/50/10 → rank 1/2/—（COLD 是 NORMAL 排除）。"""
    store, svc = _svc(tmp_path)
    now = int(time.time() * 1000)
    _seed(store, ts_ms=now, symbol="okx:HOT",
           final_state=FinalState.BLOWOFF_UP, anomaly=80, impulse=80)
    _seed(store, ts_ms=now, symbol="okx:WARM",
           final_state=FinalState.UP_EXHAUSTION, anomaly=50, impulse=30)
    _seed(store, ts_ms=now, symbol="okx:COLD",
           final_state=FinalState.NORMAL_ROTATION, anomaly=10, impulse=10)

    hot = svc.get_symbol_detail("okx:HOT")
    assert hot["board_membership"]["anomaly_board"]["rank"] == 1
    assert hot["board_membership"]["anomaly_board"]["score"] == 80

    warm = svc.get_symbol_detail("okx:WARM")
    assert warm["board_membership"]["anomaly_board"]["rank"] == 2

    # COLD 是 NORMAL_ROTATION → 异常榜排除（rank=None）
    cold = svc.get_symbol_detail("okx:COLD")
    assert cold["board_membership"]["anomaly_board"]["rank"] is None
    # COLD 可入 mad/compression 等榜，但 score=10 也很低 → 取决于其他 symbols
    store.close()


def test_board_membership_includes_direction_for_exhaustion(tmp_path):
    store, svc = _svc(tmp_path)
    now = int(time.time() * 1000)
    _seed(store, ts_ms=now, symbol="okx:UP",
           final_state=FinalState.UP_EXHAUSTION, up_ex=80, dn_ex=20)
    _seed(store, ts_ms=now, symbol="okx:DN",
           final_state=FinalState.DOWN_EXHAUSTION, up_ex=15, dn_ex=75)
    up_d = svc.get_symbol_detail("okx:UP")
    dn_d = svc.get_symbol_detail("okx:DN")
    assert up_d["board_membership"]["exhaustion_board"]["direction"] == "up"
    assert dn_d["board_membership"]["exhaustion_board"]["direction"] == "down"
    store.close()


# ============================================================================
# 5. 不存在的 symbol 返回 None
# ============================================================================
def test_detail_returns_none_for_unknown_symbol(tmp_path):
    store, svc = _svc(tmp_path)
    _seed(store, ts_ms=int(time.time() * 1000), symbol="okx:EXISTS")
    assert svc.get_symbol_detail("okx:NOTHERE") is None
    store.close()


def test_detail_no_history_returns_none(tmp_path):
    """空 store → None（不抛错）。"""
    store, svc = _svc(tmp_path)
    assert svc.get_symbol_detail("okx:WHATEVER") is None
    store.close()


# ============================================================================
# 6. history_hours 限制
# ============================================================================
def test_history_hours_window_filters_old_snapshots(tmp_path):
    """history_hours=24 → 超过 24h 的 snapshot 不应在 history 里。"""
    store, svc = _svc(tmp_path)
    now = int(time.time() * 1000)
    _seed(store, ts_ms=now - 100 * 3600_000, symbol="okx:OLD")   # 100h 前
    _seed(store, ts_ms=now - 10 * 3600_000, symbol="okx:OLD")    # 10h 前
    _seed(store, ts_ms=now - 1_000, symbol="okx:OLD")             # 几秒前

    d24 = svc.get_symbol_detail("okx:OLD", history_hours=24)
    assert len(d24["history"]) == 2

    d72 = svc.get_symbol_detail("okx:OLD", history_hours=72)
    assert len(d72["history"]) == 2

    d168 = svc.get_symbol_detail("okx:OLD", history_hours=168)
    assert len(d168["history"]) == 3
    store.close()


# ============================================================================
# 7. FastAPI 端点 404 行为
# ============================================================================
def test_symbol_detail_api_returns_404_for_unknown(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store, svc = _svc(tmp_path)
    client = TestClient(create_app(svc))
    r = client.get("/api/symbol-detail", params={"symbol": "okx:NOPE"})
    assert r.status_code == 404
    store.close()


def test_symbol_detail_api_returns_200_for_known(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store, svc = _svc(tmp_path)
    _seed(store, ts_ms=int(time.time() * 1000), symbol="okx:KNOWN",
           final_state=FinalState.UP_EXHAUSTION, up_ex=80)
    client = TestClient(create_app(svc))
    # 用 query param 传 symbol（含 / 和 : 也安全）
    r = client.get("/api/symbol-detail",
                    params={"symbol": "okx:KNOWN"})
    assert r.status_code == 200
    d = r.json()
    assert d["latest"]["final_state"] == FinalState.UP_EXHAUSTION
    assert "board_membership" in d
    store.close()


def test_symbol_detail_api_handles_complex_symbol_with_slash_and_colon(tmp_path):
    """okx:BTC/USDT:USDT 含 / 和 : 也能通过 query param 取到。"""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store, svc = _svc(tmp_path)
    sym = "okx:BTC/USDT:USDT"
    _seed(store, ts_ms=int(time.time() * 1000), symbol=sym,
           final_state=FinalState.NORMAL_ROTATION)
    client = TestClient(create_app(svc))
    r = client.get("/api/symbol-detail", params={"symbol": sym})
    assert r.status_code == 200
    assert r.json()["symbol"] == sym
    store.close()
