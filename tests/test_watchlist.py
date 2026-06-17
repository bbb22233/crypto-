"""Watchlist + Notes V1 测试。

覆盖用户硬性要求：
- 保存备注
- 更新状态
- 删除 watchlist
- boards 正确显示 status
- IGNORED 不触发 Discord
- IMPORTANT 可提升推送（UP/DOWN_EXHAUSTION 即便不在 Top 3 也推）
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.notify.discord import (ALERT_UP_EXHAUSTION_STATE, AlertRouter,
                                 select_candidates)
from fx.output.store import Store, WATCH_STATUS_VALUES
from fx.service import ScanService
from fx.states.boards import build_boards
from fx.states.types import FinalState, STATE_RULE_VERSION


class _Fake(DataProvider):
    async def fetch_top_volume(self, n): return []
    async def fetch_ohlcv(self, *a, **kw): return None
    async def fetch_funding_history(self, *a): return []
    async def fetch_last_price(self, *a): return 0.0


def _seed_snap(store, *, ts_ms, symbol, final_state=FinalState.NORMAL_ROTATION,
                price=100.0, anomaly=0.0, impulse=0.0, mad=0.0,
                compression=0.0, up_ex=0.0, dn_ex=0.0):
    ps = {"1h": {}, "4h": {"move_state": "MIXED_MOVE",
                            "location_state": "MID",
                            "energy_state": "ON_SCHEDULE"}, "1d": {}}
    ss = {"mad_state": "MAD_NEUTRAL", "funding_state": "FUNDING_NEUTRAL"}
    sc = {"anomaly_score": anomaly, "impulse_score": impulse, "mad_score": mad,
          "compression_score": compression, "up_exhaustion_score": up_ex,
          "down_exhaustion_score": dn_ex}
    with store._lock:
        store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, "
            "final_state, main_tf, anomaly_score, impulse_score, "
            "compression_score, mad_score, up_exhaustion_score, "
            "down_exhaustion_score, period_states_json, symbol_state_json, "
            "scores_json, state_version, current_4h_atr_pct, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("r", ts_ms, symbol, price, final_state, "4h",
             anomaly, impulse, compression, mad, up_ex, dn_ex,
             json.dumps(ps), json.dumps(ss), json.dumps(sc),
             STATE_RULE_VERSION, 2.0, int(time.time())))
        store._conn.commit()


# ============================================================================
# 1. CRUD
# ============================================================================
def test_status_enum_set():
    assert WATCH_STATUS_VALUES == {"NEW", "REVIEWED", "WATCHING",
                                     "IMPORTANT", "IGNORED"}


def test_upsert_creates_entry(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    e = s.upsert_watchlist_entry("okx:BTC", "WATCHING", note="待 4h 突破")
    assert e["status"] == "WATCHING"
    assert e["note"] == "待 4h 突破"
    assert e["tags"] == []
    got = s.get_watchlist_entry("okx:BTC")
    assert got["status"] == "WATCHING"
    s.close()


def test_upsert_updates_existing(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.upsert_watchlist_entry("okx:BTC", "NEW")
    s.upsert_watchlist_entry("okx:BTC", "IMPORTANT", note="见顶警告",
                              tags=["topping", "watch_close"])
    got = s.get_watchlist_entry("okx:BTC")
    assert got["status"] == "IMPORTANT"
    assert got["note"] == "见顶警告"
    assert got["tags"] == ["topping", "watch_close"]
    s.close()


def test_upsert_rejects_invalid_status(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    with pytest.raises(ValueError):
        s.upsert_watchlist_entry("okx:X", "BOGUS")
    s.close()


def test_list_watchlist_orders_by_updated_desc(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.upsert_watchlist_entry("okx:A", "WATCHING")
    time.sleep(0.01)
    s.upsert_watchlist_entry("okx:B", "IMPORTANT")
    items = s.list_watchlist()
    assert [i["symbol"] for i in items] == ["okx:B", "okx:A"]
    s.close()


def test_list_watchlist_filter_by_status(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.upsert_watchlist_entry("okx:A", "WATCHING")
    s.upsert_watchlist_entry("okx:B", "IGNORED")
    s.upsert_watchlist_entry("okx:C", "WATCHING")
    syms = [i["symbol"] for i in s.list_watchlist(status="WATCHING")]
    assert set(syms) == {"okx:A", "okx:C"}
    s.close()


def test_delete_watchlist_entry(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.upsert_watchlist_entry("okx:X", "IMPORTANT")
    assert s.delete_watchlist_entry("okx:X") is True
    assert s.delete_watchlist_entry("okx:X") is False
    assert s.get_watchlist_entry("okx:X") is None
    s.close()


def test_get_watchlist_map_bulk(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    s.upsert_watchlist_entry("okx:A", "WATCHING")
    s.upsert_watchlist_entry("okx:B", "IMPORTANT")
    # Whole table
    m = s.get_watchlist_map()
    assert set(m.keys()) == {"okx:A", "okx:B"}
    # 子集
    m2 = s.get_watchlist_map(["okx:A", "okx:NOT"])
    assert set(m2.keys()) == {"okx:A"}
    s.close()


# ============================================================================
# 2. Boards 显示 watchlist_status
# ============================================================================
def test_boards_decorate_rows_with_watchlist_status():
    snaps = [
        {"symbol": "okx:A", "final_state": FinalState.UP_IMPULSE_EXPANSION,
         "anomaly_score": 80, "impulse_score": 80,
         "period_states_json": "{}", "symbol_state_json": "{}"},
        {"symbol": "okx:B", "final_state": FinalState.UP_EXHAUSTION,
         "anomaly_score": 70, "up_exhaustion_score": 70,
         "period_states_json": "{}", "symbol_state_json": "{}"},
    ]
    wl = {"okx:A": {"status": "WATCHING"}, "okx:B": {"status": "IMPORTANT"}}
    b = build_boards(snaps, top_n=10, watchlist_map=wl)
    row_a = next(r for r in b["anomaly_board"] if r["symbol"] == "okx:A")
    row_b = next(r for r in b["anomaly_board"] if r["symbol"] == "okx:B")
    assert row_a["watchlist_status"] == "WATCHING"
    assert row_b["watchlist_status"] == "IMPORTANT"


def test_boards_watchlist_status_none_when_not_marked():
    snaps = [{"symbol": "okx:X", "final_state": FinalState.UP_IMPULSE_EXPANSION,
              "anomaly_score": 50, "impulse_score": 50,
              "period_states_json": "{}", "symbol_state_json": "{}"}]
    b = build_boards(snaps, top_n=10)   # 无 watchlist_map
    assert b["anomaly_board"][0]["watchlist_status"] is None


# ============================================================================
# 3. AlertRouter：IGNORED 跳过
# ============================================================================
def test_alert_router_ignores_IGNORED_symbol(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed_snap(store, ts_ms=now, symbol="okx:IGN",
                final_state=FinalState.BLOWOFF_UP, anomaly=80)
    store.upsert_watchlist_entry("okx:IGN", "IGNORED", note="假信号")
    notif = _Capture()
    router = AlertRouter(store, "http://hook", notifier=notif,
                          clock=lambda: now)
    stats = asyncio.run(router.dispatch())
    assert stats["sent"] == 0
    assert len(notif.sent) == 0
    store.close()


def test_select_candidates_skips_ignored_in_state_alerts():
    snaps = [
        {"symbol": "okx:A", "final_state": FinalState.BLOWOFF_UP},
        {"symbol": "okx:B", "final_state": FinalState.BLOWOFF_UP},
    ]
    wl = {"okx:A": {"status": "IGNORED"}}
    cand = select_candidates(snaps, {"anomaly_board": [], "exhaustion_board": []},
                              watchlist_map=wl)
    assert "okx:A" not in cand
    assert "okx:B" in cand


def test_select_candidates_skips_ignored_in_board_alerts():
    """即便上了 Top 3 异常榜，IGNORED 仍不进候选。"""
    snaps = []
    boards = {
        "anomaly_board": [{"symbol": "okx:IGN"}],
        "exhaustion_board": [],
    }
    wl = {"okx:IGN": {"status": "IGNORED"}}
    cand = select_candidates(snaps, boards, watchlist_map=wl, top_n=3)
    assert cand == {}


# ============================================================================
# 4. IMPORTANT bypass
# ============================================================================
def test_important_symbol_triggers_up_exhaustion_state_when_not_in_top3():
    """AERO 不在 exhaustion Top 3，但是 IMPORTANT 且 final_state=UP_EXHAUSTION → 推。"""
    snaps = [
        {"symbol": "okx:TOP1", "final_state": FinalState.UP_EXHAUSTION},
        {"symbol": "okx:TOP2", "final_state": FinalState.UP_EXHAUSTION},
        {"symbol": "okx:TOP3", "final_state": FinalState.UP_EXHAUSTION},
        # AERO 也是 UP_EXHAUSTION，但 exhaustion score 较低，不在 Top 3
        {"symbol": "okx:AERO", "final_state": FinalState.UP_EXHAUSTION},
    ]
    boards = {
        "anomaly_board": [],
        "exhaustion_board": [{"symbol": f"okx:TOP{i}"} for i in (1, 2, 3)],
    }
    wl = {"okx:AERO": {"status": "IMPORTANT"}}
    cand = select_candidates(snaps, boards, watchlist_map=wl, top_n=3)
    assert "okx:AERO" in cand
    # AERO 触发 alert_type 是 up_exhaustion_state
    assert ALERT_UP_EXHAUSTION_STATE in cand["okx:AERO"]["triggers"]
    # 非 IMPORTANT 的 TOP1/2/3 走 exhaustion_top（来自榜单），不带 state 别名
    assert ALERT_UP_EXHAUSTION_STATE not in cand["okx:TOP1"]["triggers"]


def test_non_important_in_up_exhaustion_only_gets_top_alert_if_in_top3():
    """不是 IMPORTANT 的 UP_EXHAUSTION 幣，只通过 exhaustion_top 上榜（要进 Top 3）。"""
    snaps = [
        {"symbol": "okx:JTO", "final_state": FinalState.UP_EXHAUSTION},
    ]
    boards = {"anomaly_board": [], "exhaustion_board": []}  # 没进任何榜
    cand = select_candidates(snaps, boards, watchlist_map={}, top_n=3)
    # JTO 不是 IMPORTANT，没在 board Top 3 → 不进候选
    assert "okx:JTO" not in cand


def test_important_does_not_unlock_normal_rotation_alerts():
    """IMPORTANT 不会让 NORMAL_ROTATION / LOW_VOL 触发推送（只限 UP/DOWN_EXHAUSTION）。"""
    snaps = [
        {"symbol": "okx:N", "final_state": FinalState.NORMAL_ROTATION},
    ]
    wl = {"okx:N": {"status": "IMPORTANT"}}
    cand = select_candidates(snaps, {"anomaly_board": [], "exhaustion_board": []},
                              watchlist_map=wl, top_n=3)
    assert "okx:N" not in cand


# ============================================================================
# 5. Service layer + symbol_detail 带 watchlist
# ============================================================================
def test_symbol_detail_includes_watchlist_entry(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    _seed_snap(store, ts_ms=int(time.time() * 1000), symbol="okx:Y",
                final_state=FinalState.UP_EXHAUSTION, up_ex=80)
    store.upsert_watchlist_entry("okx:Y", "IMPORTANT", note="重点关注")
    detail = svc.get_symbol_detail("okx:Y")
    assert detail["watchlist"]["status"] == "IMPORTANT"
    assert detail["watchlist"]["note"] == "重点关注"
    store.close()


def test_symbol_detail_watchlist_none_for_unmarked(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    _seed_snap(store, ts_ms=int(time.time() * 1000), symbol="okx:U",
                final_state=FinalState.NORMAL_ROTATION)
    detail = svc.get_symbol_detail("okx:U")
    assert detail["watchlist"] is None
    store.close()


# ============================================================================
# 6. FastAPI 端点
# ============================================================================
def _client_with_apikey(tmp_path, key="test-key", monkeypatch=None):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    if monkeypatch:
        monkeypatch.setenv("FX_API_KEY", key)
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    return TestClient(create_app(svc)), store


def test_watchlist_get_returns_empty_when_no_entries(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    c = TestClient(create_app(svc))
    r = c.get("/api/watchlist")
    assert r.status_code == 200
    assert r.json() == {"items": []}
    store.close()


def test_watchlist_put_requires_api_key(tmp_path, monkeypatch):
    """PUT/DELETE 是写操作，配置了 FX_API_KEY 时必须验证。"""
    monkeypatch.setenv("FX_API_KEY", "secret")
    c, store = _client_with_apikey(tmp_path, key="secret",
                                      monkeypatch=monkeypatch)
    r = c.put("/api/watchlist?symbol=okx:T",
               json={"status": "WATCHING"})
    assert r.status_code == 401
    r2 = c.put("/api/watchlist?symbol=okx:T",
                json={"status": "WATCHING"},
                headers={"X-API-Key": "secret"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "WATCHING"
    store.close()


def test_watchlist_put_get_delete_round_trip(tmp_path, monkeypatch):
    # SEC-1：写端点要求 FX_API_KEY；本测试配置 + 显式带 header
    monkeypatch.setenv("FX_API_KEY", "test")
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    c = TestClient(create_app(svc))
    headers = {"X-API-Key": "test"}

    sym = "okx:BTC/USDT:USDT"
    r = c.put("/api/watchlist", params={"symbol": sym},
               json={"status": "IMPORTANT", "note": "见顶警戒"},
               headers=headers)
    assert r.status_code == 200

    r = c.get("/api/watchlist")
    items = r.json()["items"]
    assert any(i["symbol"] == sym and i["status"] == "IMPORTANT" for i in items)

    r = c.delete("/api/watchlist", params={"symbol": sym}, headers=headers)
    assert r.status_code == 200
    assert r.json()["removed"] is True

    r = c.get("/api/watchlist")
    assert all(i["symbol"] != sym for i in r.json()["items"])
    store.close()


def test_watchlist_put_rejects_invalid_status(tmp_path, monkeypatch):
    # SEC-1：先過鑑權，再驗證 status 校驗
    monkeypatch.setenv("FX_API_KEY", "test")
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    c = TestClient(create_app(svc))
    r = c.put("/api/watchlist", params={"symbol": "okx:X"},
               json={"status": "BOGUS"},
               headers={"X-API-Key": "test"})
    assert r.status_code == 400
    store.close()


# Helper
class _Capture:
    def __init__(self):
        self.sent = []
    async def send(self, t): self.sent.append(t)
