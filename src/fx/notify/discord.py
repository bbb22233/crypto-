"""Discord Webhook V1 —— 重要状态推送。

定位：**系统发现重要状态 → Discord → 用户点回 dashboard 看 Drilldown**。
不是交易信号、不发买卖建议、不刷屏。

V1 只推这些：
- PANIC_DOWN / BLOWOFF_UP / CHAOS_NO_TRADE（state 触发）
- anomaly_board Top 3 / exhaustion_board Top 3（榜单触发）

不推：压缩榜、MAD 榜、impulse 榜、NORMAL_ROTATION、INSUFFICIENT_DATA。

防刷屏机制：
- 每个 (symbol, alert_type) 60 分钟冷却（持久化在 alert_send_log，重启不丢）
- 同一 symbol 多重触发 → 合并为一条消息，按最高严重度分配 cooldown key
- 失败永不抛 —— 推送失败只记 warning，绝不阻塞扫描主流程
"""

from __future__ import annotations

import asyncio
import logging
import time
import urllib.parse
from typing import Dict, List, Optional, Tuple

from ..states.types import FinalState

log = logging.getLogger(__name__)

# ============================================================================
# Alert 类型常量
# ============================================================================
ALERT_PANIC_DOWN = "PANIC_DOWN"
ALERT_BLOWOFF_UP = "BLOWOFF_UP"
ALERT_CHAOS_NO_TRADE = "CHAOS_NO_TRADE"
ALERT_ANOMALY_TOP = "anomaly_top"
ALERT_EXHAUSTION_TOP = "exhaustion_top"
# IMPORTANT bypass：人工标 IMPORTANT 的 symbol 进入 UP/DOWN_EXHAUSTION 状态时
# 即便不在 exhaustion Top 3，也会被推送（用户重点关注的 symbol 不能漏）。
ALERT_UP_EXHAUSTION_STATE = "up_exhaustion_state"
ALERT_DOWN_EXHAUSTION_STATE = "down_exhaustion_state"

# 严重度优先级（高 → 低）。合并 alerts 时取最高为 primary，cooldown key 也按它走。
_SEVERITY_ORDER = [
    ALERT_PANIC_DOWN,
    ALERT_BLOWOFF_UP,
    ALERT_CHAOS_NO_TRADE,
    ALERT_UP_EXHAUSTION_STATE,
    ALERT_DOWN_EXHAUSTION_STATE,
    ALERT_EXHAUSTION_TOP,
    ALERT_ANOMALY_TOP,
]
_SEVERITY_RANK = {t: i for i, t in enumerate(_SEVERITY_ORDER)}

# State → alert type 直接映射（仅这 3 个会被推送）
_STATE_ALERTS = {
    FinalState.PANIC_DOWN: ALERT_PANIC_DOWN,
    FinalState.BLOWOFF_UP: ALERT_BLOWOFF_UP,
    FinalState.CHAOS_NO_TRADE: ALERT_CHAOS_NO_TRADE,
}
# IMPORTANT 才解锁的额外 state alerts
_IMPORTANT_STATE_ALERTS = {
    FinalState.UP_EXHAUSTION: ALERT_UP_EXHAUSTION_STATE,
    FinalState.DOWN_EXHAUSTION: ALERT_DOWN_EXHAUSTION_STATE,
}

_MEANINGS = {
    ALERT_PANIC_DOWN: "🛑 恐慌下跌：價格急跌，做多的人有清算風險，僅供觀察。",
    ALERT_BLOWOFF_UP: "🔥 暴拉過熱：短時間暴漲，追高風險大，可能準備回落了。",
    ALERT_CHAOS_NO_TRADE: "🌀 方向混亂：短週期多空打架，方向不明確，先觀望。",
    ALERT_ANOMALY_TOP: "⚠️ 異常波動：這幣走勢異常，波動或位置偏離正常範圍。",
    ALERT_EXHAUSTION_TOP: "📉 漲/跌過頭：這一波可能力竭了，走勢可能反轉。",
    ALERT_UP_EXHAUSTION_STATE: "📈 可能見頂（重點關注）：漲勢衰竭，可能開始跌了，僅供觀察。",
    ALERT_DOWN_EXHAUSTION_STATE: "📈 可能見底（重點關注）：跌勢衰竭，可能開始反彈了，僅供觀察。",
}

