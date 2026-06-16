"""Discord Webhook V1 测试。

覆盖用户硬性要求：
- payload 格式正确（symbol/boards/4h/MAD/funding/scores/link 都在）
- cooldown 生效（同 symbol+alert_type 60 分钟内不重发）
- 非推送状态不发送（NORMAL_ROTATION / INSUFFICIENT / LOW_VOL_COMPRESSION 等）
- webhook 失败不抛
- 同 symbol 多榜共振只推一条合并消息
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import List

import pytest

from fx.output.store import Store
from fx.states.types import FinalState, STATE_RULE_VERSION
from fx.notify.discord import (ALERT_ANOMALY_TOP, ALERT_BLOWOFF_UP,
                                 ALERT_EXHAUSTION_TOP, ALERT_PANIC_DOWN,
                                 AlertRouter, format_alert_text,
                                 select_candidates)


# ============================================================================
# 工具：fake notifier、snapshot 注入
# ============================================================================
class _CapturingNotifier:
    def __init__(self, fail_on=None):
        self.sent: List[str] = []
        self.fail_on = fail_on or set()  # set of symbols that trigger failure

    async def send(self, text: str):
        # 找出含哪个 symbol 决定要不要 fail（用于测失败不抛）
        for sym in self.fail_on:
            if sym.split(":")[-1].split("/")[0] in text:
                raise RuntimeError("simulated webhook failure")
        self.sent.append(text)


def _seed(store, *, ts_ms, symbol, final_state=FinalState.NORMAL_ROTATION,
          price=100.0, anomaly=0.0, impulse=0.0, mad=0.0,
          compression=0.0, up_ex=0.0, dn_ex=0.0,
          p4h_move="MIXED_MOVE", p4h_loc="MID", p4h_energy="ON_SCHEDULE",
          mad_state="MAD_NEUTRAL", funding_state="FUNDING_NEUTRAL"):
    ps = {"1h": {}, "4h": {"move_state": p4h_move, "location_state": p4h_loc,
                            "energy_state": p4h_energy}, "1d": {}}
    ss = {"mad_state": mad_state, "funding_state": funding_state,
          "daily_position_state": "MIDLINE", "mad72_context": "MA72_NEUTRAL"}
    sc = {"anomaly_score": anomaly, "impulse_score": impulse, "mad_score": mad,
          "compression_score": compression, "up_exhaustion_score": up_ex,
          "down_exhaustion_score": dn_ex}
    with store._lock:
        store._conn.execute(
            "INSERT INTO scan_snapshot(run_id, timestamp, symbol, price, "
            "final_state, main_tf, anomaly_score, impulse_score, "
            "compression_score, mad_score, up_exhaustion_score, "
            "down_exhaustion_score, period_states_json, symbol_state_json, "
            "scores_json, state_version, current_4h_atr_pct, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("r", ts_ms, symbol, price, final_state, "4h",
             anomaly, impulse, compression, mad, up_ex, dn_ex,
             json.dumps(ps), json.dumps(ss), json.dumps(sc),
             STATE_RULE_VERSION, 2.0, int(time.time())))
        store._conn.commit()


# ============================================================================
# 1. payload 格式
# ============================================================================
def test_format_alert_text_contains_all_required_fields():
    snap = {
        "symbol": "okx:AERO/USDT:USDT", "price": 0.4896,
        "final_state": FinalState.BLOWOFF_UP,
        "period_states": {"4h": {"move_state": "UP_EXTREME",
                                  "location_state": "OUTSIDE_UP",
                                  "energy_state": "EXHAUSTED"}},
        "symbol_state": {"mad_state": "MAD_HIGH", "funding_state": "LONG_CROWDED"},
        "scores": {"anomaly_score": 80.0, "impulse_score": 85.0,
                    "up_exhaustion_score": 80.0, "down_exhaustion_score": 0,
                    "mad_score": 60.0, "compression_score": 0},
    }
    boards = {
        "anomaly_board": [{"symbol": "okx:AERO/USDT:USDT", "score": 80}],
        "impulse_board": [{"symbol": "okx:XX"},
                           {"symbol": "okx:AERO/USDT:USDT", "score": 85}],
        "exhaustion_board": [{"symbol": "okx:AERO/USDT:USDT", "score": 80,
                               "direction": "up"}],
        "mad_board": [], "compression_board": [],
    }
    candidate = {"symbol": "okx:AERO/USDT:USDT",
                  "primary": ALERT_BLOWOFF_UP,
                  "triggers": [ALERT_BLOWOFF_UP, ALERT_ANOMALY_TOP,
                               ALERT_EXHAUSTION_TOP],
                  "extras": {}}
    text = format_alert_text(candidate, snap, boards,
                              "http://127.0.0.1:8000")
    # 关键字段必须都在
    assert "[BLOWOFF_UP]" in text
    assert "AERO" in text
    assert "0.4896" in text
    assert "anomaly #1" in text and "exhaustion #1" in text and "impulse #2" in text
    assert "UP_EXTREME" in text and "OUTSIDE_UP" in text and "EXHAUSTED" in text
    assert "MAD_HIGH" in text
    assert "LONG_CROWDED" in text
    assert "anomaly 80" in text and "impulse 85" in text
    assert "暴拉过热" in text or "暴拉過熱" in text or "追高风险" in text
    # Deep link query param + URL encode
    assert "/?symbol=" in text
    assert "okx%3AAERO%2FUSDT%3AUSDT" in text
    # Multi-trigger marker
    assert "同时触发" in text


# ============================================================================
# 2. select_candidates：只挑符合规则的 state + 合并 same symbol
# ============================================================================
def test_select_candidates_picks_only_alert_states():
    """NORMAL / INSUFFICIENT / LOW_VOL_COMPRESSION 等不进推送候选。"""
    snaps = [
        {"symbol": "okx:N", "final_state": FinalState.NORMAL_ROTATION,
         "anomaly_score": 0},
        {"symbol": "okx:I", "final_state": FinalState.INSUFFICIENT_DATA,
         "anomaly_score": 0},
        {"symbol": "okx:L", "final_state": FinalState.LOW_VOL_COMPRESSION,
         "anomaly_score": 0},
        {"symbol": "okx:B", "final_state": FinalState.BLOWOFF_UP,
         "anomaly_score": 80},
    ]
    boards = {"anomaly_board": [], "exhaustion_board": [],
              "impulse_board": [], "mad_board": [], "compression_board": []}
    cand = select_candidates(snaps, boards, top_n=3)
    assert "okx:B" in cand
    assert "okx:N" not in cand
    assert "okx:I" not in cand
    assert "okx:L" not in cand


def test_select_candidates_consolidates_same_symbol():
    """AERO 同时是 BLOWOFF_UP + anomaly top + exhaustion top → 1 个 candidate 含 3 个 triggers。"""
    snaps = [{"symbol": "okx:AERO", "final_state": FinalState.BLOWOFF_UP}]
    boards = {
        "anomaly_board": [{"symbol": "okx:AERO", "score": 80}],
        "exhaustion_board": [{"symbol": "okx:AERO", "score": 80, "direction": "up"}],
        "impulse_board": [], "mad_board": [], "compression_board": [],
    }
    cand = select_candidates(snaps, boards, top_n=3)
    assert len(cand) == 1
    c = cand["okx:AERO"]
    assert set(c["triggers"]) >= {ALERT_BLOWOFF_UP, ALERT_ANOMALY_TOP,
                                    ALERT_EXHAUSTION_TOP}
    # primary 取最高严重度 → BLOWOFF_UP（PANIC_DOWN > BLOWOFF_UP > CHAOS > EXHAUST > ANOMALY）
    assert c["primary"] == ALERT_BLOWOFF_UP


def test_select_candidates_top_n_cap():
    """anomaly Top 3 / exhaustion Top 3 限制生效。"""
    snaps = []
    boards = {
        "anomaly_board": [{"symbol": f"okx:A{i}"} for i in range(10)],
        "exhaustion_board": [{"symbol": f"okx:E{i}"} for i in range(10)],
        "impulse_board": [], "mad_board": [], "compression_board": [],
    }
    cand = select_candidates(snaps, boards, top_n=3)
    # 6 个 symbol（A0-A2, E0-E2），不含 A3+ / E3+
    assert set(cand.keys()) == {"okx:A0", "okx:A1", "okx:A2",
                                  "okx:E0", "okx:E1", "okx:E2"}


# ============================================================================
# 3. AlertRouter.dispatch：cooldown
# ============================================================================
def test_dispatch_blocks_repeat_within_cooldown(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed(store, ts_ms=now, symbol="okx:AERO",
           final_state=FinalState.BLOWOFF_UP, anomaly=80)
    notif = _CapturingNotifier()
    clock = [now]
    router = AlertRouter(store, "http://hook", cooldown_minutes=60,
                         notifier=notif, clock=lambda: clock[0])
    stats1 = asyncio.run(router.dispatch())
    assert stats1["sent"] == 1
    # 立即重试 → cooldown 拦截
    clock[0] = now + 10 * 60 * 1000   # +10 分钟
    stats2 = asyncio.run(router.dispatch())
    assert stats2["after_cooldown"] == 0
    assert stats2["sent"] == 0
    assert len(notif.sent) == 1
    store.close()


def test_dispatch_allows_after_cooldown_expiry(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed(store, ts_ms=now, symbol="okx:AERO",
           final_state=FinalState.BLOWOFF_UP, anomaly=80)
    notif = _CapturingNotifier()
    clock = [now]
    router = AlertRouter(store, "http://hook", cooldown_minutes=60,
                         notifier=notif, clock=lambda: clock[0])
    asyncio.run(router.dispatch())
    # 61 分钟后再触发
    clock[0] = now + 61 * 60 * 1000
    stats2 = asyncio.run(router.dispatch())
    assert stats2["sent"] == 1
    assert len(notif.sent) == 2
    store.close()


def test_dispatch_cooldown_is_per_symbol_alert_type(tmp_path):
    """两个不同 symbol 同时触发，各自独立 cooldown。"""
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed(store, ts_ms=now, symbol="okx:A",
           final_state=FinalState.BLOWOFF_UP, anomaly=80)
    _seed(store, ts_ms=now, symbol="okx:B",
           final_state=FinalState.BLOWOFF_UP, anomaly=70)
    notif = _CapturingNotifier()
    router = AlertRouter(store, "http://hook", cooldown_minutes=60,
                         notifier=notif, clock=lambda: now)
    stats = asyncio.run(router.dispatch())
    assert stats["sent"] == 2
    assert len(notif.sent) == 2
    store.close()


# ============================================================================
# 4. webhook 失败不抛
# ============================================================================
def test_dispatch_webhook_failure_does_not_raise(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed(store, ts_ms=now, symbol="okx:OK",
           final_state=FinalState.BLOWOFF_UP, anomaly=80)
    _seed(store, ts_ms=now, symbol="okx:FAIL",
           final_state=FinalState.PANIC_DOWN, anomaly=85)
    notif = _CapturingNotifier(fail_on={"okx:FAIL"})
    router = AlertRouter(store, "http://hook", cooldown_minutes=60,
                         notifier=notif, clock=lambda: now)
    # 不应抛
    stats = asyncio.run(router.dispatch())
    # 1 个成功，1 个失败，但 dispatch 不抛
    assert stats["sent"] == 1
    assert stats["failed"] == 1
    # 失败的没 mark cooldown → 下一轮还能重试
    again = asyncio.run(router.dispatch())
    # 同 clock 调用，OK 被冷却拦截，FAIL 仍尝试（再次失败）
    assert again["after_cooldown"] == 1
    store.close()


# ============================================================================
# 5. 未配置 webhook 不出错
# ============================================================================
def test_dispatch_skips_when_no_webhook_url(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    _seed(store, ts_ms=int(time.time() * 1000), symbol="okx:X",
           final_state=FinalState.BLOWOFF_UP, anomaly=80)
    router = AlertRouter(store, webhook_url=None)
    stats = asyncio.run(router.dispatch())
    assert stats["skipped_no_webhook"] == 1
    assert stats["sent"] == 0
    store.close()


# ============================================================================
# 6. 同 symbol 多榜共振 → 单条消息
# ============================================================================
def test_dispatch_sends_one_message_per_symbol(tmp_path):
    """AERO 触发 BLOWOFF_UP + anomaly Top1 + exhaustion Top1 = 1 条消息（合并）。"""
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed(store, ts_ms=now, symbol="okx:AERO",
           final_state=FinalState.BLOWOFF_UP,
           anomaly=80, up_ex=80,
           p4h_move="UP_EXTREME", p4h_loc="OUTSIDE_UP", p4h_energy="EXHAUSTED",
           mad_state="MAD_HIGH", funding_state="LONG_CROWDED")
    notif = _CapturingNotifier()
    router = AlertRouter(store, "http://hook", cooldown_minutes=60,
                         notifier=notif, clock=lambda: now)
    stats = asyncio.run(router.dispatch())
    assert stats["sent"] == 1
    assert len(notif.sent) == 1
    msg = notif.sent[0]
    # 单条消息包含 3 个触发标记
    assert "BLOWOFF_UP" in msg
    assert "同时触发" in msg
    assert "anomaly_top" in msg or "anomaly #" in msg
    assert "exhaustion_top" in msg or "exhaustion #" in msg
    store.close()


# ============================================================================
# 7. 端到端：完整 dispatch 检查 cooldown 表持久化
# ============================================================================
def test_cooldown_persists_to_alert_send_log(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    now = 1_700_000_000_000
    _seed(store, ts_ms=now, symbol="okx:P",
           final_state=FinalState.PANIC_DOWN, anomaly=85)
    notif = _CapturingNotifier()
    router = AlertRouter(store, "http://hook", notifier=notif,
                         clock=lambda: now)
    asyncio.run(router.dispatch())
    # 应该在 alert_send_log 留下一行
    last = store.alert_last_sent_at("okx:P", ALERT_PANIC_DOWN)
    assert last == now
    store.close()
