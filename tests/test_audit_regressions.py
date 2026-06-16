"""审计修复后的回归测试（T1–T4）。

覆盖之前的测试盲区，防止 C1/C2/M3、H4、H3、H1 复现。
"""

import asyncio
from datetime import datetime, timedelta, timezone

import math
import numpy as np
import pandas as pd
import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.data.cache import KlineCache
from fx.indicators import bollinger, engine
from fx.indicators.timeframe import timeframe_seconds
from fx.scanner import batch


UTC = timezone.utc


# ----------------------------- T1：未收线 K 不污染 rank -----------------------------
def _frame(closes, *, end: datetime, tf: str, h_spread=1.0, l_spread=1.0):
    step = timeframe_seconds(tf)
    n = len(closes)
    idx = pd.to_datetime([end - timedelta(seconds=step * (n - 1 - i)) for i in range(n)], utc=True)
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({
        "open": closes,
        "high": closes + h_spread,
        "low": closes - l_spread,
        "close": closes,
        "volume": np.ones(n),
    }, index=idx)


def test_unclosed_kline_rank_uses_closed_series():
    """未收线 K（振幅极小）不参与 rank 计算。

    构造：100 根 K，其中倒数第二根（即「刚收线」那根）有明显放大的振幅，
    末根是刚开盘 10 秒的未收线 K（振幅 ≈0）。如果实现把未收线 K 也丢进
    percentile_rank，rank 会 ≈0；正确实现应基于已收线序列，让「最近收线
    那根的高振幅」反映到 rank 上 → 较高分位。
    """
    settings = Settings()
    tf = "1h"
    # 100 根 stationary 价格（amplitude 约 1%）+ 倒数第二根放大到 amplitude≈5%
    closes = [100.0] * 100
    now = datetime(2026, 6, 16, 5, 0, 10, tzinfo=UTC)
    end = now.replace(minute=0, second=0)
    df = _frame(closes, end=end, tf=tf, h_spread=0.5, l_spread=0.5)
    # 倒数第二根：异常放大的振幅（恰好「刚收线」那根）
    df.iloc[-2, df.columns.get_loc("high")] = 105.0
    df.iloc[-2, df.columns.get_loc("low")] = 95.0
    # 末根：未收线，几乎平的现价
    df.iloc[-1, df.columns.get_loc("high")] = 100.05
    df.iloc[-1, df.columns.get_loc("low")] = 99.95
    df.iloc[-1, df.columns.get_loc("close")] = 100.0

    pm = engine._period_metrics(tf, df, settings, now=now)
    # 如果实现错误（拿未收线 K 的 0.1% 振幅排名）→ rank ≈ 0
    # 修复后应基于已收线的倒数第二根（5% 振幅，明显高于历史 ~1%）→ rank 接近 100
    assert pm.amp_pct_rank > 90.0, f"amp_pct_rank={pm.amp_pct_rank}（应取已收线的高振幅）"
    # close 仍是现价快照
    assert pm.close == pytest.approx(100.0)
    # prev_close = 已收线序列的末值 = 倒数第二根 close = 100.0
    assert pm.prev_close == pytest.approx(100.0)


def test_unclosed_kline_remaining_energy_uses_partial_bar():
    """剩余动能仍使用当前未收线 K（设计意图：捕捉「提前发力」）。"""
    settings = Settings()
    tf = "1h"
    closes = list(np.linspace(100, 110, 100))
    now = datetime(2026, 6, 16, 5, 30, tzinfo=UTC)  # 1h 进度 50%
    end = now.replace(minute=0, second=0)
    df = _frame(closes, end=end, tf=tf, h_spread=2.0, l_spread=2.0)

    pm = engine._period_metrics(tf, df, settings, now=now)
    # 剩余动能 = atr% × elapsed − amplitude%；不应固定为 0 或 NaN
    assert pm.remaining_energy_pct == pytest.approx(
        pm.atr_pct * 0.5 - pm.amplitude_pct, rel=1e-4)


def test_unclosed_kline_prev_close_is_last_closed():
    """prev_close 必须是真正的上一根已收线 close，realtime watch 的 anchor 用。"""
    settings = Settings()
    tf = "1d"
    closes = list(np.linspace(100, 120, 100))
    now = datetime(2026, 6, 16, 0, 0, 10, tzinfo=UTC)
    end = now.replace(hour=0, minute=0, second=0)
    df = _frame(closes, end=end, tf=tf)
    df.iloc[-1, df.columns.get_loc("close")] = 130.0  # 未收线 K 现价跳高

    pm = engine._period_metrics(tf, df, settings, now=now)
    # close 是现价快照（130）；prev_close 应取倒数第二根（已收线）的 close
    assert pm.close == pytest.approx(130.0)
    assert pm.prev_close == pytest.approx(float(df["close"].iloc[-2]))


# ----------------------------- T2：inf / 边界值 -----------------------------
def test_pct_b_returns_nan_when_band_collapses():
    """upper == lower 时 pctB 应返回 NaN，不能产生 inf 穿透规则评估。"""
    close = pd.Series([100.0] * 30)
    upper, middle, lower = bollinger.bollinger(close, period=5, std_mult=2.0)
    # 价格完全平稳 → std=0 → upper==lower
    assert upper.iloc[-1] == pytest.approx(lower.iloc[-1])
    pctb = bollinger.pct_b(close, upper, lower)
    assert math.isnan(pctb.iloc[-1])