# Watchlist 状态字符串（避免引入循环依赖，直接用字面量）
_WATCH_IGNORED = "IGNORED"
_WATCH_IMPORTANT = "IMPORTANT"

# Data quality 阻塞集（与 fx.states.quality.BLOCKED_FROM_BOARDS 同义，避免循环）
_QUALITY_BLOCKED = {"STALE_DATA", "QUARANTINED", "RANK_INCOMPLETE"}
_QUALITY_FUNDING_INCOMPLETE = "FUNDING_INCOMPLETE"


# ============================================================================
# 候选选择（纯函数）
# ============================================================================
def select_candidates(snapshots: List[dict], boards: Dict[str, list],
                       watchlist_map: Optional[Dict[str, dict]] = None,
                       quality_map: Optional[Dict[str, dict]] = None,
                       top_n: int = 3) -> Dict[str, dict]:
    """从 snapshot + boards 选出该推送的候选，按 symbol 合并多重触发。

    ``watchlist_map``: ``{symbol: entry_dict}``。两条规则：
      - IGNORED symbol 一律不进候选（即便触发任何 alert 也不推）
      - IMPORTANT symbol 进入 UP/DOWN_EXHAUSTION 状态时，即便不在 Top 3 也推
        （新增 alert type up_exhaustion_state / down_exhaustion_state）

    ``quality_map``: ``{symbol: quality_dict}``。
      - STALE_DATA / QUARANTINED / RANK_INCOMPLETE: 一律不推
      - FUNDING_INCOMPLETE: 仍推送，文案里加「资金费率不足」标注

    返回 ``{symbol: candidate_dict}``，candidate 含 ``triggers``（list of alert_type）
    与 ``primary``（最高严重度），可能含 ``quality_note`` 提示。
    """
    bag: Dict[str, dict] = {}
    watchlist_map = watchlist_map or {}
    quality_map = quality_map or {}

    def _is_ignored(sym: str) -> bool:
        return (watchlist_map.get(sym) or {}).get("status") == _WATCH_IGNORED

    def _is_important(sym: str) -> bool:
        return (watchlist_map.get(sym) or {}).get("status") == _WATCH_IMPORTANT

    def _is_quality_blocked(sym: str) -> bool:
        return (quality_map.get(sym) or {}).get("status") in _QUALITY_BLOCKED

    def _quality_note(sym: str) -> Optional[str]:
        st = (quality_map.get(sym) or {}).get("status")
        return st if st == _QUALITY_FUNDING_INCOMPLETE else None

    def _push(sym: str, alert_type: str, extra: Optional[dict] = None):
        if _is_ignored(sym):
            return
        if _is_quality_blocked(sym):
            return
        c = bag.setdefault(sym, {"symbol": sym, "triggers": [], "extras": {},
                                   "quality_note": _quality_note(sym)})
        if alert_type not in c["triggers"]:
            c["triggers"].append(alert_type)
        if extra:
            c["extras"][alert_type] = extra

    # 1. 单态触发：PANIC_DOWN / BLOWOFF_UP / CHAOS_NO_TRADE（不分关注度）
    for snap in snapshots:
        sym = snap.get("symbol")
        st = snap.get("final_state")
        alert_type = _STATE_ALERTS.get(st)
        if alert_type:
            _push(sym, alert_type, extra={"snapshot": snap})
        # IMPORTANT bypass：UP/DOWN_EXHAUSTION 也算触发
        if _is_important(sym):
            extra_alert = _IMPORTANT_STATE_ALERTS.get(st)
            if extra_alert:
                _push(sym, extra_alert, extra={"snapshot": snap})

    # 2. Anomaly Top N
    for i, row in enumerate(boards.get("anomaly_board", [])[:top_n], start=1):
        _push(row["symbol"], ALERT_ANOMALY_TOP,
              extra={"rank": i, "score": row.get("score"), "row": row})

    # 3. Exhaustion Top N
    for i, row in enumerate(boards.get("exhaustion_board", [])[:top_n], start=1):
        _push(row["symbol"], ALERT_EXHAUSTION_TOP,
              extra={"rank": i, "score": row.get("score"),
                      "direction": row.get("direction"), "row": row})

    # 选 primary（按严重度）
    for c in bag.values():
        c["primary"] = min(c["triggers"], key=lambda t: _SEVERITY_RANK.get(t, 999))
    return bag


