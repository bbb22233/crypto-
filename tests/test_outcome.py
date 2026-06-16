"""State Outcome Validator 的硬验证测试。

覆盖：
- 纯计算正确（returns / max_up / max_down / amp）
- valid flag 按 final_state 选对
- 未来 K 不足 → 不写入（跳过下轮再来）
- 同一 snapshot 重复跑 → 幂等（INSERT OR IGNORE）
- validation_summary 聚合
- split_symbol_key 解析 okx:BTC/USDT:USDT 不会被多个冒号弄混
"""

from __future__ import annotations

import asyncio
import time

import numpy as np
import pandas as pd
import pytest

from fx.data.base import DataProvider
from fx.output.store import Store
from fx.states.outcome import (apply_valid_flags, build_outcome_record,
                                 compute_outcome_from_bars, split_symbol_key,
                                 validate_pending)
from fx.states.types import FinalState, STATE_RULE_VERSION


UTC = "UTC"


def _bars(closes, *, start_ms=1700000000000):
    """构造 1h K 线 df：每根 high = close+1, low = close-1。"""
    n = len(closes)
    idx = pd.to_datetime([start_ms + i * 3600_000 for i in range(n)],
                         unit="ms", utc=True)
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({
        "open": closes, "high": closes + 1, "low": closes - 1,
        "close": closes, "volume": np.ones(n),
    }, index=idx)


# ============================================================================
# 纯计算
# ============================================================================
def test_compute_returns_offsets_correctly():
    """24 根 K，close = anchor + i，验证 1h/4h/12h/24h 各取对应 offset。

    closes = [101, 102, ..., 124]，anchor = 100。
    bars[offset-1].close 表示距 snapshot 时刻 ``offset`` 小时后的 close。
    """
    closes = [101 + i for i in range(24)]
    bars = _bars(closes)
    m = compute_outcome_from_bars(price_anchor=100.0, future_bars=bars, hours=24)
    assert m["future_return_1h"] == pytest.approx(1.0)   # bars[0].close=101 → +1%
    assert m["future_return_4h"] == pytest.approx(4.0)   # bars[3].close=104
    assert m["future_return_12h"] == pytest.approx(12.0) # bars[11].close=112
    assert m["future_return_24h"] == pytest.approx(24.0) # bars[23].close=124


def test_compute_max_up_down_and_amp():
    """已知 high/low → max_up_24h 用 high 最大值，max_down 用 low 最小值。"""
    closes = [100.0] * 24
    bars = _bars(closes)
    bars.iloc[5, bars.columns.get_loc("high")] = 110.0    # max high
    bars.iloc[10, bars.columns.get_loc("low")] = 92.0     # min low
    m = compute_outcome_from_bars(price_anchor=100.0, future_bars=bars, hours=24)
    assert m["future_max_up_24h"] == 10.0    # (110-100)/100*100
    assert m["future_max_down_24h"] == -8.0  # (92-100)/100*100
    assert m["future_amp_24h"] == 18.0       # (110-92)/100*100


def test_compute_returns_none_when_insufficient_bars():
    """不足 24 根 → 返回 None（让 validator 跳过这一次）。"""
    bars = _bars([100.0] * 23)
    assert compute_outcome_from_bars(100.0, bars, hours=24) is None


def test_compute_returns_none_for_invalid_anchor():
    bars = _bars([100.0] * 24)
    assert compute_outcome_from_bars(None, bars) is None
    assert compute_outcome_from_bars(0.0, bars) is None


# ============================================================================
# valid flags
# ============================================================================
def test_up_exhaustion_valid_when_reversal():
    """UP_EXHAUSTION：24h 下跌 + 最大下杀 ≤ -2% → valid。"""
    m = {"future_return_1h": 0, "future_return_4h": -1, "future_return_12h": -2,
         "future_return_24h": -3, "future_max_up_24h": 1, "future_max_down_24h": -5,
         "future_amp_24h": 6}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m)
    assert flags["is_up_reversal_24h"] == 1
    assert flags["is_state_valid"] == 1


def test_up_exhaustion_invalid_when_continues_up():
    m = {"future_return_1h": 1, "future_return_4h": 2, "future_return_12h": 3,
         "future_return_24h": 4, "future_max_up_24h": 5, "future_max_down_24h": -0.5,
         "future_amp_24h": 5.5}
    flags = apply_valid_flags(FinalState.UP_EXHAUSTION, m)
    assert flags["is_up_reversal_24h"] == 0
    assert flags["is_state_valid"] == 0