# test_evaluator_rejects_inf 随旧规则引擎一起删了；inf 是否扩散现在仅靠源头
# bollinger.pct_b 把 0 带宽场景置 NaN（见 test_pct_b_returns_nan_when_band_collapses）。


# ----------------------------- T3：缓存间隙触发全量重拉 -----------------------------
class _StagedProvider(DataProvider):
    """每次 fetch_ohlcv 返回预设的 DataFrame 序列，便于精确控制缓存场景。"""

    def __init__(self, frames):
        self._frames = list(frames)
        self.calls = []  # [(symbol, tf, limit)]

    async def fetch_top_volume(self, n):
        return []

    async def fetch_ohlcv(self, symbol, timeframe, limit):
        self.calls.append((symbol, timeframe, limit))
        return self._frames.pop(0)

    async def fetch_funding_history(self, symbol, limit):
        return []

    async def fetch_last_price(self, symbol):
        return 0.0


def test_cache_refetches_on_gap():
    """cached 末根与 recent 首根间隔超过 1.5 个周期 → 全量重拉。"""
    tf = "1h"
    step = timedelta(hours=1)
    base = datetime(2026, 6, 16, 0, 0, tzinfo=UTC)

    # 首轮：50 根连续
    first = _frame([100 + i * 0.1 for i in range(50)],
                   end=base + step * 49, tf=tf)
    # 第二轮 recent：3 根，首根 ts 跳到 base + 100h（缺口 ~50 小时）
    recent = _frame([110, 111, 112], end=base + step * 102, tf=tf)
    # 间隙触发后会全量重拉：50 根
    refetch = _frame([200 + i * 0.1 for i in range(50)],
                     end=base + step * 102, tf=tf)

    provider = _StagedProvider([first, recent, refetch])
    cache = KlineCache(refresh_bars=3)

    df1 = asyncio.run(cache.get_window(provider, "X", tf, 50))
    assert provider.calls[-1] == ("X", tf, 50)

    df2 = asyncio.run(cache.get_window(provider, "X", tf, 50))
    # 应触发全量重拉（第二次是 refresh_bars=3，第三次才是 required=50）
    assert provider.calls[1] == ("X", tf, 3)
    assert provider.calls[2] == ("X", tf, 50)
    assert df2["close"].iloc[-1] == pytest.approx(204.9)


def test_cache_evict_not_in():
    """evict_not_in 淘汰不在 active 集合内的所有 (symbol, tf) 键。"""
    cache = KlineCache()
    cache._store[("A", "1h")] = pd.DataFrame()
    cache._store[("A", "4h")] = pd.DataFrame()
    cache._store[("B", "1h")] = pd.DataFrame()
    cache._store[("C", "1d")] = pd.DataFrame()
    removed = cache.evict_not_in({"A", "B"})
    assert removed == 1
    assert ("C", "1d") not in cache._store
    assert ("A", "1h") in cache._store


# ----------------------------- T4：rescan 锁 + 节流 -----------------------------
class _CountingFake(DataProvider):
    def __init__(self):
        self.scans = 0

    async def fetch_top_volume(self, n):
        return ["BTCUSDT"]

    async def fetch_ohlcv(self, symbol, timeframe, limit):
        self.scans += 1
        end = datetime.now(UTC) - timedelta(minutes=1)
        return _frame([100 + i * 0.1 for i in range(limit)], end=end, tf=timeframe)

    async def fetch_funding_history(self, symbol, limit):
        return list(np.linspace(-0.0002, 0.0003, limit))

    async def fetch_last_price(self, symbol):
        return 105.0


def test_rescan_throttle_reuses_summary(tmp_path):
    """同一进程内多次 rescan 在节流窗内复用 summary，只触发一次真扫描。"""
    from fx.output.store import Store
    from fx.service import ScanService

    provider = _CountingFake()
    svc = ScanService(Settings(), Store(str(tmp_path / "t.db")), provider)

    async def _five_in_parallel():
        return await asyncio.gather(*[svc.rescan() for _ in range(5)])

    asyncio.run(_five_in_parallel())
    # 1 个 symbol × 3 timeframe = 3 次 fetch_ohlcv（被节流，仅一轮真扫）
    assert provider.scans == 3, f"被节流后 ohlcv 调用应 = 3，实际 {provider.scans}"


def test_rescan_force_bypasses_throttle(tmp_path):
    """定时任务用 force=True 真扫两次。"""
    from fx.output.store import Store
    from fx.service import ScanService

    provider = _CountingFake()
    svc = ScanService(Settings(), Store(str(tmp_path / "t.db")), provider)

    async def _two_forced():
        await svc.rescan(force=True)
        await svc.rescan(force=True)

    asyncio.run(_two_forced())
    # 2 轮 × 3 timeframe = 6 次 fetch_ohlcv（force 真扫两轮）
    assert provider.scans == 6


# M7（score_agg Literal 校验）随旧规则引擎一起删了，待新标签系统接入再回归。
