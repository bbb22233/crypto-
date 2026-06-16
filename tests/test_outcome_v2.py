"""自动 backfill + outcome versioning + sample_status + state transitions 的硬验证。

覆盖：
- 26h cutoff 行为（25h 不处理 / 27h 处理）
- outcome_version 正确写入
- validation_summary 按 state_version + outcome_version 隔离
- sample_status 阈值正确
- fetch_state_transitions 不跨版本边界
- scheduler 同时注册 scan + validate 两个 job
- current_4h_atr_pct 进入 snapshot
"""

from __future__ import annotations

import asyncio
import sqlite3
import time

import numpy as np
import pandas as pd
import pytest

from fx.data.base import DataProvider
from fx.output.store import (Store, SAMPLE_STATUS_EARLY, SAMPLE_STATUS_STABLE,
                              SAMPLE_STATUS_TOO_SMALL, SAMPLE_STATUS_USABLE,
                              sample_status)
from fx.states.outcome import (DEFAULT_CUTOFF_HOURS, OUTCOME_RULE_VERSION,
                                LOOKAHEAD_HOURS, validate_pending)
from fx.states.types import FinalState, STATE_RULE_VERSION


# ============================================================================
# 公用 fake provider + snapshot 注入
# ============================================================================
def _bars(closes, *, start_ms=1700000000000):
    n = len(closes)
    idx = pd.to_datetime([start_ms + i * 3600_000 for i in range(n)],
                          unit="ms", utc=True)
    closes = np.asarray(closes, dtype=float)
    return pd.DataFrame({"open": closes, "high": closes + 1, "low": closes - 1,
                          "close": closes, "volume": np.ones(n)}, index=idx)


class _FakeProvider(DataProvider):
    def __init__(self, exchange_id="okx", bars=None):
        self.exchange_id = exchange_id
        self._bars = bars
        self.calls = []

    async def fetch_top_volume(self, n): return []
    async def fetch_ohlcv(self, symbol, timeframe, limit, since=None):
        self.calls.append((symbol, timeframe, limit, since))
        return self._bars
    async def fetch_funding_history(self, symbol, limit): return []
    async def fetch_last_price(self, symbol): return 0.0


def _seed_snapshot(store, *, ts_ms, symbol, final_state=FinalState.UP_EXHAUSTION,
                    price=100.0, state_version=STATE_RULE_VERSION,
                    current_4h_atr_pct=None) -> int:
    """直接写入一行 snapshot，返回 id。"""
    with store._lock:
        cur = store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, final_state, main_tf, "
            "period_states_json, symbol_state_json, scores_json, state_version, "
            "current_4h_atr_pct, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("test", ts_ms, symbol, price, final_state, "4h",
             "{}", "{}", "{}", state_version, current_4h_atr_pct, int(time.time())),
        )
        store._conn.commit()
        return cur.lastrowid


# ============================================================================
# 1. sample_status 阈值
# ============================================================================
def test_sample_status_thresholds():
    assert sample_status(0) == SAMPLE_STATUS_TOO_SMALL
    assert sample_status(19) == SAMPLE_STATUS_TOO_SMALL
    assert sample_status(20) == SAMPLE_STATUS_EARLY
    assert sample_status(99) == SAMPLE_STATUS_EARLY
    assert sample_status(100) == SAMPLE_STATUS_USABLE
    assert sample_status(499) == SAMPLE_STATUS_USABLE
    assert sample_status(500) == SAMPLE_STATUS_STABLE
    assert sample_status(5000) == SAMPLE_STATUS_STABLE


