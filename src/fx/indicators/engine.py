"""指标编排：对一个币种算齐 16 项指标 → SymbolMetrics。

输入约定：``frames`` 是 ``{timeframe: DataFrame}``，每个 DataFrame 含
``open/high/low/close`` 列与 UTC DatetimeIndex（升序）。最后一行可为未收线 K，
其 ``close`` 应已被现价覆盖（由数据层负责）。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Optional, Sequence

import numpy as np
import pandas as pd

from ..config import Settings
from ..models import PeriodMetrics, SymbolMetrics
from . import bollinger, mad, ohlc
from .funding import funding_rate_percentile, latest_funding_rate
from .percentile import percentile_rank
from .timeframe import elapsed_fraction, timeframe_seconds


def _last_bar_is_closed(df: pd.DataFrame, tf: str, now: datetime) -> bool:
    """末根 K 是否已收线（open_time + 周期 ≤ now）。"""
    last_open = df.index[-1].to_pydatetime()
    if last_open.tzinfo is None:
        last_open = last_open.replace(tzinfo=timezone.utc)
    return (now - last_open).total_seconds() >= timeframe_seconds(tf)


def _period_metrics(tf: str, df: pd.DataFrame, settings: Settings,
                    now: datetime) -> PeriodMetrics:
    high, low, close, open_ = df["high"], df["low"], df["close"], df["open"]
    n = settings.percentile_window.get(tf)

    # 已收线序列：rank/statistics 用。未收线 K 的 amp/atr 是「部分 bar」，
    # 拿它跟历史完整 bar 比排名会系统性偏低 → 必须切掉。
    closed = df if _last_bar_is_closed(df, tf, now) else df.iloc[:-1]
    h_c, l_c, c_c = closed["high"], closed["low"], closed["close"]

    amp_closed = ohlc.amplitude_pct(h_c, l_c, c_c)
    atrp_closed = ohlc.atr_pct(h_c, l_c, c_c, settings.atr_period)
    upper_c, middle_c, lower_c = bollinger.bollinger(
        c_c, settings.bollinger.period, settings.bollinger.std_mult)
    bw_closed = bollinger.bandwidth_pct(upper_c, middle_c, lower_c)

    # 现价快照（pctB / bandwidth%）：用含未收线覆盖的完整 df，反映当前价位
    upper, middle, lower = bollinger.bollinger(
        close, settings.bollinger.period, settings.bollinger.std_mult)
    pctb_now = float(bollinger.pct_b(close, upper, lower).iloc[-1])
    bw_now = float(bollinger.bandwidth_pct(upper, middle, lower).iloc[-1])

    # 进行中度量：剩余动能用当前 bar 的振幅与时间进度
    amp_running = ohlc.amplitude_pct(high, low, close)
    amp_last_raw = amp_running.iloc[-1]
    amp_now = float(amp_last_raw) if not (
        isinstance(amp_last_raw, float) and np.isnan(amp_last_raw)) else 0.0
    atr_now = float(atrp_closed.iloc[-1]) if len(atrp_closed) else float("nan")
    elapsed = elapsed_fraction(df.index[-1].to_pydatetime(), tf, now)
    rem = ohlc.remaining_energy_pct(atr_now, amp_now, elapsed)

    # 涨跌幅：snapshot 用现价覆盖后的 close（实时跳动），rank 基于已收线序列
    change_running = ohlc.change_pct(close)
    change_last_raw = change_running.iloc[-1]
    change_now = float(change_last_raw) if not (
        isinstance(change_last_raw, float) and np.isnan(change_last_raw)) else None
    change_rank_series = ohlc.change_pct(c_c)
    change_rank = percentile_rank(change_rank_series.to_numpy(), n)

    # 各周期都算带宽位 rank（squeeze 信号在多 timeframe 都有意义）。
    # 各 timeframe 的 required_bars 已经包含 percentile_window + atr_period，对
    # derived_percentile_window(180) + bollinger.period(21)=201 来说够用。
    bw_rank = percentile_rank(bw_closed.to_numpy(), settings.derived_percentile_window)

    # 上一周期收盘（realtime watch 的 anchor 用，必须是真正收盘价，不是未收线现价）
    prev_close = float(c_c.iloc[-1]) if len(c_c) else float("nan")

    return PeriodMetrics(
        timeframe=tf,
        open=float(open_.iloc[-1]),
        high=float(high.iloc[-1]),
        low=float(low.iloc[-1]),
        close=float(close.iloc[-1]),
        amplitude_pct=amp_now,
        atr_pct=atr_now,
        remaining_energy_pct=rem,
        amp_pct_rank=percentile_rank(amp_closed.to_numpy(), n),
        atr_pct_rank=percentile_rank(atrp_closed.to_numpy(), n),
        pctB=pctb_now,
        bandwidth_pct=bw_now,
        bandwidth_pct_rank=bw_rank,
        prev_close=prev_close,
        change_pct=change_now,
        change_pct_rank=change_rank,
    )


def compute(symbol: str, frames: Dict[str, pd.DataFrame], settings: Settings,
            funding_history: Optional[Sequence[float]] = None,
            now: Optional[datetime] = None,
            exchange: Optional[str] = None) -> SymbolMetrics:
    """算齐一个币种的全部指标。"""
    now = now or datetime.now(timezone.utc)
    m = SymbolMetrics(symbol=symbol, exchange=exchange, as_of=now)

    for tf, df in frames.items():
        if df is None or len(df) == 0:
            continue
        m.periods[tf] = _period_metrics(tf, df, settings, now)

    # 单值指标：基于日线。rank 必须基于已收线序列，但 MA 当前值用现价覆盖后的 close。
    daily = frames.get("1d")
    if daily is not None and len(daily):
        price = float(daily["close"].iloc[-1])
        daily_closed = daily if _last_bar_is_closed(daily, "1d", now) else daily.iloc[:-1]
        m.mad21_pct, m.mad72_pct = mad.daily_mad(
            daily_closed["close"], price, settings.mad.ma_short, settings.mad.ma_long)
        mad21_series_closed = mad.daily_mad_series(daily_closed["close"], settings.mad.ma_short)
        m.mad21_pct_rank = percentile_rank(
            mad21_series_closed.to_numpy(), settings.derived_percentile_window)

    if funding_history is not None and len(funding_history):
        m.funding_rate = latest_funding_rate(funding_history)
        m.funding_rate_pct_rank = funding_rate_percentile(
            funding_history, settings.funding.lookback_periods)

    return m