def test_down_exhaustion_valid_when_bounce():
    m = {"future_return_1h": 0, "future_return_4h": 1, "future_return_12h": 2,
         "future_return_24h": 3, "future_max_up_24h": 5, "future_max_down_24h": -1,
         "future_amp_24h": 6}
    flags = apply_valid_flags(FinalState.DOWN_EXHAUSTION, m)
    assert flags["is_down_reversal_24h"] == 1
    assert flags["is_state_valid"] == 1


def test_low_vol_compression_valid_when_amp_expands():
    m = {"future_return_1h": 0, "future_return_4h": 0, "future_return_12h": 0,
         "future_return_24h": 0, "future_max_up_24h": 2, "future_max_down_24h": -2,
         "future_amp_24h": 4.0}   # >= 3% → valid
    flags = apply_valid_flags(FinalState.LOW_VOL_COMPRESSION, m)
    assert flags["is_vol_expansion_24h"] == 1
    assert flags["is_state_valid"] == 1


def test_low_vol_compression_invalid_when_amp_stays_small():
    m = {"future_return_1h": 0, "future_return_4h": 0, "future_return_12h": 0,
         "future_return_24h": 0, "future_max_up_24h": 1, "future_max_down_24h": -1,
         "future_amp_24h": 2.0}   # < 3% → invalid
    flags = apply_valid_flags(FinalState.LOW_VOL_COMPRESSION, m)
    assert flags["is_vol_expansion_24h"] == 0
    assert flags["is_state_valid"] == 0


def test_impulse_continuation_uses_4h_return():
    m_up = {"future_return_4h": 2, "future_return_24h": 5,
            "future_max_up_24h": 6, "future_max_down_24h": -1, "future_amp_24h": 7}
    assert apply_valid_flags(FinalState.UP_IMPULSE_EXPANSION, m_up)["is_state_valid"] == 1

    m_down = {"future_return_4h": -2, "future_return_24h": -5,
              "future_max_up_24h": 1, "future_max_down_24h": -6, "future_amp_24h": 7}
    assert apply_valid_flags(FinalState.DOWN_IMPULSE_EXPANSION, m_down)["is_state_valid"] == 1


def test_no_valid_rule_states_have_null_is_state_valid():
    """NORMAL / PANIC / BLOWOFF / CHAOS / INSUFFICIENT → is_state_valid 必须是 None。"""
    m = {"future_return_4h": 1, "future_return_24h": 2,
         "future_max_up_24h": 3, "future_max_down_24h": -1, "future_amp_24h": 4}
    for st in (FinalState.NORMAL_ROTATION, FinalState.PANIC_DOWN,
               FinalState.BLOWOFF_UP, FinalState.CHAOS_NO_TRADE,
               FinalState.INSUFFICIENT_DATA):
        flags = apply_valid_flags(st, m)
        assert flags["is_state_valid"] is None, f"state {st} should be None"


# ============================================================================
# Symbol key 解析（防止冒号歧义）
# ============================================================================
def test_split_symbol_key_strips_exchange_prefix():
    assert split_symbol_key("okx:BTC/USDT:USDT", ("okx", "binance")) == ("okx", "BTC/USDT:USDT")
    assert split_symbol_key("binance:ETH/USDT", ("okx", "binance")) == ("binance", "ETH/USDT")
    # 没有 exchange 前缀 → 整段是 symbol
    assert split_symbol_key("BTC/USDT:USDT", ("okx",)) == (None, "BTC/USDT:USDT")
    # 第一段不是已知 exchange → 整段视为 symbol
    assert split_symbol_key("BTCUSDT", ()) == (None, "BTCUSDT")


# ============================================================================
# 集成：validate_pending（用 fake provider + 临时 sqlite）
# ============================================================================
class _FakeProvider(DataProvider):
    def __init__(self, exchange_id="okx", future_bars: pd.DataFrame = None):
        self.exchange_id = exchange_id
        self._bars = future_bars
        self.calls = []

    async def fetch_top_volume(self, n):
        return []

    async def fetch_ohlcv(self, symbol, timeframe, limit, since=None):
        self.calls.append((symbol, timeframe, limit, since))
        return self._bars

    async def fetch_funding_history(self, symbol, limit):
        return []

    async def fetch_last_price(self, symbol):
        return 0.0


def _seed_snapshot(store, *, ts_ms, symbol, final_state, price):
    """直接往 scan_snapshot 插一行，模拟历史 snapshot。"""
    with store._lock:
        store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, final_state, main_tf, "
            "period_states_json, symbol_state_json, scores_json, state_version, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("test-run", ts_ms, symbol, price, final_state, "4h",
             "{}", "{}", "{}", STATE_RULE_VERSION, int(time.time())),
        )
        store._conn.commit()