# ============================================================================
# 文案格式化
# ============================================================================
def _short_sym(symbol: str) -> str:
    for prefix in ("okx:", "binance:", "bybit:"):
        if symbol.startswith(prefix):
            symbol = symbol[len(prefix):]
            break
    return symbol.replace("/USDT:USDT", "")


def _detail_link(dashboard_url: str, symbol: str) -> str:
    base = dashboard_url.rstrip("/")
    return f"{base}/?symbol={urllib.parse.quote(symbol, safe='')}"


def format_alert_text(candidate: dict, snapshot: dict, boards: Dict[str, list],
                       dashboard_url: str) -> str:
    """组装单条 Discord 推送文案。

    snapshot 用于补充 4h state / mad / funding 等显示字段。
    boards 用于反查该 symbol 在各榜单的 rank（即便它的 primary 不是该榜）。
    candidate.quality_note 不为 None 时（如 FUNDING_INCOMPLETE）会在头部加标注。
    """
    sym = candidate["symbol"]
    primary = candidate["primary"]
    triggers = candidate["triggers"]
    quality_note = candidate.get("quality_note")

    lines = [f"**[{primary}] {_short_sym(sym)}**"]
    if len(triggers) > 1:
        others = [t for t in triggers if t != primary]
        lines.append(f"_（同時觸發: {', '.join(others)}）_")
    if quality_note == _QUALITY_FUNDING_INCOMPLETE:
        lines.append("_⚠ 資金費率資料不足（其他指標仍可信）_")
    lines.append("")

    price = snapshot.get("price")
    if price is not None:
        lines.append(f"💰 現價: {price}")

    # 反查各榜单 rank
    ranks = []
    board_labels = {
        "anomaly_board": "異常榜",
        "impulse_board": "衝擊榜",
        "exhaustion_board": "衰竭榜",
        "mad_board": "偏離榜",
        "compression_board": "壓縮榜",
    }
    for board_name, items in boards.items():
        for i, r in enumerate(items, start=1):
            if r.get("symbol") == sym:
                label = board_labels.get(board_name, board_name.replace("_board", ""))
                ranks.append(f"{label} #{i}")
                break
    if ranks:
        lines.append(f"🏆 榜單排名: {' / '.join(ranks)}")

    # 4h 周期状态白話
    p4h = (snapshot.get("period_states") or {}).get("4h") or {}
    if p4h:
        move_labels = {
            "UP_EXTREME": "急漲", "UP_IMPULSE": "上衝", "DOWN_EXTREME": "急跌",
            "DOWN_IMPULSE": "下衝", "QUIET_MOVE": "平穩", "MIXED_MOVE": "多空拉扯",
        }
        loc_labels = {
            "OUTSIDE_UP": "衝出上軌", "UPPER_STRETCHED": "偏高", "MID_HIGH": "中上",
            "MID": "中間", "MID_LOW": "中下", "LOWER_STRETCHED": "偏低",
            "OUTSIDE_DOWN": "跌破下軌",
        }
        energy_labels = {
            "ENERGY_AVAILABLE": "還有力", "ON_SCHEDULE": "正常",
            "ENERGY_USED": "消耗不少", "OVER_EXTENDED": "跑過頭",
            "EXHAUSTED": "沒力了",
        }
        m = move_labels.get(p4h.get("move_state", ""), p4h.get("move_state", "—"))
        l = loc_labels.get(p4h.get("location_state", ""), p4h.get("location_state", "—"))
        e = energy_labels.get(p4h.get("energy_state", ""), p4h.get("energy_state", "—"))
        lines.append(f"📊 4小時線: 走勢 {m} · 位置 {l} · 體力 {e}")

    # MAD 狀態白話
    ss = snapshot.get("symbol_state") or {}
    mad_labels = {
        "MAD_HIGH_EXTREME": "嚴重偏離均線（偏離極大）",
        "MAD_HIGH": "偏離均線（偏高）",
        "MAD_LOW_EXTREME": "嚴重偏離均線（偏低極大）",
        "MAD_LOW": "偏離均線（偏低）",
        "MAD_TILT_UP": "微微向上偏",
        "MAD_TILT_DOWN": "微微向下偏",
        "MAD_NEUTRAL": "正常",
    }
    if ss.get("mad_state"):
        mad_label = mad_labels.get(ss["mad_state"], ss["mad_state"])
        lines.append(f"📏 均線位置: {mad_label}")

    # 資金費率白話
    funding_labels = {
        "LONG_CROWDED_EXTREME": "極度擁擠（做多太多）",
        "LONG_CROWDED": "偏擁擠（做多偏多）",
        "SHORT_CROWDED_EXTREME": "極度擁擠（做空太多）",
        "SHORT_CROWDED": "偏擁擠（做空偏多）",
        "FUNDING_NEUTRAL": "正常（多空持平）",
        "FUNDING_UNKNOWN": "數據不足",
    }
    if ss.get("funding_state"):
        f_label = funding_labels.get(ss["funding_state"], ss["funding_state"])
        lines.append(f"💰 資金費率: {f_label}")

    sc = snapshot.get("scores") or {}
    parts = []
    for key, label in (("anomaly_score", "異常"), ("impulse_score", "衝擊"),
                       ("up_exhaustion_score", "見頂風險"),
                       ("down_exhaustion_score", "見底風險"),
                       ("mad_score", "偏離")):
        v = sc.get(key)
        if v is not None and v > 0:
            parts.append(f"{label} {v:.0f}")
    if parts:
        lines.append(f"📈 綜合評分: {' / '.join(parts)}")

    lines.append("")
    lines.append(f"💡 {_MEANINGS.get(primary, '—')}")
    lines.append(f"🔗 查看詳情: {_detail_link(dashboard_url, sym)}")

    return "\n".join(lines)


