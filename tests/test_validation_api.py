"""ISSUE-03 / DRIFT-2：/api/state/validation 透传 outcome_version + 端到端 ATR pipeline。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.output.store import Store
from fx.service import ScanService
from fx.states.outcome import (LOOKAHEAD_HOURS, OUTCOME_RULE_VERSION,
                                validate_pending)
from fx.states.types import FinalState, STATE_RULE_VERSION


# -------------------- Fake provider 用于 backfill 端到端 --------------------

def _flat_bars(closes, *, start_ms=1_700_000_000_000):
    n = len(closes)
    idx = pd.to_datetime([start_ms + i * 3600_000 for i in range(n)],
                          unit="ms", utc=True)
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({
        "open": closes, "high": closes + 0.5, "low": closes - 0.5,
        "close": closes, "volume": np.ones(n),
    }, index=idx)


class _FakeProv(DataProvider):
    def __init__(self, exchange_id="okx", bars=None):
        self.exchange_id = exchange_id
        self._bars = bars

    async def fetch_top_volume(self, n): return []
    async def fetch_ohlcv(self, *a, **k): return self._bars
    async def fetch_funding_history(self, *a, **k): return []
    async def fetch_last_price(self, *a, **k): return 0.0


def _seed_snapshot(store, *, ts_ms, symbol="okx:X/USDT:USDT",
                    final_state=FinalState.UP_EXHAUSTION,
                    price=100.0, current_4h_atr_pct=None) -> int:
    with store._lock:
        cur = store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, "
            "final_state, main_tf, period_states_json, symbol_state_json, "
            "scores_json, state_version, current_4h_atr_pct, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("test", ts_ms, symbol, price, final_state, "4h",
             "{}", "{}", "{}", STATE_RULE_VERSION,
             current_4h_atr_pct, int(time.time())),
        )
        store._conn.commit()
        return cur.lastrowid


# -------------------- DRIFT-2: API 透传 outcome_version --------------------

def test_validation_api_passes_outcome_version_to_service(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app

    class _NoopProv(DataProvider):
        async def fetch_top_volume(self, n): return []
        async def fetch_ohlcv(self, *a, **k): return None
        async def fetch_funding_history(self, *a, **k): return []
        async def fetch_last_price(self, *a, **k): return 0.0

    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_NoopProv())

    captured = {}
    real = svc.get_validation_summary

    def spy(*, state_version=None, outcome_version=None, since_ms=None):
        captured["state_version"] = state_version
        captured["outcome_version"] = outcome_version
        captured["since_ms"] = since_ms
        return []

    svc.get_validation_summary = spy
    client = TestClient(create_app(svc))

    resp = client.get(
        "/api/state/validation",
        params={"state_version": "state_vXX", "outcome_version": "outcome_vYY",
                "since_ms": 12345},
    )
    assert resp.status_code == 200
    assert resp.json() == {"summary": []}
    assert captured == {
        "state_version": "state_vXX",
        "outcome_version": "outcome_vYY",
        "since_ms": 12345,
    }
    svc.get_validation_summary = real
    store.close()


def test_validation_api_optional_params_default_none(tmp_path):
    """不传任何参数 → service 收到全 None（跨版本汇总）。"""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app

    class _NoopProv(DataProvider):
        async def fetch_top_volume(self, n): return []
        async def fetch_ohlcv(self, *a, **k): return None
        async def fetch_funding_history(self, *a, **k): return []
        async def fetch_last_price(self, *a, **k): return 0.0

    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_NoopProv())
    captured = {}
    svc.get_validation_summary = lambda **kw: (captured.update(kw) or [])
    client = TestClient(create_app(svc))

    resp = client.get("/api/state/validation")
    assert resp.status_code == 200
    assert captured == {"state_version": None, "outcome_version": None,
                        "since_ms": None}
    store.close()


# -------------------- 端到端: snapshot.current_4h_atr_pct → outcome 写入 --------------------

def test_validate_pending_uses_snapshot_atr_for_thresholds(tmp_path):
    """snapshot 带 ATR=8% → 小幅 mx_dn=-2% 不应判反转（新 ATR-normalized 阈值）。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    snap_id = _seed_snapshot(store, ts_ms=ts_ms, current_4h_atr_pct=8.0)

    # 模拟未来 24h 都是平盘 + 末根稍微下挫 -2%
    closes = [100.0] * 23 + [98.0]
    provider = _FakeProv("okx", _flat_bars(closes, start_ms=ts_ms))
    now_ms = ts_ms + 30 * 3600_000

    stats = asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    assert stats["written"] == 1

    with store._lock:
        row = store._conn.execute(
            "SELECT is_up_reversal_24h, is_state_valid FROM state_outcome "
            "WHERE snapshot_id=?", (snap_id,)).fetchone()
    # ATR-normalized 阈值 = -0.5 × 8 = -4%；mx_dn=-2.5 > -4 → not valid
    assert row["is_up_reversal_24h"] == 0
    assert row["is_state_valid"] == 0
    store.close()


def test_validate_pending_low_atr_snapshot_marks_small_move_as_reversal(tmp_path):
    """ATR=1% → mx_dn=-0.8% 超过阈值 -0.5%（0.5×1），应判反转。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    snap_id = _seed_snapshot(store, ts_ms=ts_ms, current_4h_atr_pct=1.0)

    closes = [100.0] * 23 + [99.0]   # 1% 下跌 → low=98.5 → mx_dn≈-1.5
    provider = _FakeProv("okx", _flat_bars(closes, start_ms=ts_ms))
    now_ms = ts_ms + 30 * 3600_000

    stats = asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    assert stats["written"] == 1

    with store._lock:
        row = store._conn.execute(
            "SELECT is_up_reversal_24h FROM state_outcome WHERE snapshot_id=?",
            (snap_id,)).fetchone()
    assert row["is_up_reversal_24h"] == 1
    store.close()


def test_validate_pending_no_atr_falls_back_to_fixed(tmp_path):
    """snapshot 无 ATR（旧数据）→ apply_valid_flags 走固定 -2% 阈值。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    snap_id = _seed_snapshot(store, ts_ms=ts_ms, current_4h_atr_pct=None)

    # mx_dn 约 -3 → 触发固定 -2%，但若新规则按 ATR=0 fallback 也固定 -2%
    closes = [100.0] * 23 + [97.0]
    provider = _FakeProv("okx", _flat_bars(closes, start_ms=ts_ms))
    now_ms = ts_ms + 30 * 3600_000

    asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    with store._lock:
        row = store._conn.execute(
            "SELECT is_up_reversal_24h FROM state_outcome WHERE snapshot_id=?",
            (snap_id,)).fetchone()
    assert row["is_up_reversal_24h"] == 1   # 固定阈值 -2 触发
    store.close()


def test_outcome_version_is_dynamic_in_writes(tmp_path):
    """落库的 outcome_version 与 OUTCOME_RULE_VERSION（自动派生）一致。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts_ms, current_4h_atr_pct=2.0)
    provider = _FakeProv("okx", _flat_bars([100.0] * 24, start_ms=ts_ms))
    asyncio.run(validate_pending({"okx": provider}, store,
                                  ts_ms + 30 * 3600_000))
    with store._lock:
        row = store._conn.execute(
            "SELECT outcome_version FROM state_outcome").fetchone()
    assert row["outcome_version"] == OUTCOME_RULE_VERSION
    # 且格式是新派生 hash 而非旧字面量
    assert row["outcome_version"].startswith("outcome_v")
    assert len(row["outcome_version"]) == len("outcome_v") + 8
    store.close()