def test_validate_pending_writes_outcome_and_is_idempotent(tmp_path):
    """跑两次 validate_pending，第二次不应该再写入相同 snapshot（INSERT OR IGNORE）。"""
    store = Store(str(tmp_path / "t.db"))
    now_ms = 1_700_000_000_000 + 48 * 3600_000     # 假装现在比 snapshot 晚 48h
    ts_ms = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:BTC/USDT:USDT",
                    final_state=FinalState.UP_EXHAUSTION, price=100.0)

    # 24 根 K，价格回落 → 应判定为 valid UP_EXHAUSTION
    bars = _bars([100 - i * 0.3 for i in range(24)], start_ms=ts_ms)
    bars.iloc[20, bars.columns.get_loc("low")] = 92.0    # 让 max_down ≤ -2%
    provider = _FakeProvider("okx", future_bars=bars)

    stats1 = asyncio.run(validate_pending({"okx": provider}, store, now_ms_ts := now_ms))
    assert stats1["written"] == 1
    assert stats1["pending"] == 1

    # 再跑一次：pending 应该为 0（已被验证），written 也 0
    stats2 = asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    assert stats2["pending"] == 0
    assert stats2["written"] == 0

    # 验证落库内容
    rows = store.validation_summary()
    assert len(rows) == 1
    row = rows[0]
    assert row["final_state"] == FinalState.UP_EXHAUSTION
    assert row["cnt"] == 1
    assert row["valid_count"] == 1
    assert row["hit_rate"] == 1.0
    store.close()


def test_validate_pending_skips_when_insufficient_future_bars(tmp_path):
    """fake provider 只回 10 根 K（不足 24）→ skipped_insufficient_future + 不写入。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:ETH/USDT:USDT",
                    final_state=FinalState.LOW_VOL_COMPRESSION, price=100.0)

    bars = _bars([100.0] * 10, start_ms=ts_ms)
    provider = _FakeProvider("okx", future_bars=bars)
    now_ms = ts_ms + 48 * 3600_000

    stats = asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    assert stats["pending"] == 1
    assert stats["written"] == 0
    assert stats["skipped_insufficient_future"] == 1

    # 没写入 → pending 仍然在
    pending = store.fetch_pending_snapshots(before_ts_ms=now_ms)
    assert len(pending) == 1
    store.close()


def test_validate_pending_skips_snapshots_younger_than_lookahead(tmp_path):
    """snapshot 才 6h 大 → 还没到 24h cutoff → pending=0。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:BTC/USDT:USDT",
                    final_state=FinalState.NORMAL_ROTATION, price=100.0)

    bars = _bars([100.0] * 24, start_ms=ts_ms)
    provider = _FakeProvider("okx", future_bars=bars)
    now_ms = ts_ms + 6 * 3600_000   # 才过 6h

    stats = asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    assert stats["pending"] == 0
    store.close()


def test_validation_summary_aggregates_per_state(tmp_path):
    """多个 snapshot 进同一 state，summary 聚合 cnt / hit_rate / avg_return。"""
    store = Store(str(tmp_path / "t.db"))
    ts_base = 1_700_000_000_000
    # 3 个 UP_EXHAUSTION，2 个 valid，1 个 invalid
    _seed_snapshot(store, ts_ms=ts_base, symbol="okx:A", final_state="UP_EXHAUSTION", price=100)
    _seed_snapshot(store, ts_ms=ts_base + 1, symbol="okx:B", final_state="UP_EXHAUSTION", price=100)
    _seed_snapshot(store, ts_ms=ts_base + 2, symbol="okx:C", final_state="UP_EXHAUSTION", price=100)

    # 直接调用 save_outcome 插模拟数据
    for i, valid in enumerate([1, 1, 0]):
        store.save_outcome({
            "snapshot_id": i + 1,
            "symbol": "okx:T",
            "snapshot_ts": ts_base + i,
            "final_state": "UP_EXHAUSTION",
            "state_version": STATE_RULE_VERSION,
            "future_return_24h": -3.0 if valid else 2.0,
            "future_max_up_24h": 1.0,
            "future_max_down_24h": -5.0 if valid else -0.5,
            "future_amp_24h": 6.0,
            "is_up_reversal_24h": valid,
            "is_state_valid": valid,
        })

    rows = store.validation_summary()
    assert len(rows) == 1
    r = rows[0]
    assert r["cnt"] == 3
    assert r["valid_count"] == 2
    assert r["judged_count"] == 3
    assert r["hit_rate"] == pytest.approx(2/3, rel=1e-3)
    store.close()
