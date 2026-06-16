"""Data Quality Remediation V1 测试。

覆盖用户硬性 6 点：
- rank 缺失 → RANK_INCOMPLETE（已存在 ≥ 7 天的 symbol）
- funding 缺失 → FUNDING_INCOMPLETE
- stale K 线 → STALE_DATA
- boards 排除 RANK_INCOMPLETE / STALE / QUARANTINED
- Discord 不推 STALE_DATA / QUARANTINED / RANK_INCOMPLETE
- System 页面 / API 暴露 quality issues
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.notify.discord import (ALERT_BLOWOFF_UP, AlertRouter,
                                 select_candidates as discord_select)
from fx.output.store import Store
from fx.service import ScanService
from fx.states.boards import build_boards
from fx.states.quality import (SymbolDataStatus, classify_symbol_quality,
                                 classify_universe_quality)
from fx.states.types import FinalState, STATE_RULE_VERSION


# ============================================================================
# 工具
# ============================================================================
def _full_metric(*, funding_rate=0.0001, funding_rank=50.0,
                  rank_value=50.0, mad21_rank=50.0):
    """构造一个所有 rank 都齐全的 metric 摘要。"""
    p = {
        "change_pct_rank": rank_value, "amp_pct_rank": rank_value,
        "atr_pct_rank": rank_value, "bandwidth_pct_rank": rank_value,
    }
    return {
        "periods": {"1h": dict(p), "4h": dict(p), "1d": dict(p)},
        "mad21_pct_rank": mad21_rank,
        "funding_rate": funding_rate,
        "funding_rate_pct_rank": funding_rank,
    }


def _seed_snap(store, *, ts_ms, symbol, anomaly=0, up_ex=0,
                final_state=FinalState.NORMAL_ROTATION):
    ps = {"1h": {}, "4h": {"move_state": "MIXED_MOVE",
                            "location_state": "MID",
                            "energy_state": "ON_SCHEDULE"}, "1d": {}}
    ss = {"mad_state": "MAD_NEUTRAL", "funding_state": "FUNDING_NEUTRAL"}
    sc = {"anomaly_score": anomaly, "impulse_score": 0, "mad_score": 0,
          "compression_score": 0, "up_exhaustion_score": up_ex,
          "down_exhaustion_score": 0}
    with store._lock:
        store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, "
            "final_state, main_tf, anomaly_score, impulse_score, "
            "compression_score, mad_score, up_exhaustion_score, "
            "down_exhaustion_score, period_states_json, symbol_state_json, "
            "scores_json, state_version, current_4h_atr_pct, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("r", ts_ms, symbol, 100.0, final_state, "4h",
             anomaly, 0, 0, 0, up_ex, 0,
             json.dumps(ps), json.dumps(ss), json.dumps(sc),
             STATE_RULE_VERSION, 2.0, int(time.time())))
        store._conn.commit()


# ============================================================================
# 1. classifier 单元
# ============================================================================
def test_data_ok_when_everything_present():
    m = _full_metric()
    now = 1_700_000_000_000
    r = classify_symbol_quality("okx:OK", m, first_seen_ms=now - 30 * 86400_000,
                                  now_ms=now)
    assert r["status"] == SymbolDataStatus.DATA_OK
    assert r["missing_fields"] == []


def test_rank_missing_old_symbol_marks_rank_incomplete():
    m = _full_metric()
    # 1h.change_pct_rank 缺失
    m["periods"]["1h"]["change_pct_rank"] = None
    now = 1_700_000_000_000
    first_seen = now - 30 * 86400_000      # 30 天前出现 → 不是 warming up
    r = classify_symbol_quality("okx:R", m, first_seen_ms=first_seen, now_ms=now)
    assert r["status"] == SymbolDataStatus.RANK_INCOMPLETE
    assert "1h.change_pct_rank" in r["missing_fields"]


def test_nan_rank_old_symbol_marks_rank_incomplete():
    """NaN rank 与 None 一样不可用。"""
    m = _full_metric()
    m["periods"]["4h"]["atr_pct_rank"] = float("nan")
    now = 1_700_000_000_000
    first_seen = now - 30 * 86400_000
    r = classify_symbol_quality("okx:NAN", m, first_seen_ms=first_seen,
                                  now_ms=now)
    assert r["status"] == SymbolDataStatus.RANK_INCOMPLETE
    assert "4h.atr_pct_rank" in r["missing_fields"]


def test_rank_missing_new_symbol_marks_warming_up():
    """同一个 rank 缺失，但是新上市（< 7 天）→ WARMING_UP 而非 RANK_INCOMPLETE。"""
    m = _full_metric()
    m["periods"]["1h"]["change_pct_rank"] = None
    now = 1_700_000_000_000
    first_seen = now - 3 * 86400_000        # 3 天前出现
    r = classify_symbol_quality("okx:W", m, first_seen_ms=first_seen, now_ms=now)
    assert r["status"] == SymbolDataStatus.WARMING_UP


def test_funding_missing_only_marks_funding_incomplete():
    m = _full_metric(funding_rate=None, funding_rank=None)
    now = 1_700_000_000_000
    r = classify_symbol_quality("okx:F", m, first_seen_ms=now - 30 * 86400_000,
                                  now_ms=now)
    assert r["status"] == SymbolDataStatus.FUNDING_INCOMPLETE


def test_nan_funding_marks_funding_incomplete():
    m = _full_metric(funding_rate=float("nan"), funding_rank=float("nan"))
    now = 1_700_000_000_000
    r = classify_symbol_quality("okx:FN", m, first_seen_ms=now - 30 * 86400_000,
                                  now_ms=now)
    assert r["status"] == SymbolDataStatus.FUNDING_INCOMPLETE


def test_rank_missing_dominates_funding_missing():
    """两者都缺 → RANK_INCOMPLETE 优先级更高（rank 是核心）。"""
    m = _full_metric(funding_rate=None, funding_rank=None)
    m["mad21_pct_rank"] = None
    now = 1_700_000_000_000
    r = classify_symbol_quality("okx:RF", m,
                                  first_seen_ms=now - 30 * 86400_000, now_ms=now)
    assert r["status"] == SymbolDataStatus.RANK_INCOMPLETE


def test_classify_universe_preserves_quarantined():
    """已 QUARANTINED 的 symbol 不会因为本轮 metric 正常就被自动解除。"""
    existing = {"okx:Q": {"status": SymbolDataStatus.QUARANTINED,
                             "first_seen_at": 1_000_000_000_000,
                             "missing_fields": []}}
    metrics = {"okx:Q": _full_metric()}
    out = classify_universe_quality(metrics, existing_quality_map=existing,
                                       now_ms=2_000_000_000_000)
    assert out["okx:Q"]["status"] == SymbolDataStatus.QUARANTINED


# ============================================================================
# 2. Store CRUD
# ============================================================================
def test_upsert_preserves_first_seen_at(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    e1 = store.upsert_symbol_quality("okx:X", "WARMING_UP",
                                       now_ms=1_000_000_000_000)
    assert e1["first_seen_at"] == 1_000_000_000_000
    # 更新（first_seen 应该保留）
    store.upsert_symbol_quality("okx:X", "DATA_OK",
                                  now_ms=1_005_000_000_000)
    got = store.fetch_symbol_quality("okx:X")
    assert got["first_seen_at"] == 1_000_000_000_000     # 不变
    assert got["updated_at"] == 1_005_000_000_000
    assert got["status"] == "DATA_OK"
    store.close()


def test_bulk_upsert_quality_preserves_first_seen_at(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.upsert_symbol_quality_many([
        {"symbol": "okx:X", "status": "WARMING_UP",
         "reason": "new", "missing_fields": ["1d"]},
        {"symbol": "okx:Y", "status": "DATA_OK",
         "missing_fields": []},
    ], now_ms=1_000_000_000_000)
    store.upsert_symbol_quality_many([
        {"symbol": "okx:X", "status": "DATA_OK",
         "reason": None, "missing_fields": []},
    ], now_ms=1_005_000_000_000)
    got = store.fetch_symbol_quality("okx:X")
    assert got["first_seen_at"] == 1_000_000_000_000
    assert got["updated_at"] == 1_005_000_000_000
    assert got["status"] == "DATA_OK"
    assert store.fetch_symbol_quality("okx:Y")["status"] == "DATA_OK"
    store.close()


def test_fetch_quality_issues_excludes_data_ok(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.upsert_symbol_quality("okx:OK", "DATA_OK")
    store.upsert_symbol_quality("okx:R", "RANK_INCOMPLETE",
                                  reason="缺 1h.change_pct_rank",
                                  missing_fields=["1h.change_pct_rank"])
    store.upsert_symbol_quality("okx:S", "STALE_DATA")
    issues = store.fetch_quality_issues()
    syms = {i["symbol"] for i in issues}
    assert syms == {"okx:R", "okx:S"}
    store.close()


def test_fetch_quality_map_returns_all(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.upsert_symbol_quality("okx:A", "DATA_OK")
    store.upsert_symbol_quality("okx:B", "STALE_DATA")
    m = store.fetch_quality_map()
    assert set(m.keys()) == {"okx:A", "okx:B"}
    store.close()


# ============================================================================
# 3. Boards 排除 RANK_INCOMPLETE / STALE / QUARANTINED
# ============================================================================
def test_boards_exclude_blocked_quality_symbols():
    snaps = [
        {"symbol": "okx:OK", "final_state": FinalState.UP_IMPULSE_EXPANSION,
         "anomaly_score": 80, "impulse_score": 80,
         "period_states_json": "{}", "symbol_state_json": "{}"},
        {"symbol": "okx:BAD", "final_state": FinalState.UP_IMPULSE_EXPANSION,
         "anomaly_score": 85, "impulse_score": 85,
         "period_states_json": "{}", "symbol_state_json": "{}"},
        {"symbol": "okx:STALE", "final_state": FinalState.UP_IMPULSE_EXPANSION,
         "anomaly_score": 75, "impulse_score": 75,
         "period_states_json": "{}", "symbol_state_json": "{}"},
        {"symbol": "okx:Q", "final_state": FinalState.UP_IMPULSE_EXPANSION,
         "anomaly_score": 70, "impulse_score": 70,
         "period_states_json": "{}", "symbol_state_json": "{}"},
    ]
    qm = {
        "okx:OK": {"status": "DATA_OK"},
        "okx:BAD": {"status": "RANK_INCOMPLETE"},
        "okx:STALE": {"status": "STALE_DATA"},
        "okx:Q": {"status": "QUARANTINED"},
    }
    b = build_boards(snaps, top_n=10, quality_map=qm)
    syms = {r["symbol"] for r in b["anomaly_board"]}
    assert syms == {"okx:OK"}
    # FUNDING_INCOMPLETE 不阻塞
    qm["okx:STALE"] = {"status": "FUNDING_INCOMPLETE"}
    b2 = build_boards(snaps, top_n=10, quality_map=qm)
    syms2 = {r["symbol"] for r in b2["anomaly_board"]}
    assert "okx:STALE" in syms2


def test_board_row_carries_data_quality_status():
    """看板可以读取 data_quality_status 显示 chip。"""
    snaps = [{"symbol": "okx:F", "final_state": FinalState.UP_IMPULSE_EXPANSION,
              "anomaly_score": 80,
              "period_states_json": "{}", "symbol_state_json": "{}"}]
    qm = {"okx:F": {"status": "FUNDING_INCOMPLETE"}}
    b = build_boards(snaps, top_n=10, quality_map=qm)
    row = b["anomaly_board"][0]
    assert row["data_quality_status"] == "FUNDING_INCOMPLETE"


def test_warming_up_can_appear_in_boards_if_score_positive():
    """WARMING_UP 不在阻塞集；如果碰巧有正分数可以上榜（带 chip）。"""
    snaps = [{"symbol": "okx:W", "final_state": FinalState.UP_IMPULSE_EXPANSION,
              "anomaly_score": 70,
              "period_states_json": "{}", "symbol_state_json": "{}"}]
    qm = {"okx:W": {"status": "WARMING_UP"}}
    b = build_boards(snaps, top_n=10, quality_map=qm)
    assert b["anomaly_board"][0]["symbol"] == "okx:W"
    assert b["anomaly_board"][0]["data_quality_status"] == "WARMING_UP"


# ============================================================================
# 4. Discord 不推 STALE / QUARANTINED / RANK_INCOMPLETE
# ============================================================================
def test_discord_select_excludes_blocked_quality():
    snaps = [
        {"symbol": "okx:GOOD", "final_state": FinalState.BLOWOFF_UP},
        {"symbol": "okx:STALE", "final_state": FinalState.BLOWOFF_UP},
        {"symbol": "okx:BAD", "final_state": FinalState.PANIC_DOWN},
    ]
    qm = {
        "okx:STALE": {"status": "STALE_DATA"},
        "okx:BAD": {"status": "RANK_INCOMPLETE"},
    }
    cand = discord_select(snaps, {"anomaly_board": [], "exhaustion_board": []},
                           quality_map=qm)
    assert "okx:GOOD" in cand
    assert "okx:STALE" not in cand
    assert "okx:BAD" not in cand


def test_discord_funding_incomplete_still_pushed_with_note():
    """FUNDING_INCOMPLETE 仍推送，但 candidate 带 quality_note。"""
    snaps = [{"symbol": "okx:F", "final_state": FinalState.BLOWOFF_UP}]
    qm = {"okx:F": {"status": "FUNDING_INCOMPLETE"}}
    cand = discord_select(snaps, {"anomaly_board": [], "exhaustion_board": []},
                           quality_map=qm)
    assert "okx:F" in cand
    assert cand["okx:F"]["quality_note"] == "FUNDING_INCOMPLETE"


def test_alert_router_dispatch_blocks_stale_symbol(tmp_path):
    """端到端：STALE_DATA 的 symbol 即便触发 BLOWOFF_UP 也不发到 webhook。"""
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed_snap(store, ts_ms=now, symbol="okx:STALE",
                final_state=FinalState.BLOWOFF_UP, anomaly=80)
    store.upsert_symbol_quality("okx:STALE", "STALE_DATA",
                                  reason="超过阈值未刷新", now_ms=now)

    class _Cap:
        def __init__(self): self.sent = []
        async def send(self, t): self.sent.append(t)

    notif = _Cap()
    router = AlertRouter(store, "http://hook", notifier=notif,
                          clock=lambda: now)
    asyncio.run(router.dispatch())
    assert notif.sent == []                              # 完全没推
    store.close()


def test_alert_router_funding_incomplete_appears_in_payload(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed_snap(store, ts_ms=now, symbol="okx:F",
                final_state=FinalState.BLOWOFF_UP, anomaly=80)
    store.upsert_symbol_quality("okx:F", "FUNDING_INCOMPLETE",
                                  now_ms=now)

    class _Cap:
        def __init__(self): self.sent = []
        async def send(self, t): self.sent.append(t)

    notif = _Cap()
    router = AlertRouter(store, "http://hook", notifier=notif,
                          clock=lambda: now)
    asyncio.run(router.dispatch())
    assert len(notif.sent) == 1
    assert "资金费率不足" in notif.sent[0]
    store.close()


# ============================================================================
# 5. Service _refresh_data_quality 端到端：STALE 自动标
# ============================================================================
class _Fake(DataProvider):
    async def fetch_top_volume(self, n): return []
    async def fetch_ohlcv(self, *a, **kw): return None
    async def fetch_funding_history(self, *a): return []
    async def fetch_last_price(self, *a): return 0.0


def test_service_refresh_marks_stale_for_symbols_dropped_from_scan(tmp_path):
    """症状：曾扫到 okx:OLD（DATA_OK），下一轮 universe 缩水，OLD 没扫到。
    超过 stale_threshold 后该 symbol 被标 STALE_DATA。"""
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    t0 = 1_000_000_000_000
    # 第 1 轮：OLD 在质量表里 DATA_OK
    store.upsert_symbol_quality("okx:OLD", "DATA_OK", now_ms=t0)
    # 第 2 轮：5 小时后 OLD 没扫到（>3h 阈值）
    summary = {"metrics": {"okx:NEW": _full_metric()}}
    t1 = t0 + 5 * 3600_000
    svc._refresh_data_quality(summary, now_ms=t1)
    q_old = store.fetch_symbol_quality("okx:OLD")
    assert q_old["status"] == "STALE_DATA"
    # NEW 是新 symbol，rank 完整但首次出现 → DATA_OK
    q_new = store.fetch_symbol_quality("okx:NEW")
    assert q_new["status"] == "DATA_OK"
    store.close()


def test_service_refresh_preserves_quarantined(tmp_path):
    """已 QUARANTINED 的 symbol 即便本轮 metric 完整也不会自动恢复。"""
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    t0 = 1_000_000_000_000
    store.upsert_symbol_quality("okx:Q", "QUARANTINED",
                                  reason="人工隔离", now_ms=t0)
    summary = {"metrics": {"okx:Q": _full_metric()}}
    svc._refresh_data_quality(summary, now_ms=t0 + 60_000)
    assert store.fetch_symbol_quality("okx:Q")["status"] == "QUARANTINED"
    store.close()


# ============================================================================
# 6. System 页面 API 暴露 quality issues
# ============================================================================
def test_api_system_quality_returns_non_ok_symbols(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    monkeypatch.delenv("FX_API_KEY", raising=False)
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    store.upsert_symbol_quality("okx:R", "RANK_INCOMPLETE",
                                  reason="缺 1h.change_pct_rank")
    store.upsert_symbol_quality("okx:OK", "DATA_OK")
    client = TestClient(create_app(svc))
    r = client.get("/api/system/quality")
    assert r.status_code == 200
    items = r.json()["items"]
    syms = {i["symbol"] for i in items}
    assert syms == {"okx:R"}
    store.close()