# ============================================================================
# AlertRouter：编排（IO 隔离，可注入 notifier + clock 便于测试）
# ============================================================================
class AlertRouter:
    """从 store 拉最新 snapshot / boards → 选候选 → 冷却过滤 → 推 Discord。

    构造时不要求 webhook_url（未配置时 dispatch 直接 noop）。
    """

    def __init__(self, store, webhook_url: Optional[str],
                 dashboard_url: str = "http://127.0.0.1:8000",
                 cooldown_minutes: int = 60,
                 top_n: int = 3,
                 notifier=None,
                 clock=None):
        self.store = store
        self.webhook_url = webhook_url
        self.dashboard_url = dashboard_url
        self.cooldown_ms = cooldown_minutes * 60 * 1000
        self.top_n = top_n
        self._notifier = notifier
        self._clock = clock or (lambda: int(time.time() * 1000))

    async def _get_notifier(self):
        if self._notifier is not None:
            return self._notifier
        from ..output.notify.webhook import DiscordWebhookNotifier
        self._notifier = DiscordWebhookNotifier(self.webhook_url)
        return self._notifier

    async def close(self) -> None:
        notifier = self._notifier
        close = getattr(notifier, "close", None)
        if close is not None:
            result = close()
            if asyncio.iscoroutine(result):
                await result

    def _log_outcome(self, symbol: str, alert_type: str,
                      status: str, message: Optional[str]) -> None:
        """写 alert_log（每次状态变化都记录，便于日志追溯）。失败只警告。"""
        try:
            self.store.alert_log_write(symbol, alert_type, status,
                                         message=(message or "")[:500])
        except Exception as exc:                       # noqa: BLE001
            log.warning("alert_log 写入失败 %s/%s: %s", symbol, alert_type, exc)

    def _filter_cooldown(self, candidates: Dict[str, dict],
                         now_ms: int) -> List[dict]:
        out = []
        for sym, c in candidates.items():
            last = self.store.alert_last_sent_at(sym, c["primary"])
            if last is not None and (now_ms - last) < self.cooldown_ms:
                remaining_min = round((self.cooldown_ms - (now_ms - last)) / 60_000, 1)
                self._log_outcome(sym, c["primary"], "cooldown",
                                    f"还剩 {remaining_min} 分钟冷却")
                continue
            # Discord Bot 的 /silence 命令静音：高于 cooldown 优先级
            silence_until = self.store.silence_until(sym, c["primary"])
            if silence_until is not None and silence_until > now_ms:
                rem_min = round((silence_until - now_ms) / 60_000, 1)
                self._log_outcome(sym, c["primary"], "silenced",
                                    f"用户静音中，还剩 {rem_min} 分钟")
                continue
            out.append(c)
        return out

    async def dispatch(self) -> dict:
        """主入口：选择 → 冷却过滤 → 推送 → 标记。失败永不抛。

        每个候选的命运（sent / cooldown / failed）都写 alert_log，
        即便 webhook 未配置也记录 skipped_no_webhook。
        心跳和 system_event 由 heartbeat_scope 处理。
        """
        from ..ops.heartbeat import heartbeat_scope
        stats = {"webhook_configured": bool(self.webhook_url),
                 "candidates": 0, "after_cooldown": 0,
                 "sent": 0, "failed": 0, "skipped_no_webhook": 0}

        async with heartbeat_scope(self.store, "discord"):
            if not self.webhook_url:
                stats["skipped_no_webhook"] = 1
                return stats

            snapshots = self.store.fetch_latest_snapshots()
            if not snapshots:
                return stats
            watchlist_map = self.store.get_watchlist_map()
            quality_map = self.store.fetch_quality_map()
            from ..states.boards import build_boards
            boards = build_boards(snapshots, top_n=self.top_n,
                                    watchlist_map=watchlist_map,
                                    quality_map=quality_map)
            candidates = select_candidates(snapshots, boards,
                                             watchlist_map=watchlist_map,
                                             quality_map=quality_map,
                                             top_n=self.top_n)
            stats["candidates"] = len(candidates)

            now_ms = self._clock()
            passing = self._filter_cooldown(candidates, now_ms)
            stats["after_cooldown"] = len(passing)
            if not passing:
                return stats

            snap_by_sym = {s["symbol"]: s for s in snapshots}
            notifier = await self._get_notifier()
            from .discord_interactions import alert_message_components
            for c in passing:
                sym = c["symbol"]
                snap = self._decorate_snapshot(snap_by_sym.get(sym))
                text = format_alert_text(c, snap, boards, self.dashboard_url)
                components = alert_message_components(sym, c["primary"],
                                                        self.dashboard_url)
                try:
                    # 测试用 notifier 可能不接 components；用 try-fallback。
                    try:
                        await notifier.send(text, components=components)
                    except TypeError:
                        await notifier.send(text)
                    self.store.alert_mark_sent(sym, c["primary"], now_ms)
                    self._log_outcome(sym, c["primary"], "sent",
                                        f"triggers={','.join(c['triggers'])}")
                    stats["sent"] += 1
                except Exception as exc:                   # noqa: BLE001
                    log.warning("Discord push 失败 %s/%s: %s",
                                  sym, c["primary"], exc)
                    self._log_outcome(sym, c["primary"], "failed",
                                        f"{type(exc).__name__}: {exc}")
                    stats["failed"] += 1
            return stats

    @staticmethod
    def _decorate_snapshot(snap: Optional[dict]) -> dict:
        """SQLite row + JSON 列 → format 用的扁平结构。"""
        if snap is None:
            return {}
        import json as _json
        def _parse(s):
            if not s:
                return {}
            if isinstance(s, dict):
                return s
            try:
                return _json.loads(s)
            except Exception:
                return {}
        return {
            "symbol": snap.get("symbol"),
            "price": snap.get("price"),
            "final_state": snap.get("final_state"),
            "period_states": _parse(snap.get("period_states_json")),
            "symbol_state": _parse(snap.get("symbol_state_json")),
            "scores": {
                "anomaly_score": snap.get("anomaly_score"),
                "impulse_score": snap.get("impulse_score"),
                "compression_score": snap.get("compression_score"),
                "mad_score": snap.get("mad_score"),
                "up_exhaustion_score": snap.get("up_exhaustion_score"),
                "down_exhaustion_score": snap.get("down_exhaustion_score"),
            },
        }
