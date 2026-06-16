"""ISSUE-01: scan_result + scan_snapshot 原子写入 + 写失败 system_event / /readyz 503."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.output.store import Store
from fx.service import ScanService


# -------------------- Store.transaction() 单元测试 --------------------

def test_transaction_commits_on_success(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    summary = {"as_of": "2026-01-01T00:00:00+00:00", "metrics": {}}
    rows = [_snap_row(symbol="A/USDT:USDT")]
    with store.transaction():
        store.save_result(summary)
        store.save_snapshots("r1", 1000, rows)
    # 提交后双方都可见
    assert store.load_result()["as_of"] == summary["as_of"]
    assert len(store.fetch_snapshots(limit=10)) == 1
    store.close()


def test_transaction_rollback_on_save_snapshots_failure(tmp_path):
    """save_snapshots 失败 → save_result 也回滚（事务原子性）。"""
    store = Store(str(tmp_path / "t.db"))
    # 先放一个 baseline，验证 rollback 不影响旧数据
    baseline = {"as_of": "2026-01-01T00:00:00+00:00", "metrics": {}}
    store.save_result(baseline)

    new_summary = {"as_of": "2026-01-02T00:00:00+00:00", "metrics": {}}
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.save_result(new_summary)
            raise RuntimeError("simulated snapshots failure")

    # 关键：scan_result 应仍是 baseline 的 as_of，未被新 summary 污染
    assert store.load_result()["as_of"] == baseline["as_of"]
    assert len(store.fetch_snapshots(limit=10)) == 0
    store.close()


def test_transaction_not_reentrant(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    with store.transaction():
        with pytest.raises(RuntimeError, match="not re-entrant"):
            with store.transaction():
                pass
    store.close()


def test_save_methods_outside_transaction_still_commit(tmp_path):
    """直接调用 save_* 在事务外仍各自 commit，行为无变化。"""
    store = Store(str(tmp_path / "t.db"))
    store.save_result({"as_of": "2026-01-01T00:00:00+00:00", "metrics": {}})
    store.save_snapshots("r1", 1000, [_snap_row()])
    assert store.load_result()["as_of"] == "2026-01-01T00:00:00+00:00"
    assert len(store.fetch_snapshots(limit=10)) == 1
    store.close()


# -------------------- ScanService 持久化失败 → degraded --------------------

class _FakeProvider(DataProvider):
    async def fetch_top_volume(self, n):
        return [("BTC/USDT:USDT", 1e9)]

    async def fetch_ohlcv(self, symbol, timeframe, limit, since=None):
        return None

    async def fetch_funding_history(self, symbol, limit):
        return []

    async def fetch_last_price(self, symbol):
        return 0.0


def _make_service(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_FakeProvider())
    return store, svc


def _build_summary(as_of="2026-01-02T00:00:00+00:00"):
    return {
        "as_of": as_of,
        "metrics": {"okx:X/USDT:USDT": {"periods": {"1d": {"close": 100.0}}}},
        "composites": {"okx:X/USDT:USDT": {
            "final_state": "NORMAL_ROTATION",
            "main_tf": "4h",
            "scores": {},
            "period_states": {},
            "symbol_state": {},
            "state_version": "state_vXXXXXXXX",
        }},
        "state_counts": {"NORMAL_ROTATION": 1},
    }


def _build_result_obj(summary):
    """伪造一个最小的 result 对象，包含 ``as_of`` 属性。"""
    class _R:
        as_of = datetime.fromisoformat(summary["as_of"])
    return _R()


def test_service_persist_failure_rolls_back_save_result(tmp_path):
    """模拟 save_snapshots 抛错 → save_result 不应留下新 as_of。"""
    store, svc = _make_service(tmp_path)
    baseline = _build_summary("2026-01-01T00:00:00+00:00")
    store.save_result(baseline)

    new_summary = _build_summary("2026-01-02T00:00:00+00:00")
    result = _build_result_obj(new_summary)
    run_id, ts_ms, rows = svc._build_snapshot_rows(result, new_summary)

    with patch.object(store, "save_snapshots",
                      side_effect=RuntimeError("disk full")):
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.save_result(new_summary)
                store.save_snapshots(run_id, ts_ms, rows)

    assert store.load_result()["as_of"] == baseline["as_of"]
    store.close()


def test_service_mark_degraded_writes_system_event(tmp_path):
    store, svc = _make_service(tmp_path)
    exc = RuntimeError("disk full simulation")
    svc._mark_degraded(exc, run_id="r-abc", snapshot_count=42)

    assert svc.is_degraded() is True
    info = svc.degraded_info()
    assert info is not None
    assert "disk full simulation" in info["reason"]

    events = store.list_events(level="error", limit=10)
    matching = [e for e in events if e["event_type"] == "scan_persist_failed"]
    assert len(matching) == 1
    payload = matching[0]["payload"]
    assert payload["run_id"] == "r-abc"
    assert payload["snapshot_count"] == 42
    assert payload["exc_type"] == "RuntimeError"
    store.close()


def test_service_clear_degraded_on_recovery(tmp_path):
    store, svc = _make_service(tmp_path)
    svc._mark_degraded(RuntimeError("oops"), run_id="x", snapshot_count=0)
    assert svc.is_degraded() is True
    svc._clear_degraded()
    assert svc.is_degraded() is False
    assert svc.degraded_info() is None
    store.close()


# -------------------- /readyz 503 when degraded --------------------

def test_readyz_returns_503_when_degraded(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app

    store, svc = _make_service(tmp_path)
    # 先种入一笔成功 scan 让其他 check 都过
    _seed_ready(store)
    # 制造 degraded
    svc._mark_degraded(RuntimeError("persist failed"), run_id="r1",
                       snapshot_count=10)

    client = TestClient(create_app(svc))
    resp = client.get("/readyz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["ok"] is False
    assert body["checks"]["persist"]["ok"] is False
    assert "persist failed" in (body["checks"]["persist"].get("reason") or "")
    store.close()


def test_system_status_includes_degraded_field(tmp_path):
    store, svc = _make_service(tmp_path)
    status = svc.get_system_status()
    assert "degraded" in status
    assert status["degraded"] is False
    assert status["degraded_info"] is None

    svc._mark_degraded(RuntimeError("x"), run_id="r1", snapshot_count=1)
    status2 = svc.get_system_status()
    assert status2["degraded"] is True
    assert status2["degraded_info"] is not None
    store.close()


# -------------------- 集成：真实跑一轮 rescan 后 degraded 复位 --------------------

class _OneSymbolProvider(DataProvider):
    """返回一个最小可分类的 symbol，让 _do_rescan 跑通到落库阶段。"""

    exchange_id = "okx"

    async def fetch_top_volume(self, n):
        return ["X/USDT:USDT"]

    async def fetch_ohlcv(self, symbol, timeframe, limit, since=None):
        import numpy as np
        import pandas as pd
        # 不同 timeframe 用对应 freq，让 engine 的 timeframe 推断对齐
        freq = {"1h": "1h", "4h": "4h", "1d": "1D"}.get(timeframe, "1h")
        idx = pd.date_range("2025-09-01", periods=limit or 300, freq=freq, tz="UTC")
        df = pd.DataFrame({
            "open": np.linspace(100, 110, len(idx)),
            "high": np.linspace(101, 111, len(idx)),
            "low": np.linspace(99, 109, len(idx)),
            "close": np.linspace(100, 110, len(idx)),
            "volume": np.ones(len(idx)) * 1000,
        }, index=idx)
        return df

    async def fetch_funding_history(self, symbol, limit):
        return [0.0001] * (limit or 10)

    async def fetch_last_price(self, symbol):
        return 110.0


def test_rescan_persist_failure_then_recovery(tmp_path):
    """端到端：模拟一次写失败 + 下次成功 → degraded 复位。"""
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_OneSymbolProvider())

    # 第一次跑 rescan：把 save_snapshots 替换成抛错
    original_save_snapshots = store.save_snapshots
    fail_calls = {"count": 0}

    def failing_save_snapshots(*args, **kwargs):
        fail_calls["count"] += 1
        raise RuntimeError("disk simulation")

    store.save_snapshots = failing_save_snapshots
    with pytest.raises(RuntimeError):
        asyncio.run(svc.rescan(force=True))
    assert svc.is_degraded() is True
    # save_result 也应该被回滚（load_result 仍 None）
    assert store.load_result() is None
    # system_event 记录了 scan_persist_failed
    events = store.list_events(level="error", limit=10)
    assert any(e["event_type"] == "scan_persist_failed" for e in events)

    # 恢复正确的 save_snapshots，再跑一轮
    store.save_snapshots = original_save_snapshots
    summary = asyncio.run(svc.rescan(force=True))
    assert svc.is_degraded() is False
    assert summary is not None
    assert store.load_result() is not None
    store.close()


# -------------------- helpers --------------------

def _snap_row(symbol="A/USDT:USDT"):
    return {
        "symbol": symbol,
        "price": 100.0,
        "final_state": "NORMAL_ROTATION",
        "main_tf": "4h",
        "scores": {},
        "period_states_json": json.dumps({}),
        "symbol_state_json": json.dumps({}),
        "scores_json": json.dumps({}),
        "state_version": "state_vXXXXXXXX",
        "current_4h_atr_pct": 2.0,
    }


def _seed_ready(store):
    """复制 test_web_health 的 seed，确保 db/latest_scan/data_freshness 都过。"""
    now = datetime.now(timezone.utc)
    timestamp_ms = int(now.timestamp() * 1000)
    metric = {
        "funding_rate": 0.0001,
        "funding_rate_pct_rank": 50,
        "mad21_pct_rank": 50,
        "periods": {
            "1h": {"change_pct_rank": 50, "amp_pct_rank": 50,
                    "atr_pct_rank": 50, "bandwidth_pct_rank": 50},
            "4h": {"change_pct_rank": 50, "amp_pct_rank": 50,
                    "atr_pct_rank": 50, "bandwidth_pct_rank": 50},
            "1d": {"change_pct_rank": 50, "amp_pct_rank": 50,
                    "atr_pct_rank": 50, "bandwidth_pct_rank": 50,
                    "close": 100.0},
        },
    }
    summary = {
        "as_of": now.isoformat(),
        "metrics": {"okx:X/USDT:USDT": metric},
        "state_counts": {"NORMAL_ROTATION": 1},
    }
    store.save_result(summary)
    store.save_snapshots("ready", timestamp_ms, [_snap_row("okx:X/USDT:USDT")])
