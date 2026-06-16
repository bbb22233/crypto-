"""Health/readiness API smoke tests."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.output.store import Store
from fx.service import ScanService


class _Fake(DataProvider):
    async def fetch_top_volume(self, n):
        return []

    async def fetch_ohlcv(self, symbol, timeframe, limit, since=None):
        return None

    async def fetch_funding_history(self, symbol, limit):
        return []

    async def fetch_last_price(self, symbol):
        return 0.0


def _client(service):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app

    return TestClient(create_app(service))


def _service(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    return store, ScanService(Settings(), store, provider=_Fake())


def _metric():
    ranks = {
        "change_pct_rank": 50,
        "amp_pct_rank": 50,
        "atr_pct_rank": 50,
        "bandwidth_pct_rank": 50,
    }
    return {
        "funding_rate": 0.0001,
        "funding_rate_pct_rank": 50,
        "mad21_pct_rank": 50,
        "periods": {
            "1h": dict(ranks),
            "4h": dict(ranks),
            "1d": {**ranks, "close": 100.0},
        },
    }


def _seed_ready(store):
    now = datetime.now(timezone.utc)
    timestamp_ms = int(now.timestamp() * 1000)
    summary = {
        "as_of": now.isoformat(),
        "metrics": {"okx:X/USDT:USDT": _metric()},
        "state_counts": {"NORMAL_ROTATION": 1},
    }
    store.save_result(summary)
    store.save_snapshots("ready", timestamp_ms, [{
        "symbol": "okx:X/USDT:USDT",
        "price": 100.0,
        "final_state": "NORMAL_ROTATION",
        "main_tf": "4h",
        "scores": {},
        "period_states_json": json.dumps({}),
        "symbol_state_json": json.dumps({}),
        "scores_json": json.dumps({}),
        "state_version": "state_v1.0.0",
        "current_4h_atr_pct": 2.0,
    }])


def test_healthz_returns_ok(tmp_path):
    store, service = _service(tmp_path)
    client = _client(service)

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    store.close()


def test_readyz_returns_503_before_first_scan(tmp_path):
    store, service = _service(tmp_path)
    client = _client(service)

    response = client.get("/readyz")

    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert body["checks"]["db"]["ok"] is True
    assert body["checks"]["latest_scan"]["ok"] is False
    store.close()


def test_readyz_returns_ok_with_fresh_scan(tmp_path):
    store, service = _service(tmp_path)
    _seed_ready(store)
    client = _client(service)

    response = client.get("/readyz")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["checks"]["latest_scan"]["snapshot_total"] == 1
    assert body["checks"]["data_quality"]["ok"] is True
    store.close()


def test_readyz_allows_non_blocking_data_quality_degradation(tmp_path):
    store, service = _service(tmp_path)
    now = datetime.now(timezone.utc).isoformat()
    service.get_system_status = lambda: {
        "last_scan_at": now,
        "snapshot_total": 195,
        "data_quality": {
            "ok": False,
            "checks": {
                "snapshot_freshness": {"ok": True},
                "stale_klines": {"ok": True},
                "insufficient_data": {"ok": False, "ratio": 0.179},
                "rank_missing": {"ok": False, "ratio": 0.056},
            },
        },
    }
    client = _client(service)

    response = client.get("/readyz")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["checks"]["data_freshness"]["ok"] is True
    assert body["checks"]["data_quality"]["ok"] is False
    assert body["checks"]["data_quality"]["blocking"] is False
    store.close()