# ============================================================================
# 2. 26h cutoff: 不到 26h 不处理
# ============================================================================
def test_validate_pending_skips_snapshot_younger_than_26h(tmp_path):
    """25h 大的 snapshot 不应被处理（< 26h cutoff）。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:BTC/USDT:USDT")
    now_ms = ts_ms + 25 * 3600_000   # 25h
    provider = _FakeProvider("okx", _bars([100.0] * 24, start_ms=ts_ms))
    stats = asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    assert stats["pending"] == 0
    store.close()


def test_validate_pending_processes_snapshot_past_26h(tmp_path):
    """26h+ 才算成熟，正常进入处理。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:BTC/USDT:USDT",
                    final_state=FinalState.UP_EXHAUSTION)
    now_ms = ts_ms + 27 * 3600_000   # 27h
    # 让 outcome 判定为 valid（24h 下跌 + max_down ≤ -2%）
    bars = _bars([100 - i * 0.3 for i in range(24)], start_ms=ts_ms)
    bars.iloc[20, bars.columns.get_loc("low")] = 92.0
    provider = _FakeProvider("okx", bars)
    stats = asyncio.run(validate_pending({"okx": provider}, store, now_ms))
    assert stats["pending"] == 1
    assert stats["written"] == 1
    store.close()


# ============================================================================
# 3. outcome_version 正确写入
# ============================================================================
def test_outcome_version_written_to_db(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:X",
                    final_state=FinalState.UP_EXHAUSTION)
    bars = _bars([100 - i * 0.3 for i in range(24)], start_ms=ts_ms)
    bars.iloc[20, bars.columns.get_loc("low")] = 92.0
    asyncio.run(validate_pending({"okx": _FakeProvider("okx", bars)}, store,
                                  ts_ms + 27 * 3600_000))
    row = store._conn.execute(
        "SELECT outcome_version FROM state_outcome WHERE symbol='okx:X'").fetchone()
    assert row["outcome_version"] == OUTCOME_RULE_VERSION
    store.close()


def test_save_outcome_with_custom_version(tmp_path):
    """显式传入不同 outcome_version 也能落库。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    snap_id = _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:Y",
                              final_state=FinalState.LOW_VOL_COMPRESSION)
    inserted = store.save_outcome({
        "snapshot_id": snap_id, "symbol": "okx:Y", "snapshot_ts": ts_ms,
        "final_state": FinalState.LOW_VOL_COMPRESSION,
        "state_version": STATE_RULE_VERSION,
        "outcome_version": "outcome_v1.0.1-test",
        "future_amp_24h": 5.0, "is_vol_expansion_24h": 1, "is_state_valid": 1,
    })
    assert inserted
    row = store._conn.execute(
        "SELECT outcome_version FROM state_outcome WHERE symbol='okx:Y'").fetchone()
    assert row["outcome_version"] == "outcome_v1.0.1-test"
    store.close()


def test_same_snapshot_can_store_multiple_outcome_versions(tmp_path):
    """同一 snapshot 可按不同 outcome_version 重算，重复同版本仍幂等。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    snap_id = _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:V",
                             final_state=FinalState.UP_EXHAUSTION)
    base = {
        "snapshot_id": snap_id, "symbol": "okx:V", "snapshot_ts": ts_ms,
        "final_state": FinalState.UP_EXHAUSTION,
        "state_version": STATE_RULE_VERSION,
        "is_up_reversal_24h": 1, "is_state_valid": 1,
    }
    assert store.save_outcome({**base, "outcome_version": "outcome_v1"})
    assert store.save_outcome({**base, "outcome_version": "outcome_v2"})
    assert not store.save_outcome({**base, "outcome_version": "outcome_v2"})

    summary = store.validation_summary()
    keys = {(r["outcome_version"], r["cnt"]) for r in summary}
    assert ("outcome_v1", 1) in keys
    assert ("outcome_v2", 1) in keys
    store.close()


def test_save_outcomes_bulk_is_idempotent(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    snap_id = _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:BULK",
                             final_state=FinalState.UP_EXHAUSTION)
    base = {
        "snapshot_id": snap_id, "symbol": "okx:BULK", "snapshot_ts": ts_ms,
        "final_state": FinalState.UP_EXHAUSTION,
        "state_version": STATE_RULE_VERSION,
        "is_up_reversal_24h": 1, "is_state_valid": 1,
    }
    written = store.save_outcomes([
        {**base, "outcome_version": "outcome_v1"},
        {**base, "outcome_version": "outcome_v2"},
        {**base, "outcome_version": "outcome_v2"},
    ])
    assert written == 2
    assert store.save_outcomes([{**base, "outcome_version": "outcome_v1"}]) == 0
    store.close()


