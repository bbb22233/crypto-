"""ScanService / Store 测试 —— 全离线。

旧规则引擎删了后，本文件只保留 Store/Subscription/ScanService 基础功能测试。
标签系统接入后会回来加新的 service 层测试。
"""

import asyncio
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from fx.config import Settings
from fx.data.base import DataProvider
from fx.indicators.timeframe import timeframe_seconds
from fx.output.store import Store
from fx.service import ScanService


# ----------------------------- Store -----------------------------
def test_store_subscriptions(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    assert s.add_subscription("u1", "top") is True
    assert s.add_subscription("u1", "top") is False        # 重复
    assert s.list_subscriptions("u1") == ["top"]
    assert ("u1", "top") in s.all_subscriptions()
    assert s.remove_subscription("u1", "top") is True
    assert s.list_subscriptions("u1") == []
    s.close()


def test_store_subscription_remove_uses_same_normalization_as_add(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    assert s.add_subscription("u1", "btc/usdt:usdt") is True
    assert s.list_subscriptions("u1") == ["BTC/USDT:USDT"]
    assert s.remove_subscription("u1", "btc/usdt:usdt") is True
    assert s.list_subscriptions("u1") == []
    # 普通 target 不被强制大写
    assert s.add_subscription("u1", "top") is True
    assert s.remove_subscription("u1", "top") is True
    s.close()


def test_store_result_roundtrip(tmp_path):
    s = Store(str(tmp_path / "t.db"))
    assert s.load_result() is None
    payload = {"as_of": "2026-01-01T00:00:00+00:00",
               "metrics": {"BTCUSDT": {"symbol": "BTCUSDT"}}}
    s.save_result(payload)
    assert s.load_result()["metrics"]["BTCUSDT"]["symbol"] == "BTCUSDT"
    # 覆盖更新
    s.save_result({"as_of": "later", "metrics": {}})
    assert s.load_result()["metrics"] == {}
    s.close()


# ----------------------------- ScanService -----------------------------
def _make_df(n, tf, now):
    step = timeframe_seconds(tf)
    idx = pd.to_datetime([now - timedelta(seconds=step * (n - 1 - i)) for i in range(n)], utc=True)
    close = 100 + np.arange(n) * 0.1 + np.sin(np.arange(n)) * 0.5
    return pd.DataFrame({"open": close, "high": close + 1, "low": close - 1,
                         "close": close, "volume": np.ones(n)}, index=idx)


class _Fake(DataProvider):
    async def fetch_top_volume(self, n):
        return ["AAAUSDT", "BBBUSDT"]

    async def fetch_ohlcv(self, symbol, timeframe, limit):
        return _make_df(limit, timeframe, datetime.now(timezone.utc) - timedelta(minutes=1))

    async def fetch_funding_history(self, symbol, limit):
        return list(np.linspace(-0.0002, 0.0003, limit))

    async def fetch_last_price(self, symbol):
        return 105.0


class _ClosableFake(_Fake):
    exchange_id = "fake"

    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


class _ClosableResource:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


def _service(tmp_path):
    return ScanService(Settings(), Store(str(tmp_path / "t.db")), _Fake())


def test_service_rescan_and_query(tmp_path):
    svc = _service(tmp_path)
    summary = asyncio.run(svc.rescan(symbols=["AAAUSDT", "BBBUSDT"]))
    assert "metrics" in summary
    # 落库后可查询最新
    assert svc.get_latest()["as_of"] == summary["as_of"]
    snap = svc.get_symbol("AAAUSDT")
    assert snap and "periods" in snap and "1d" in snap["periods"]


def test_service_rescan_requires_provider(tmp_path):
    svc = ScanService(Settings(), Store(str(tmp_path / "t.db")), provider=None)
    try:
        asyncio.run(svc.rescan())
        assert False, "应抛出未配置 provider 错误"
    except RuntimeError:
        pass


def test_service_subscriptions(tmp_path):
    svc = _service(tmp_path)
    assert svc.subscribe("u1", "BTC/USDT:USDT") is True
    assert svc.list_subscriptions("u1") == ["BTC/USDT:USDT"]
    assert svc.unsubscribe("u1", "BTC/USDT:USDT") is True
    assert svc.list_subscriptions("u1") == []


def test_service_close_closes_resources_once(tmp_path):
    provider = _ClosableFake()
    notifier = _ClosableResource()
    alert_router = _ClosableResource()
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, {"fake": provider},
                      notifier=notifier, alert_router=alert_router)

    asyncio.run(svc.close())
    asyncio.run(svc.close())

    assert provider.closed is True
    assert notifier.closed is True
    assert alert_router.closed is True
    assert store._closed is True
