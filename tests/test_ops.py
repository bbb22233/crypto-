"""Ops / Reliability V1 测试。

覆盖用户硬性要求：
- heartbeat 写入（成功/失败/异常都正确记录）
- system_event 写入
- data_quality 检查能发现旧数据
- backup-db 生成文件
- retention 不删除 watchlist
- Discord failed 会写 alert log
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from fx.notify.discord import (ALERT_BLOWOFF_UP, ALERT_PANIC_DOWN, AlertRouter)
from fx.ops import data_quality
from fx.ops.heartbeat import heartbeat_scope
from fx.ops.retention import (DEFAULT_EVENT_DAYS, DEFAULT_OUTCOME_DAYS,
                                DEFAULT_SNAPSHOT_DAYS, cleanup)
from fx.output.store import Store
from fx.states.types import FinalState, STATE_RULE_VERSION


# ============================================================================
# 工具
# ============================================================================
def _seed_snap(store, *, ts_ms, symbol, final_state=FinalState.NORMAL_ROTATION,
                anomaly=0.0, up_ex=0.0):
    ps = {"1h": {}, "4h": {"move_state": "MIXED_MOVE",
                            "location_state": "MID",
                            "energy_state": "ON_SCHEDULE"}, "1d": {}}
    ss = {"mad_state": "MAD_NEUTRAL", "funding_state": "FUNDING_NEUTRAL"}
    sc = {"anomaly_score": anomaly, "impulse_score": 0, "mad_score": 0,
          "compression_score": 0, "up_exhaustion_score": up_ex,
          "down_exhaustion_score": 0}
    with store._lock:
        store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, "
            "final_state, main_tf, anomaly_score, impulse_score, "
            "compression_score, mad_score, up_exhaustion_score, "
            "down_exhaustion_score, period_states_json, symbol_state_json, "
            "scores_json, state_version, current_4h_atr_pct, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("r", ts_ms, symbol, 100.0, final_state, "4h",
             anomaly, 0, 0, 0, up_ex, 0,
             json.dumps(ps), json.dumps(ss), json.dumps(sc),
             STATE_RULE_VERSION, 2.0, int(time.time())))
        store._conn.commit()


# ============================================================================
# 1. heartbeat 写入
# ============================================================================
def test_store_uses_wal_and_busy_timeout_for_file_db(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    try:
        assert store._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert store._conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert store._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30_000
        assert store._conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        store.close()


def test_heartbeat_writes_running_then_ok(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    with heartbeat_scope(store, "scan"):
        # 进入时已写 running
        hbs = {h["job_name"]: h for h in store.list_heartbeats()}
        assert hbs["scan"]["last_status"] == "running"
        assert hbs["scan"]["last_started_at"] is not None
    # 正常退出 → ok
    hbs = {h["job_name"]: h for h in store.list_heartbeats()}
    assert hbs["scan"]["last_status"] == "ok"
    assert hbs["scan"]["last_finished_at"] is not None
    assert hbs["scan"]["last_error"] is None
    store.close()


def test_heartbeat_writes_error_and_system_event(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    try:
        with heartbeat_scope(store, "backfill"):
            raise RuntimeError("simulated backfill failure")
    except RuntimeError:
        pass   # 异常应该向上抛
    else:
        assert False, "heartbeat_scope 不应吞掉异常"
    hbs = {h["job_name"]: h for h in store.list_heartbeats()}
    assert hbs["backfill"]["last_status"] == "error"
    assert "RuntimeError" in hbs["backfill"]["last_error"]
    # 同时写一条 system_event level=error
    events = store.list_events(level="error")
    assert any(e["event_type"] == "job_error:backfill" for e in events)
    store.close()


async def _async_failing_scope(store):
    async with heartbeat_scope(store, "discord"):
        raise ValueError("simulated async failure")


def test_heartbeat_scope_works_as_async_context_manager(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    with pytest.raises(ValueError):
        asyncio.run(_async_failing_scope(store))
    hbs = {h["job_name"]: h for h in store.list_heartbeats()}
    assert hbs["discord"]["last_status"] == "error"
    store.close()


# ============================================================================
# 2. system_event 读写
# ============================================================================
def test_system_event_roundtrip(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.write_event("scan_failed", "error", "网络抖动",
                       payload={"exchange": "okx", "retry": 3})
    events = store.list_events(level="error")
    assert len(events) == 1
    e = events[0]
    assert e["event_type"] == "scan_failed"
    assert e["message"] == "网络抖动"
    assert e["payload"] == {"exchange": "okx", "retry": 3}
    # info 级别过滤
    store.write_event("scan_ok", "info", "完成 196 币")
    assert len(store.list_events(level="error")) == 1
    assert len(store.list_events(level="info")) == 1
    store.close()


# ============================================================================
# 3. data quality 检查能发现旧数据
# ============================================================================
def test_data_quality_detects_stale_snapshot(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    # 写一个 3 小时前的 scan_result + snapshot
    old_ts_ms = int(time.time() * 1000) - 3 * 3600_000
    from datetime import datetime, timezone
    iso = datetime.fromtimestamp(old_ts_ms / 1000, tz=timezone.utc).isoformat()
    store.save_result({"as_of": iso, "metrics": {"okx:X": {"funding_rate": 0.0001}}})
    _seed_snap(store, ts_ms=old_ts_ms, symbol="okx:X")

    out = data_quality.run_all_checks(store)
    assert out["ok"] is False                       # 某项 not ok
    assert out["checks"]["snapshot_freshness"]["ok"] is False
    assert out["checks"]["snapshot_freshness"]["age_minutes"] > 90
    store.close()


def test_data_quality_detects_insufficient_data_spike(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now_ms = int(time.time() * 1000)
    from datetime import datetime, timezone
    iso = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).isoformat()
    store.save_result({"as_of": iso, "metrics": {}})
    # 10 个币里 3 个 INSUFFICIENT_DATA → 30%（远超阈值 10%）
    for i in range(7):
        _seed_snap(store, ts_ms=now_ms, symbol=f"okx:N{i}",
                    final_state=FinalState.NORMAL_ROTATION)
    for i in range(3):
        _seed_snap(store, ts_ms=now_ms, symbol=f"okx:I{i}",
                    final_state=FinalState.INSUFFICIENT_DATA)
    out = data_quality.run_all_checks(store, now_ms=now_ms)
    insf = out["checks"]["insufficient_data"]
    assert insf["ok"] is False
    assert insf["count"] == 3
    assert abs(insf["ratio"] - 0.3) < 0.01
    store.close()


def test_data_quality_funding_missing(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    from datetime import datetime, timezone
    now_ms = int(time.time() * 1000)
    iso = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).isoformat()
    # 50% 缺 funding_rate（远超阈值 30%）
    store.save_result({
        "as_of": iso,
        "metrics": {
            "okx:A": {"funding_rate": 0.0001},
            "okx:B": {"funding_rate": None},
            "okx:C": {"funding_rate": 0.0002},
            "okx:D": {"funding_rate": None},
        },
    })
    out = data_quality.run_all_checks(store, now_ms=now_ms)
    fm = out["checks"]["funding_missing"]
    assert fm["ok"] is False
    assert fm["count"] == 2
    store.close()


def test_data_quality_treats_nan_as_missing(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    from datetime import datetime, timezone
    now_ms = int(time.time() * 1000)
    iso = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).isoformat()
    metric_ok = {"funding_rate": 0.0001, "mad21_pct_rank": 50,
                 "periods": {"1h": {"change_pct_rank": 50, "amp_pct_rank": 50,
                                     "atr_pct_rank": 50, "bandwidth_pct_rank": 50},
                              "4h": {"change_pct_rank": 50, "amp_pct_rank": 50,
                                     "atr_pct_rank": 50, "bandwidth_pct_rank": 50},
                              "1d": {"change_pct_rank": 50, "amp_pct_rank": 50,
                                     "atr_pct_rank": 50, "bandwidth_pct_rank": 50}}}
    metric_bad = json.loads(json.dumps(metric_ok))
    metric_bad["funding_rate"] = float("nan")
    metric_bad["periods"]["4h"]["atr_pct_rank"] = float("nan")
    store.save_result({"as_of": iso, "metrics": {"okx:OK": metric_ok,
                                                   "okx:BAD": metric_bad}})

    out = data_quality.run_all_checks(store, now_ms=now_ms)
    assert out["checks"]["funding_missing"]["count"] == 1
    assert out["checks"]["rank_missing"]["count"] == 1
    store.close()


# ============================================================================
# 4. backup-db 生成文件
# ============================================================================
def test_backup_to_creates_consistent_copy(tmp_path):
    src = tmp_path / "src.db"
    store = Store(str(src))
    store.write_event("test", "info", "before backup")
    dst = tmp_path / "backups" / "fx_20260101_010101.db"
    path = store.backup_to(str(dst))
    store.close()

    assert Path(path).exists()
    # 备份内容完整：读出该 event
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT * FROM system_event").fetchall()
    assert len(rows) == 1
    assert rows[0]["message"] == "before backup"
    con.close()


def test_backup_to_creates_parent_dir(tmp_path):
    src = tmp_path / "src.db"
    store = Store(str(src))
    dst = tmp_path / "deeply" / "nested" / "backup.db"
    store.backup_to(str(dst))
    assert dst.exists()
    store.close()


# ============================================================================
# 5. retention 不删除 watchlist + 删除范围正确
# ============================================================================
def test_retention_never_touches_watchlist(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.upsert_watchlist_entry("okx:BTC", "IMPORTANT", note="保留")
    # 即便 watchlist 是 100 年前更新的，retention 也不会动它
    cleanup(store, now_ms=int(time.time() * 1000) + 100 * 365 * 86400_000)
    assert store.get_watchlist_entry("okx:BTC") is not None


def test_retention_deletes_old_snapshots_keeps_new(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now_ms = int(time.time() * 1000)
    # 100 天前（>90 天默认阈值）→ 应被删
    _seed_snap(store, ts_ms=now_ms - 100 * 86400_000, symbol="okx:OLD")
    # 30 天前 → 应保留
    _seed_snap(store, ts_ms=now_ms - 30 * 86400_000, symbol="okx:NEW")
    stats = cleanup(store, now_ms=now_ms)
    assert stats["scan_snapshot"] == 1
    with store._lock:
        rows = store._conn.execute("SELECT symbol FROM scan_snapshot").fetchall()
    syms = [r["symbol"] for r in rows]
    assert "okx:OLD" not in syms
    assert "okx:NEW" in syms
    store.close()


def test_retention_deletes_old_events(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now_ms = int(time.time() * 1000)
    # 写一个 60 天前的事件（>30 天 → 删）
    old_ms = now_ms - 60 * 86400_000
    with store._lock:
        store._conn.execute(
            "INSERT INTO system_event(event_type, level, message, created_at) "
            "VALUES (?,?,?,?)",
            ("old", "info", "ancient", old_ms))
        store._conn.commit()
    # 写一个当前事件
    store.write_event("new", "info", "fresh")

    stats = cleanup(store, now_ms=now_ms)
    assert stats["system_event"] == 1
    events = store.list_events(limit=10)
    types = [e["event_type"] for e in events]
    assert "old" not in types
    assert "new" in types
    store.close()


def test_retention_blocks_attempts_against_watchlist_table(tmp_path):
    """delete_old_rows 显式拒绝对 symbol_watchlist 的清理。"""
    store = Store(str(tmp_path / "t.db"))
    store.upsert_watchlist_entry("okx:X", "IMPORTANT")
    with pytest.raises(ValueError):
        store.delete_old_rows("symbol_watchlist", "updated_at", 0)
    store.close()


# ============================================================================
# 6. Discord failed 会写 alert log
# ============================================================================
class _FailingNotifier:
    def __init__(self): self.sent = []
    async def send(self, t): raise RuntimeError("simulated 500")


class _OKNotifier:
    def __init__(self): self.sent = []
    async def send(self, t): self.sent.append(t)


def test_discord_failed_writes_alert_log_with_failed_status(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed_snap(store, ts_ms=now, symbol="okx:BAD",
                final_state=FinalState.BLOWOFF_UP, anomaly=80)
    router = AlertRouter(store, "http://hook", notifier=_FailingNotifier(),
                          clock=lambda: now)
    asyncio.run(router.dispatch())
    log = store.list_alert_log(symbol="okx:BAD")
    assert any(r["status"] == "failed" and "simulated 500" in (r["message"] or "")
                for r in log)
    # 失败的不应 mark cooldown → 下一轮还能尝试（仍会失败）
    assert store.alert_last_sent_at("okx:BAD", ALERT_BLOWOFF_UP) is None
    store.close()


def test_discord_sent_writes_alert_log_with_sent_status(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed_snap(store, ts_ms=now, symbol="okx:OK",
                final_state=FinalState.PANIC_DOWN, anomaly=85)
    router = AlertRouter(store, "http://hook", notifier=_OKNotifier(),
                          clock=lambda: now)
    asyncio.run(router.dispatch())
    log = store.list_alert_log(symbol="okx:OK")
    assert any(r["status"] == "sent" for r in log)
    store.close()


def test_discord_cooldown_writes_alert_log_with_cooldown_status(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed_snap(store, ts_ms=now, symbol="okx:COOL",
                final_state=FinalState.BLOWOFF_UP, anomaly=80)
    router = AlertRouter(store, "http://hook", notifier=_OKNotifier(),
                          cooldown_minutes=60, clock=lambda: now)
    asyncio.run(router.dispatch())
    # 立即重试 → cooldown 拦截
    asyncio.run(router.dispatch())
    log = store.list_alert_log(symbol="okx:COOL")
    statuses = [r["status"] for r in log]
    assert "sent" in statuses and "cooldown" in statuses
    store.close()


def test_recent_alert_stats_use_append_only_alert_log(tmp_path):
    """System 推送统计应统计每次 sent，而不是 cooldown UPSERT 状态行。"""
    store = Store(str(tmp_path / "t.db"))
    base = 1_700_000_000_000
    store.alert_mark_sent("okx:BTC", ALERT_PANIC_DOWN, base)
    store.alert_log_write("okx:BTC", ALERT_PANIC_DOWN, "sent", "first")
    store.alert_mark_sent("okx:BTC", ALERT_PANIC_DOWN, base + 3600_000)
    store.alert_log_write("okx:BTC", ALERT_PANIC_DOWN, "sent", "second")

    assert store.alert_last_sent_at("okx:BTC", ALERT_PANIC_DOWN) == base + 3600_000
    assert store.alert_send_count_since(0) == 2
    recent = store.recent_alert_sends(limit=10)
    assert len(recent) == 2
    assert all(r["symbol"] == "okx:BTC" for r in recent)
    store.close()


# ============================================================================
# 7. 端到端：service.get_system_status 暴露新字段
# ============================================================================
def test_get_system_status_exposes_heartbeats_and_quality(tmp_path):
    from fx.config import Settings
    from fx.data.base import DataProvider
    from fx.service import ScanService

    class _F(DataProvider):
        async def fetch_top_volume(self, n): return []
        async def fetch_ohlcv(self, *a, **kw): return None
        async def fetch_funding_history(self, *a): return []
        async def fetch_last_price(self, *a): return 0.0

    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_F())
    # 写一个心跳 + 一条错误事件
    with heartbeat_scope(store, "scan"):
        pass
    store.write_event("test_error", "error", "测试错误")

    st = svc.get_system_status()
    assert "heartbeats" in st
    assert any(h["job_name"] == "scan" for h in st["heartbeats"])
    assert "data_quality" in st
    assert "checks" in st["data_quality"]
    assert "recent_errors" in st
    assert any(e["event_type"] == "test_error" for e in st["recent_errors"])
    store.close()
