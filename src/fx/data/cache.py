"""历史 K 线窗口的增量缓存。

首轮全量拉满所需窗口；之后每轮只补最新几根并合并去重、裁剪到所需长度，
大幅降低稳态请求量。

间隙检测：当 cached 末根与 recent 首根的时间差超过 1.5 个周期，视为存在
gap（币种短暂退出 universe 后回归 / 交易所维护补单失败等），触发全量重拉
以避免在缺口处的 ATR(RMA)、布林窗口算出失真值。
"""

from __future__ import annotations

from typing import Dict, Iterable, Set, Tuple

import pandas as pd

from ..indicators.timeframe import timeframe_seconds
from .base import DataProvider


class KlineCache:
    def __init__(self, refresh_bars: int = 3):
        # 每轮增量补拉的根数（覆盖未收线 + 最近新收线）
        self._refresh_bars = refresh_bars
        self._store: Dict[Tuple[str, str], pd.DataFrame] = {}

    @property
    def is_cold(self) -> bool:
        """缓存为空 → 冷启动，调用方可据此降并发避免一次性压爆 weight。"""
        return not self._store

    async def get_window(self, provider: DataProvider, symbol: str, timeframe: str,
                         required: int) -> pd.DataFrame:
        key = (symbol, timeframe)
        cached = self._store.get(key)

        if cached is None or len(cached) < required:
            df = await provider.fetch_ohlcv(symbol, timeframe, required)
        else:
            recent = await provider.fetch_ohlcv(symbol, timeframe, self._refresh_bars)
            tf_sec = timeframe_seconds(timeframe)
            if len(recent) and len(cached):
                gap_sec = (recent.index[0] - cached.index[-1]).total_seconds()
            else:
                gap_sec = 0.0
            if gap_sec > tf_sec * 1.5:
                # 间隙过大 → 拼接会产生 NaN/失真，宁可全量重拉
                df = await provider.fetch_ohlcv(symbol, timeframe, required)
            else:
                df = pd.concat([cached, recent])
                df = df[~df.index.duplicated(keep="last")].sort_index()

        df = df.tail(required)
        self._store[key] = df
        return df

    def evict_not_in(self, active_symbols: Iterable[str]) -> int:
        """淘汰所有不在 ``active_symbols`` 内的缓存键。返回淘汰数量。

        每轮扫描后调用，防止长时间运行后缓存被退出 universe 的币塞满。
        """
        active: Set[str] = set(active_symbols)
        removed = 0
        for key in list(self._store):
            sym, _tf = key
            if sym not in active:
                del self._store[key]
                removed += 1
        return removed
