"""SEC-1：FX_API_KEY 未配置时写端点 fail-closed (503)。

旧版「未配置即跳过校验」的本地友好行为在公网暴露下相当于 RCE。
本测试集锁定新行为：未配置 → 503，配置后必须带 X-API-Key 才能写。
"""

from __future__ import annotations

import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.output.store import Store
from fx.service import ScanService


class _Fake(DataProvider):
    async def fetch_top_volume(self, n): return []
    async def fetch_ohlcv(self, *a, **k): return None
    async def fetch_funding_history(self, *a, **k): return []
    async def fetch_last_price(self, *a, **k): return 0.0


def _client(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient
    from fx.output.web.app import create_app
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    return TestClient(create_app(svc)), store


WRITE_REQS = [
    ("POST", "/api/rescan", None, None),
    ("PUT", "/api/watchlist", {"symbol": "okx:X"}, {"status": "WATCHING"}),
    ("DELETE", "/api/watchlist", {"symbol": "okx:X"}, None),
    ("POST", "/api/state/run-validation", None, None),
]


@pytest.mark.parametrize("method,path,params,body", WRITE_REQS)
def test_write_endpoints_503_when_api_key_unset(tmp_path, monkeypatch,
                                                 method, path, params, body):
    monkeypatch.delenv("FX_API_KEY", raising=False)
    c, store = _client(tmp_path)
    r = c.request(method, path, params=params, json=body)
    assert r.status_code == 503, (
        f"{method} {path} 应返回 503 (写端点未配置)，实际 {r.status_code}: {r.text}")
    assert "FX_API_KEY" in r.text
    store.close()


@pytest.mark.parametrize("method,path,params,body", WRITE_REQS)
def test_write_endpoints_401_when_key_set_but_header_missing(
        tmp_path, monkeypatch, method, path, params, body):
    monkeypatch.setenv("FX_API_KEY", "real-key")
    c, store = _client(tmp_path)
    r = c.request(method, path, params=params, json=body)
    assert r.status_code == 401, (
        f"{method} {path} 应返回 401 (缺 header)，实际 {r.status_code}: {r.text}")
    store.close()


@pytest.mark.parametrize("method,path,params,body", WRITE_REQS)
def test_write_endpoints_401_when_key_mismatch(tmp_path, monkeypatch,
                                                 method, path, params, body):
    monkeypatch.setenv("FX_API_KEY", "real-key")
    c, store = _client(tmp_path)
    r = c.request(method, path, params=params, json=body,
                  headers={"X-API-Key": "wrong-key"})
    assert r.status_code == 401
    store.close()


def test_read_endpoints_open_regardless_of_api_key(tmp_path, monkeypatch):
    """GET 端点不受 FX_API_KEY 影响（公开读）。"""
    monkeypatch.delenv("FX_API_KEY", raising=False)
    c, store = _client(tmp_path)
    for path in ("/healthz", "/api/watchlist", "/api/boards",
                 "/api/system/status", "/api/system/quality",
                 "/api/state/validation", "/api/scan/latest"):
        r = c.get(path)
        # 200 或 404（latest scan 没数据）都接受，不应是 401/503
        assert r.status_code not in (401, 503), (
            f"GET {path} 不该被 SEC-1 拦截，实际 {r.status_code}")
    store.close()


def test_write_503_message_mentions_env_var(tmp_path, monkeypatch):
    """503 错误信息必须明确告诉运维要设哪个 env，否则只看 status code 找不到原因。"""
    monkeypatch.delenv("FX_API_KEY", raising=False)
    c, store = _client(tmp_path)
    r = c.post("/api/rescan")
    assert r.status_code == 503
    body = r.json()
    # FastAPI 默认 detail 字段
    assert "FX_API_KEY" in body.get("detail", ""), body
    store.close()
