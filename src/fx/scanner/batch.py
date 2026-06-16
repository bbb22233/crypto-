"""一轮批量扫描的主编排。

流程：选币 → 并发拉各周期 K 线（增量缓存）+ 资金费率 + 现价覆盖未收线 K
→ 算指标 → 收集成 ScanResult。单币失败跳过，不阻塞整轮。

旧的「分类(A/B/watch) + 清单筛选(top/bottom/squeeze)」已移除；此处只产出
原始 SymbolMetrics 快照，标签 / 分类逻辑由新的上层模块处理（待实作）。

容错点：
- ``fetch_top_volume`` 失败时回退到模块级 ``_universe_cache``（上一轮成功的 universe），
  避免一次网络抖动让整轮空转。
- 冷启动（cache 为空）时把并发降为 3，防止首轮一次性打爆 weight。
- 每轮扫描末尾按 universe 清理 cache，防止长期运行后旧币种残留。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional

from ..config import Settings
from ..data.base import DataProvider
from ..data.binance import override_unclosed, required_bars
from ..data.cache import KlineCache
from ..indicators import engine
from ..models import ScanResult, SymbolMetrics

log = logging.getLogger(__name__)

# 冷启动并发上限（缓存空时使用，避免一次性打爆交易所 weight）
_COLD_CONCURRENCY = 3

# 上一轮成功的 universe 缓存（key = exchange_id），fetch_top_volume 失败时回退
_universe_cache: Dict[str, List[str]] = {}


async def _build_metrics(provider: DataProvider, cache: KlineCache, symbol: str,
                         settings: Settings, now: datetime,
                         exchange_id: Optional[str] = None) -> Optional[SymbolMetrics]:
    exchange = exchange_id or getattr(provider, "exchange_id", None)
    try:
        last_price = await provider.fetch_last_price(symbol)
        frames = {}
        for tf in settings.timeframes:
            df = await cache.get_window(provider, symbol, tf, required_bars(tf, settings))
            frames[tf] = override_unclosed(df, last_price)
        funding = await provider.fetch_funding_history(
            symbol, settings.funding.lookback_periods)
        return engine.compute(symbol, frames, settings, funding, now=now, exchange=exchange)
    except Exception as exc:  # 单币失败不阻塞整轮
        log.warning("跳过 %s@%s：%s", symbol, exchange, exc)
        return None


async def _collect_metrics(provider: DataProvider, settings: Settings,
                           cache: KlineCache, symbols: Optional[List[str]],
                           now: datetime,
                           exchange_id: Optional[str] = None) -> List[SymbolMetrics]:
    """对一个交易所拉数据并算指标，返回 SymbolMetrics 列表。"""
    eid = exchange_id or getattr(provider, "exchange_id", None) or "default"
    if symbols is None:
        try:
            symbols = await provider.fetch_top_volume(settings.universe.top_n)
            _universe_cache[eid] = list(symbols)
        except Exception as exc:
            fallback = _universe_cache.get(eid)
            if not fallback:
                log.error("fetch_top_volume 失败且无缓存可回退 (%s): %s", eid, exc)
                return []
            log.warning("fetch_top_volume 失败 (%s)，沿用上轮 universe(%d 个): %s",
                        eid, len(fallback), exc)
            symbols = list(fallback)

    concurrency = _COLD_CONCURRENCY if cache.is_cold else settings.ratelimit.max_concurrency
    sem = asyncio.Semaphore(concurrency)

    async def _one(sym):
        async with sem:
            return await _build_metrics(provider, cache, sym, settings, now,
                                        exchange_id=exchange_id)

    results = await asyncio.gather(*[_one(s) for s in symbols])
    # 淘汰已离开 universe 的缓存键
    cache.evict_not_in(symbols)
    return [m for m in results if m is not None]


def _to_result(metrics_list: List[SymbolMetrics], now: datetime) -> ScanResult:
    from ..states import classify_composite_state   # 懒导入，避免循环
    result = ScanResult(as_of=now)
    for m in metrics_list:
        result.metrics[m.key] = m
        try:
            result.composites[m.key] = classify_composite_state(m)
        except Exception as exc:                       # 单币状态计算异常不阻塞整轮
            log.warning("状态分类失败 %s: %s", m.key, exc)
    return result


async def run_scan(provider: DataProvider, settings: Settings,
                   cache: Optional[KlineCache] = None,
                   symbols: Optional[List[str]] = None,
                   now: Optional[datetime] = None) -> ScanResult:
    now = now or datetime.now(timezone.utc)
    cache = cache or KlineCache()
    metrics_list = await _collect_metrics(provider, settings, cache, symbols, now)
    return _to_result(metrics_list, now)


async def run_multi_scan(providers: Dict[str, DataProvider], settings: Settings,
                         caches: Optional[Dict[str, KlineCache]] = None,
                         now: Optional[datetime] = None) -> ScanResult:
    """同时扫多家交易所，合并成一个 ScanResult（键按 'exchange:symbol' 区分）。"""
    now = now or datetime.now(timezone.utc)
    caches = caches or {}

    async def _per_exchange(ex_id: str, provider: DataProvider) -> List[SymbolMetrics]:
        cache = caches.setdefault(ex_id, KlineCache())
        metric_exchange_id = (
            None if ex_id == "default" and getattr(provider, "exchange_id", None) is None
            else ex_id
        )
        try:
            return await _collect_metrics(provider, settings, cache, None, now,
                                          exchange_id=metric_exchange_id)
        except Exception as exc:  # 单所失败不阻塞其它所
            log.warning("交易所 %s 扫描失败：%s", ex_id, exc)
            return []

    per = await asyncio.gather(*[_per_exchange(eid, p) for eid, p in providers.items()])
    metrics_list = [m for sub in per for m in sub]
    return _to_result(metrics_list, now)