def test_pending_snapshots_are_filtered_by_outcome_version(tmp_path):
    """已有旧版本 outcome 后，新版本 backfill 仍应看到该 snapshot。"""
    store = Store(str(tmp_path / "t.db"))
    ts_ms = 1_700_000_000_000
    snap_id = _seed_snapshot(store, ts_ms=ts_ms, symbol="okx:P",
                             final_state=FinalState.LOW_VOL_COMPRESSION)
    store.save_outcome({
        "snapshot_id": snap_id, "symbol": "okx:P", "snapshot_ts": ts_ms,
        "final_state": FinalState.LOW_VOL_COMPRESSION,
        "state_version": STATE_RULE_VERSION,
        "outcome_version": "outcome_v1",
        "is_vol_expansion_24h": 1, "is_state_valid": 1,
    })
    cutoff = ts_ms + 27 * 3600_000
    assert store.fetch_pending_snapshots(cutoff) == []
    assert store.fetch_pending_snapshots(cutoff, outcome_version="outcome_v1") == []
    pending_v2 = store.fetch_pending_snapshots(cutoff, outcome_version="outcome_v2")
    assert [p["symbol"] for p in pending_v2] == ["okx:P"]
    store.close()


# ============================================================================
# 4. validation_summary 按版本隔离
# ============================================================================
def test_validation_summary_isolates_by_version(tmp_path):
    """同一 state 不同 (state_version, outcome_version) 应该分别成行。"""
    store = Store(str(tmp_path / "t.db"))
    ts = 1_700_000_000_000
    # snapshot_id 在 1, 2, 3, 4 上各插一条
    for i, (sv, ov) in enumerate([
        ("state_v1.0.0", "outcome_v1.0.0"),
        ("state_v1.0.0", "outcome_v1.0.1"),
        ("state_v1.0.1", "outcome_v1.0.0"),
        ("state_v1.0.1", "outcome_v1.0.1"),
    ], start=1):
        sid = _seed_snapshot(store, ts_ms=ts + i, symbol=f"okx:s{i}",
                              final_state=FinalState.UP_EXHAUSTION,
                              state_version=sv)
        store.save_outcome({
            "snapshot_id": sid, "symbol": f"okx:s{i}", "snapshot_ts": ts + i,
            "final_state": FinalState.UP_EXHAUSTION,
            "state_version": sv, "outcome_version": ov,
            "future_return_24h": -3.0, "future_max_down_24h": -5.0,
            "is_up_reversal_24h": 1, "is_state_valid": 1,
        })

    summary = store.validation_summary()
    # 4 个组合 → 4 行
    assert len(summary) == 4
    keys = {(r["state_version"], r["outcome_version"]) for r in summary}
    assert ("state_v1.0.0", "outcome_v1.0.0") in keys
    assert ("state_v1.0.1", "outcome_v1.0.1") in keys
    # 每行带 sample_status（4 个都 < 20 → TOO_SMALL）
    for r in summary:
        assert r["sample_status"] == SAMPLE_STATUS_TOO_SMALL
    store.close()


def test_validation_summary_filter_by_outcome_version(tmp_path):
    """outcome_version 过滤器生效。"""
    store = Store(str(tmp_path / "t.db"))
    ts = 1_700_000_000_000
    for i, ov in enumerate(["outcome_v1.0.0", "outcome_v1.0.1"], start=1):
        sid = _seed_snapshot(store, ts_ms=ts + i, symbol=f"okx:T{i}",
                              final_state=FinalState.UP_EXHAUSTION)
        store.save_outcome({
            "snapshot_id": sid, "symbol": f"okx:T{i}", "snapshot_ts": ts + i,
            "final_state": FinalState.UP_EXHAUSTION,
            "state_version": STATE_RULE_VERSION, "outcome_version": ov,
            "is_up_reversal_24h": 1, "is_state_valid": 1,
        })

    only_v0 = store.validation_summary(outcome_version="outcome_v1.0.0")
    assert len(only_v0) == 1
    assert only_v0[0]["outcome_version"] == "outcome_v1.0.0"
    store.close()


