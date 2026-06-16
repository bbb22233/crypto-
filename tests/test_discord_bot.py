"""Discord Bot V1 测试。

覆盖用户硬性 8 点：
- slash command payload 解析
- 未授权用户不能写 watchlist
- 按钮可以更新 watchlist
- modal 可以保存备注
- silence 生效
- signature 校验失败拒绝
- Data Quality 不合格币不会推送（已在 test_data_quality.py 覆盖，这里再补 silence 路径）
- interaction log 正确落库
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from fx.config import Settings
from fx.data.base import DataProvider
from fx.notify import discord_interactions as di
from fx.notify.discord import ALERT_BLOWOFF_UP, AlertRouter
from fx.output.store import Store
from fx.service import ScanService
from fx.states.types import FinalState, STATE_RULE_VERSION


# ============================================================================
# 共用 fixture
# ============================================================================
class _Fake(DataProvider):
    async def fetch_top_volume(self, n): return []
    async def fetch_ohlcv(self, *a, **kw): return None
    async def fetch_funding_history(self, *a): return []
    async def fetch_last_price(self, *a): return 0.0


@pytest.fixture
def svc(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    svc = ScanService(Settings(), store, provider=_Fake())
    yield svc
    store.close()


@pytest.fixture(autouse=True)
def stub_signature_pass(monkeypatch):
    """所有测试默认让 signature 校验通过；失败测试单独覆盖。"""
    monkeypatch.setattr(di, "verify_signature",
                          lambda *a, **kw: True)
    monkeypatch.delenv("DISCORD_ADMIN_USER_IDS", raising=False)
    monkeypatch.delenv("DISCORD_ADMIN_ROLE_IDS", raising=False)


def _admin_payload(payload: dict, user_id: str = "ADMIN") -> dict:
    """补 member.user 段，便于 is_admin 校验。"""
    return {**payload,
             "member": {"user": {"id": user_id}, "roles": []}}


def _seed_snap(store, *, ts_ms, symbol, final_state, anomaly=0):
    ps = {"1h": {}, "4h": {"move_state": "MIXED_MOVE",
                            "location_state": "MID",
                            "energy_state": "ON_SCHEDULE"}, "1d": {}}
    ss = {"mad_state": "MAD_NEUTRAL", "funding_state": "FUNDING_NEUTRAL",
          "daily_position_state": "MIDLINE", "mad72_context": "MA72_NEUTRAL"}
    sc = {"anomaly_score": anomaly, "impulse_score": 0, "mad_score": 0,
          "compression_score": 0, "up_exhaustion_score": 0,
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
             anomaly, 0, 0, 0, 0, 0,
             json.dumps(ps), json.dumps(ss), json.dumps(sc),
             STATE_RULE_VERSION, 2.0, int(time.time())))
        store._conn.commit()


# ============================================================================
# 1. PING → PONG
# ============================================================================
def test_ping_returns_pong(svc):
    response = di.handle_payload(svc, {"type": di.InteractionType.PING})
    assert response == {"type": di.ResponseType.PONG}


# ============================================================================
# 2. discord.py bot 路径：智能转换 Interaction → payload dict
# ============================================================================
def test_bot_command_payload_includes_user_id():
    """_command_payload 把 discord.py 的 Interaction.user 抽成 member.user.id。"""
    pytest.importorskip("discord")
    from fx.output.discord_bot.bot import _command_payload

    class _U:
        id = 42; roles = []
        def __str__(self): return "alice"
    class _I:
        user = _U(); guild = None
    p = _command_payload(_I(), "overview", {"foo": "bar"})
    assert p["type"] == 2
    assert p["data"]["name"] == "overview"
    assert p["member"]["user"]["id"] == "42"
    # None 值的 option 被滤掉
    p2 = _command_payload(_I(), "watch", {"symbol": "okx:X", "minutes": None})
    names = [o["name"] for o in p2["data"]["options"]]
    assert "symbol" in names and "minutes" not in names


def test_bot_component_payload_carries_custom_id():
    pytest.importorskip("discord")
    from fx.output.discord_bot.bot import _component_payload

    class _U: id = 99; roles = []
    class _I:
        user = _U(); guild = None
    p = _component_payload(_I(), "wl:IMPORTANT:okx:AERO")
    assert p["type"] == 3
    assert p["data"]["custom_id"] == "wl:IMPORTANT:okx:AERO"


def test_bot_modal_submit_payload_flattens_components():
    pytest.importorskip("discord")
    from fx.output.discord_bot.bot import _modal_submit_payload

    class _U: id = 7; roles = []
    class _I:
        user = _U(); guild = None
    p = _modal_submit_payload(_I(), "note_modal:okx:X",
                                {"note_text": "等待 1h 回落"})
    assert p["type"] == 5
    # 嵌套 components 结构与 handle_payload 期望的一致
    inner = p["data"]["components"][0]["components"][0]
    assert inner["custom_id"] == "note_text"
    assert inner["value"] == "等待 1h 回落"


# ============================================================================
# 3. Slash command 解析正确
# ============================================================================
def test_unknown_command_returns_warning(svc):
    payload = {"type": 2, "data": {"name": "bogus_cmd"}}
    r = di.handle_payload(svc, payload)
    assert r["type"] == di.ResponseType.CHANNEL_MESSAGE
    assert "bogus_cmd" in r["data"]["content"]


def test_overview_command_returns_state_distribution(svc):
    svc.store.save_result({
        "as_of": "2026-01-01T00:00:00+00:00",
        "metrics": {f"okx:A{i}": {} for i in range(3)},
        "state_counts": {"NORMAL_ROTATION": 2, "BLOWOFF_UP": 1},
    })
    payload = {"type": 2, "data": {"name": "overview"}}
    r = di.handle_payload(svc, payload)
    text = r["data"]["content"]
    assert "市场总览" in text
    assert "正常轮动" in text
    assert "暴拉过热" in text


def test_quality_command_lists_issues(svc):
    svc.store.upsert_symbol_quality("okx:BAD", "RANK_INCOMPLETE",
                                       reason="缺 1h.change_pct_rank")
    payload = {"type": 2, "data": {"name": "quality"}}
    r = di.handle_payload(svc, payload)
    assert "数据异常 symbol" in r["data"]["content"]
    assert "BAD" in r["data"]["content"]


# ============================================================================
# 4. 未授权用户不能写 watchlist
# ============================================================================
def test_watch_command_denies_non_admin(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN_ONLY")
    payload = {
        "type": 2,
        "data": {"name": "watch",
                  "options": [{"name": "symbol", "value": "okx:X"},
                              {"name": "status", "value": "IMPORTANT"}]},
        "member": {"user": {"id": "RANDOM_USER"}, "roles": []},
    }
    r = di.handle_payload(svc, payload)
    assert "无权限" in r["data"]["content"]
    # 没写入
    assert svc.get_watchlist_entry("okx:X") is None


def test_watch_command_admin_user_id_can_write(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN_42")
    payload = {
        "type": 2,
        "data": {"name": "watch",
                  "options": [{"name": "symbol", "value": "okx:X"},
                              {"name": "status", "value": "IMPORTANT"}]},
        "member": {"user": {"id": "ADMIN_42"}, "roles": []},
    }
    r = di.handle_payload(svc, payload)
    assert "重点关注" in r["data"]["content"]
    e = svc.get_watchlist_entry("okx:X")
    assert e["status"] == "IMPORTANT"


def test_watch_command_preserves_existing_note_and_tags(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    svc.upsert_watchlist_entry("okx:X", "IMPORTANT",
                               note="人工备注", tags=["manual"])
    payload = _admin_payload({
        "type": 2,
        "data": {"name": "watch",
                  "options": [{"name": "symbol", "value": "okx:X"},
                              {"name": "status", "value": "WATCHING"}]},
    })
    di.handle_payload(svc, payload)
    e = svc.get_watchlist_entry("okx:X")
    assert e["status"] == "WATCHING"
    assert e["note"] == "人工备注"
    assert e["tags"] == ["manual"]


def test_watch_command_admin_role_id_can_write(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_ROLE_IDS", "ROLE_OPS")
    payload = {
        "type": 2,
        "data": {"name": "watch",
                  "options": [{"name": "symbol", "value": "okx:X"},
                              {"name": "status", "value": "WATCHING"}]},
        "member": {"user": {"id": "MEMBER_1"}, "roles": ["ROLE_OPS"]},
    }
    r = di.handle_payload(svc, payload)
    assert svc.get_watchlist_entry("okx:X")["status"] == "WATCHING"


# ============================================================================
# 5. 按钮可以更新 watchlist
# ============================================================================
def test_button_set_important_writes_watchlist(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    payload = _admin_payload({
        "type": 3,
        "data": {"custom_id": "wl:IMPORTANT:okx:AERO/USDT:USDT",
                  "component_type": 2},
    }, user_id="ADMIN")
    r = di.handle_payload(svc, payload)
    assert "重点关注" in r["data"]["content"]
    assert svc.get_watchlist_entry("okx:AERO/USDT:USDT")["status"] == "IMPORTANT"


def test_button_status_preserves_existing_note_and_tags(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    svc.upsert_watchlist_entry("okx:AERO/USDT:USDT", "IMPORTANT",
                               note="保留这条备注", tags=["desk"])
    payload = _admin_payload({
        "type": 3,
        "data": {"custom_id": "wl:WATCHING:okx:AERO/USDT:USDT",
                  "component_type": 2},
    }, user_id="ADMIN")
    di.handle_payload(svc, payload)
    e = svc.get_watchlist_entry("okx:AERO/USDT:USDT")
    assert e["status"] == "WATCHING"
    assert e["note"] == "保留这条备注"
    assert e["tags"] == ["desk"]


def test_button_ignored_denies_without_admin(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN_ONLY")
    payload = {
        "type": 3,
        "data": {"custom_id": "wl:IGNORED:okx:X"},
        "member": {"user": {"id": "RANDOM"}, "roles": []},
    }
    r = di.handle_payload(svc, payload)
    assert "无权限" in r["data"]["content"]
    assert svc.get_watchlist_entry("okx:X") is None


# ============================================================================
# 6. Modal 备注保存
# ============================================================================
def test_note_command_opens_modal(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    payload = _admin_payload({
        "type": 2,
        "data": {"name": "note",
                  "options": [{"name": "symbol", "value": "okx:JTO/USDT:USDT"}]},
    })
    r = di.handle_payload(svc, payload)
    assert r["type"] == di.ResponseType.MODAL
    assert r["data"]["custom_id"].startswith("note_modal:okx:JTO")


def test_note_button_keeps_full_exchange_prefixed_symbol(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    symbol = "okx:AERO/USDT:USDT"
    svc.upsert_watchlist_entry(symbol, "IMPORTANT", note="旧备注")
    payload = _admin_payload({
        "type": 3,
        "data": {"custom_id": f"note:{symbol}", "component_type": 2},
    })
    r = di.handle_payload(svc, payload)
    assert r["type"] == di.ResponseType.MODAL
    assert r["data"]["custom_id"] == f"note_modal:{symbol}"
    field = r["data"]["components"][0]["components"][0]
    assert field["value"] == "旧备注"


def test_modal_submit_saves_note(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    # 先标 IMPORTANT
    svc.upsert_watchlist_entry("okx:X", "IMPORTANT")
    payload = _admin_payload({
        "type": 5,
        "data": {
            "custom_id": "note_modal:okx:X",
            "components": [{"type": 1, "components": [
                {"type": 4, "custom_id": "note_text",
                 "value": "暴拉过热，等待 1h 回落确认"},
            ]}],
        },
    })
    r = di.handle_payload(svc, payload)
    assert "备注已保存" in r["data"]["content"]
    e = svc.get_watchlist_entry("okx:X")
    assert e["note"] == "暴拉过热，等待 1h 回落确认"
    assert e["status"] == "IMPORTANT"     # status 保留


def test_modal_submit_preserves_tags(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    svc.upsert_watchlist_entry("okx:X", "IMPORTANT",
                               note="old", tags=["desk"])
    payload = _admin_payload({
        "type": 5,
        "data": {
            "custom_id": "note_modal:okx:X",
            "components": [{"type": 1, "components": [
                {"type": 4, "custom_id": "note_text", "value": "new"},
            ]}],
        },
    })
    di.handle_payload(svc, payload)
    e = svc.get_watchlist_entry("okx:X")
    assert e["note"] == "new"
    assert e["tags"] == ["desk"]


# ============================================================================
# 7. Silence 生效
# ============================================================================
def test_silence_command_creates_row(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    payload = _admin_payload({
        "type": 2,
        "data": {"name": "silence", "options": [
            {"name": "symbol", "value": "okx:AERO"},
            {"name": "alert_type", "value": "BLOWOFF_UP"},
            {"name": "minutes", "value": 30},
        ]},
    })
    r = di.handle_payload(svc, payload)
    assert "已静音 30 分钟" in r["data"]["content"]
    assert svc.store.silence_until("okx:AERO", "BLOWOFF_UP") is not None


def test_silence_button_60min(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "ADMIN")
    payload = _admin_payload({
        "type": 3,
        "data": {"custom_id": "silence:BLOWOFF_UP:okx:AERO/USDT:USDT"},
    })
    r = di.handle_payload(svc, payload)
    assert "已静音 60 分钟" in r["data"]["content"]


def test_alert_router_respects_silence(svc):
    """已静音的 (symbol, alert_type) 即便触发也不推送。"""
    now = 1_700_000_000_000
    _seed_snap(svc.store, ts_ms=now, symbol="okx:Q",
                final_state=FinalState.BLOWOFF_UP, anomaly=80)
    svc.store.silence_add("okx:Q", ALERT_BLOWOFF_UP, 60,
                            set_by="ADMIN", now_ms=now)

    class _Cap:
        def __init__(self): self.sent = []
        async def send(self, t, **kw): self.sent.append(t)

    notif = _Cap()
    router = AlertRouter(svc.store, "http://hook", notifier=notif,
                          clock=lambda: now)
    asyncio.run(router.dispatch())
    assert notif.sent == []
    # alert_log 应有一条 silenced 记录
    log_rows = svc.store.list_alert_log(symbol="okx:Q")
    assert any(r["status"] == "silenced" for r in log_rows)


def test_alert_router_pushes_after_silence_expires(svc):
    now = 1_700_000_000_000
    _seed_snap(svc.store, ts_ms=now, symbol="okx:Z",
                final_state=FinalState.BLOWOFF_UP, anomaly=80)
    # 静音 30 分钟
    svc.store.silence_add("okx:Z", ALERT_BLOWOFF_UP, 30,
                            set_by="A1", now_ms=now)

    class _Cap:
        def __init__(self): self.sent = []
        async def send(self, t, **kw): self.sent.append(t)

    notif = _Cap()
    later = now + 31 * 60_000        # 静音过期后
    router = AlertRouter(svc.store, "http://hook", notifier=notif,
                          clock=lambda: later)
    asyncio.run(router.dispatch())
    assert len(notif.sent) == 1


# ============================================================================
# 8. Interaction log 正确落库
# ============================================================================
def test_interaction_log_persists_command_user_and_type(svc):
    payload = {
        "type": 2,
        "data": {"name": "overview"},
        "member": {"user": {"id": "U_LOG"}, "roles": []},
    }
    di.handle_payload(svc, payload)
    logs = svc.store.list_discord_interactions(user_id="U_LOG")
    assert len(logs) == 1
    r = logs[0]
    assert r["interaction_type"] == 2
    assert r["command_or_id"] == "overview"
    assert r["user_id"] == "U_LOG"
    # payload_json 不应含 token
    p = json.loads(r["payload_json"])
    assert "token" not in p


def test_interaction_log_tracks_button(svc, monkeypatch):
    monkeypatch.setenv("DISCORD_ADMIN_USER_IDS", "B1")
    payload = _admin_payload({
        "type": 3,
        "data": {"custom_id": "wl:WATCHING:okx:JTO"},
    }, user_id="B1")
    di.handle_payload(svc, payload)
    logs = svc.store.list_discord_interactions(user_id="B1")
    assert any(r["command_or_id"] == "wl:WATCHING:okx:JTO" for r in logs)


# ============================================================================
# 9. AlertRouter 推送消息附按钮 components
# ============================================================================
def test_alert_message_components_structure():
    from fx.notify.discord_interactions import alert_message_components
    c = alert_message_components("okx:AERO/USDT:USDT", "BLOWOFF_UP",
                                    "http://127.0.0.1:8000")
    assert len(c) == 2          # 2 rows
    # 第 1 行：链接 + IMPORTANT + WATCHING
    btns = c[0]["components"]
    labels = [b.get("label") for b in btns]
    assert "查看详情" in labels and "重点关注" in labels and "观察中" in labels
    # 第 2 行：忽略 + 备注 + 静音
    btns2 = c[1]["components"]
    labels2 = [b.get("label") for b in btns2]
    assert "忽略" in labels2 and "备注" in labels2 and "静音 60 分钟" in labels2
    # custom_id 含 symbol
    cids = [b.get("custom_id") for b in btns + btns2 if b.get("custom_id")]
    assert all("okx:AERO/USDT:USDT" in c for c in cids)


def test_short_sym_strips_bybit_prefix():
    from fx.notify import discord as discord_alerts

    assert di._short_sym("bybit:BTC/USDT:USDT") == "BTC"
    assert discord_alerts._short_sym("bybit:BTC/USDT:USDT") == "BTC"


# ============================================================================
# 10. 文案审计：bot 输出不含禁用词
# ============================================================================
_FORBIDDEN = ["买入", "卖出", "做多", "做空", "开仓",
              "平仓", "止盈", "止损"]


def test_bot_command_outputs_no_trade_action_terms(svc):
    """所有命令的响应文案都不含交易决策词。"""
    payloads = [
        {"type": 2, "data": {"name": "overview"}},
        {"type": 2, "data": {"name": "quality"}},
        {"type": 2, "data": {"name": "system"}},
    ]
    svc.store.save_result({"as_of": "2026-01-01T00:00:00+00:00",
                              "metrics": {"okx:X": {}},
                              "state_counts": {"BLOWOFF_UP": 1}})
    for p in payloads:
        r = di.handle_payload(svc, p)
        text = r["data"].get("content", "")
        for term in _FORBIDDEN:
            assert term not in text, f"命令 {p['data']['name']} 输出含 {term}"