# ============================================================================
# 5. fetch_state_transitions：单币种相邻 snapshot 配对 + 版本边界隔离
# ============================================================================
def test_state_transitions_pairs_consecutive_snapshots(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    ts_base = 1_700_000_000_000
    seq = [
        ("okx:BTC", FinalState.NORMAL_ROTATION),
        ("okx:BTC", FinalState.LOW_VOL_COMPRESSION),
        ("okx:BTC", FinalState.UP_IMPULSE_EXPANSION),
        ("okx:BTC", FinalState.UP_EXHAUSTION),
        ("okx:BTC", FinalState.NORMAL_ROTATION),
    ]
    for i, (sym, st) in enumerate(seq):
        _seed_snapshot(store, ts_ms=ts_base + i * 3600_000, symbol=sym, final_state=st)
    transitions = store.fetch_state_transitions(symbol="okx:BTC")
    assert transitions["NORMAL_ROTATION -> LOW_VOL_COMPRESSION"] == 1
    assert transitions["LOW_VOL_COMPRESSION -> UP_IMPULSE_EXPANSION"] == 1
    assert transitions["UP_IMPULSE_EXPANSION -> UP_EXHAUSTION"] == 1
    assert transitions["UP_EXHAUSTION -> NORMAL_ROTATION"] == 1
    store.close()


def test_state_transitions_ignores_version_boundary(tmp_path):
    """规则版本变化时，跨版本的 prev → curr 不计入 transition。"""
    store = Store(str(tmp_path / "t.db"))
    ts = 1_700_000_000_000
    _seed_snapshot(store, ts_ms=ts, symbol="okx:E",
                    final_state=FinalState.LOW_VOL_COMPRESSION,
                    state_version="state_v1.0.0")
    _seed_snapshot(store, ts_ms=ts + 3600_000, symbol="okx:E",
                    final_state=FinalState.UP_IMPULSE_EXPANSION,
                    state_version="state_v1.0.1")     # 版本切换
    _seed_snapshot(store, ts_ms=ts + 2 * 3600_000, symbol="okx:E",
                    final_state=FinalState.UP_EXHAUSTION,
                    state_version="state_v1.0.1")     # 版本内 transition

    transitions = store.fetch_state_transitions(symbol="okx:E")
    # 跨版本的 LOW_VOL → UP_IMPULSE 不算
    assert "LOW_VOL_COMPRESSION -> UP_IMPULSE_EXPANSION" not in transitions
    # 同版本内的 UP_IMPULSE → UP_EXHAUSTION 算
    assert transitions.get("UP_IMPULSE_EXPANSION -> UP_EXHAUSTION") == 1
    store.close()


# ============================================================================
# 6. Scheduler 同时注册 scan + validate + retention 三个 job
# ============================================================================
def test_scheduler_registers_both_scan_and_validate_jobs():
    """Scheduler 上有 scan / validate / retention 三个 job。"""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    class _FakeService:
        store = None
        async def rescan(self, **kw): return {}
        async def validate_outcomes(self, **kw): return {}

    scheduler = AsyncIOScheduler(timezone="UTC")
    from fx.scanner.scheduler import (register_retention_job, register_scan_job,
                                      register_validate_job)
    service = _FakeService()
    register_scan_job(scheduler, service)
    register_validate_job(scheduler, service)
    register_retention_job(scheduler, service)
    ids = {j.id for j in scheduler.get_jobs()}
    assert ids == {"scan", "validate", "retention"}
    # scan / validate / retention 错开
    scan_min = next(j for j in scheduler.get_jobs() if j.id == "scan").trigger.fields[6].expressions[0].first
    validate_min = next(j for j in scheduler.get_jobs() if j.id == "validate").trigger.fields[6].expressions[0].first
    retention = next(j for j in scheduler.get_jobs() if j.id == "retention")
    retention_hour = retention.trigger.fields[5].expressions[0].first
    retention_min = retention.trigger.fields[6].expressions[0].first
    assert scan_min == 0 and validate_min == 30
    assert retention_hour == 3 and retention_min == 15


def test_validate_job_failure_does_not_propagate():
    """validate 失败只记 warning，不抛 —— scan 不被阻塞。"""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    class _BoomService:
        async def validate_outcomes(self, **kw):
            raise RuntimeError("simulated")

    scheduler = AsyncIOScheduler(timezone="UTC")
    from fx.scanner.scheduler import register_validate_job
    register_validate_job(scheduler, _BoomService())
    job = scheduler.get_jobs()[0]
    # 直接调用 job 包装函数，确保异常被吞掉
    asyncio.run(job.func())   # 不应抛错


# ============================================================================
# 7. current_4h_atr_pct 进 snapshot
# ============================================================================
def test_snapshot_persists_current_4h_atr_pct(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    n = store.save_snapshots("r1", 1_700_000_000_000, [{
        "symbol": "okx:Z", "price": 100.0, "final_state": "NORMAL_ROTATION",
        "main_tf": "4h", "scores": {},
        "period_states_json": "{}", "symbol_state_json": "{}", "scores_json": "{}",
        "state_version": STATE_RULE_VERSION,
        "current_4h_atr_pct": 2.34,
    }])
    assert n == 1
    row = store._conn.execute(
        "SELECT current_4h_atr_pct FROM scan_snapshot WHERE symbol='okx:Z'").fetchone()
    assert row["current_4h_atr_pct"] == pytest.approx(2.34)
    store.close()


def test_existing_db_gets_migrated_with_new_columns(tmp_path):
    """模拟 V1.0.0 旧库（无 outcome_version / current_4h_atr_pct），打开新版 Store
    时 ALTER ADD COLUMN 应该静默补齐，不抛错。"""
    db = tmp_path / "old.db"
    con = sqlite3.connect(str(db))
    con.executescript("""
        CREATE TABLE scan_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT, timestamp INTEGER, symbol TEXT, price REAL,
            final_state TEXT, main_tf TEXT,
            anomaly_score REAL, impulse_score REAL, compression_score REAL, mad_score REAL,
            up_exhaustion_score REAL, down_exhaustion_score REAL,
            period_states_json TEXT, symbol_state_json TEXT, scores_json TEXT,
            state_version TEXT, created_at INTEGER
        );
        CREATE TABLE state_outcome (
            id INTEGER PRIMARY KEY, snapshot_id INTEGER UNIQUE, symbol TEXT,
            snapshot_ts INTEGER, final_state TEXT, state_version TEXT,
            future_return_1h REAL, future_return_4h REAL, future_return_12h REAL,
            future_return_24h REAL, future_max_up_24h REAL, future_max_down_24h REAL,
            future_amp_24h REAL,
            is_up_reversal_24h INTEGER, is_down_reversal_24h INTEGER,
            is_vol_expansion_24h INTEGER, is_up_continuation_4h INTEGER,
            is_down_continuation_4h INTEGER, is_state_valid INTEGER, created_at INTEGER
        );
    """)
    con.commit()
    con.close()

    # 新 Store 打开 → 应自动 ALTER ADD COLUMN
    store = Store(str(db))
    snap_cols = {r[1] for r in store._conn.execute("PRAGMA table_info(scan_snapshot)")}
    assert "current_4h_atr_pct" in snap_cols
    out_cols = {r[1] for r in store._conn.execute("PRAGMA table_info(state_outcome)")}
    assert "outcome_version" in out_cols
    sid = _seed_snapshot(store, ts_ms=1_700_000_000_000, symbol="okx:M",
                         final_state=FinalState.UP_EXHAUSTION)
    base = {
        "snapshot_id": sid, "symbol": "okx:M",
        "snapshot_ts": 1_700_000_000_000,
        "final_state": FinalState.UP_EXHAUSTION,
        "state_version": STATE_RULE_VERSION,
        "is_up_reversal_24h": 1, "is_state_valid": 1,
    }
    assert store.save_outcome({**base, "outcome_version": "outcome_v1"})
    assert store.save_outcome({**base, "outcome_version": "outcome_v2"})
    store.close()
