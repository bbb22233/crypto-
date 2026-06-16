"""Discord Interactions HTTP handler（V1）。

入口 ``handle_interaction(service, request)``：
  - 校验 Ed25519 signature（未通过 → 401）
  - PING → PONG
  - 应用命令 / 按钮 / Modal 提交 → dispatcher → 中文响应

权限：
  - 写操作（watch / note / ignore / silence / rescan / backfill 等）：调用方必须
    在 ``DISCORD_ADMIN_USER_IDS`` 或拥有 ``DISCORD_ADMIN_ROLE_IDS`` 中的角色
  - 只读：所有授权频道可用（频道授权由 Discord 端命令分发控制）

文案守则：只描述状态 / 风险 / 观察 / 人工复核，绝不出现交易决策词。
"""

from __future__ import annotations

import json
import logging
import os
from typing import Callable, Dict, List, Optional

log = logging.getLogger(__name__)


# ============================================================================
# Discord 协议常量
# ============================================================================
class InteractionType:
    PING = 1
    APPLICATION_COMMAND = 2
    MESSAGE_COMPONENT = 3
    APPLICATION_COMMAND_AUTOCOMPLETE = 4
    MODAL_SUBMIT = 5


class ResponseType:
    PONG = 1
    CHANNEL_MESSAGE = 4              # 立即可见
    DEFERRED_CHANNEL_MESSAGE = 5     # 显示「正在思考…」
    DEFERRED_UPDATE_MESSAGE = 6
    UPDATE_MESSAGE = 7
    MODAL = 9


_EPHEMERAL = 1 << 6   # 仅本人可见


# 中文映射（避免 import dashboard 模块）
_STATE_LABELS = {
    "PANIC_DOWN": "恐慌下跌", "BLOWOFF_UP": "暴拉过热",
    "CHAOS_NO_TRADE": "混乱观望", "UP_EXHAUSTION": "上涨衰竭",
    "DOWN_EXHAUSTION": "下跌衰竭", "UP_IMPULSE_EXPANSION": "上行冲击",
    "DOWN_IMPULSE_EXPANSION": "下行冲击", "LOW_VOL_COMPRESSION": "低波压缩",
    "NORMAL_ROTATION": "正常轮动", "INSUFFICIENT_DATA": "数据不足",
}
_WATCH_LABELS = {
    "NEW": "未处理", "REVIEWED": "已查看", "WATCHING": "观察中",
    "IMPORTANT": "重点关注", "IGNORED": "已忽略",
}
_BOARD_LABELS = {
    "anomaly_board": "异常榜", "impulse_board": "冲击榜",
    "exhaustion_board": "衰竭榜", "mad_board": "MAD 偏离榜",
    "compression_board": "压缩榜",
}


# ============================================================================
# Signature 校验（可注入 stub 便于测试）
# ============================================================================
def _verify_signature_default(public_key_hex: str, signature_hex: str,
                                timestamp: str, body: str) -> bool:
    """Ed25519 校验。pynacl 未装 / public_key 缺 → 一律 False（fail closed）。"""
    if not public_key_hex or not signature_hex or not timestamp:
        return False
    try:
        from nacl.signing import VerifyKey
    except ImportError:                                # pragma: no cover
        log.warning("pynacl 未安装，无法校验 Discord signature")
        return False
    try:
        VerifyKey(bytes.fromhex(public_key_hex)).verify(
            f"{timestamp}{body}".encode(), bytes.fromhex(signature_hex))
        return True
    except Exception:
        return False


# 模块级变量，测试可 monkeypatch
verify_signature: Callable[[str, str, str, str], bool] = _verify_signature_default


def set_signature_verifier(fn: Callable[[str, str, str, str], bool]) -> None:
    """测试用：注入一个固定返回的 verifier。"""
    global verify_signature
    verify_signature = fn


# ============================================================================
# 权限
# ============================================================================
def _admin_user_ids() -> set:
    raw = os.getenv("DISCORD_ADMIN_USER_IDS", "")
    return {x.strip() for x in raw.split(",") if x.strip()}


def _admin_role_ids() -> set:
    raw = os.getenv("DISCORD_ADMIN_ROLE_IDS", "")
    return {x.strip() for x in raw.split(",") if x.strip()}


def is_admin(payload: dict) -> bool:
    """从 interaction payload 判断调用方是否为管理员。"""
    member = payload.get("member") or {}
    user = member.get("user") or payload.get("user") or {}
    user_id = user.get("id")
    if user_id and user_id in _admin_user_ids():
        return True
    roles = set(member.get("roles") or [])
    return bool(roles & _admin_role_ids())


def _extract_user_id(payload: dict) -> Optional[str]:
    user = (payload.get("member") or {}).get("user") or payload.get("user") or {}
    return user.get("id")


# ============================================================================
# 响应构造
# ============================================================================
def _msg(content: str, ephemeral: bool = True,
          components: Optional[list] = None) -> dict:
    data = {"content": content}
    if ephemeral:
        data["flags"] = _EPHEMERAL
    if components:
        data["components"] = components
    return {"type": ResponseType.CHANNEL_MESSAGE, "data": data}


def _modal(custom_id: str, title: str, components: list) -> dict:
    return {"type": ResponseType.MODAL,
            "data": {"custom_id": custom_id, "title": title,
                      "components": components}}


def _denied(reason: str = "无权限：仅管理员可执行此操作。") -> dict:
    return _msg(f"⚠ {reason}", ephemeral=True)


# ============================================================================
# Option 解析
# ============================================================================
def _options(payload: dict) -> Dict[str, object]:
    """slash command options 列表 → 扁平 dict。"""
    out = {}
    for opt in (payload.get("data") or {}).get("options") or []:
        out[opt["name"]] = opt.get("value")
    return out


def _short_sym(symbol: str) -> str:
    for prefix in ("okx:", "binance:", "bybit:"):
        if symbol.startswith(prefix):
            symbol = symbol[len(prefix):]
            break
    return symbol.replace("/USDT:USDT", "")


def _upsert_watchlist_status(svc, symbol: str, status: str,
                             default_note: Optional[str] = None) -> dict:
    """Change watchlist status without discarding existing note/tags."""
    existing = svc.get_watchlist_entry(symbol) or {}
    note = existing.get("note") if existing else default_note
    tags = existing.get("tags") or []
    return svc.upsert_watchlist_entry(symbol, status, note=note, tags=tags)


# ============================================================================
# 命令处理器
# ============================================================================
def _cmd_overview(svc, payload: dict) -> dict:
    latest = svc.get_latest() or {}
    counts = latest.get("state_counts") or {}
    total = sum(counts.values())
    if not total:
        return _msg("尚无扫描结果，请先 `/rescan`。")
    lines = [f"📊 **市场总览**（共 {total} 个币种）", ""]
    for st in ("PANIC_DOWN", "BLOWOFF_UP", "CHAOS_NO_TRADE",
               "UP_EXHAUSTION", "DOWN_EXHAUSTION",
               "UP_IMPULSE_EXPANSION", "DOWN_IMPULSE_EXPANSION",
               "LOW_VOL_COMPRESSION", "NORMAL_ROTATION",
               "INSUFFICIENT_DATA"):
        n = counts.get(st, 0)
        if n:
            lines.append(f"• {_STATE_LABELS[st]}: **{n}**")
    return _msg("\n".join(lines))


def _cmd_boards(svc, payload: dict) -> dict:
    boards = svc.get_market_boards(top_n=3)
    lines = ["📋 **市场榜单 Top 3**（辅助分析，仅供观察）", ""]
    for board_name in ("anomaly_board", "impulse_board", "exhaustion_board",
                       "mad_board", "compression_board"):
        items = boards.get(board_name) or []
        if not items:
            continue
        lines.append(f"**{_BOARD_LABELS[board_name]}**")
        for i, row in enumerate(items, 1):
            sym = _short_sym(row["symbol"])
            score = row.get("score")
            lines.append(f"  {i}. {sym} · 分数 {score:.0f}"
                          if score is not None else f"  {i}. {sym}")
        lines.append("")
    return _msg("\n".join(lines))


def _cmd_board(svc, payload: dict) -> dict:
    opts = _options(payload)
    name = opts.get("name")
    top_n = int(opts.get("top_n") or 10)
    boards = svc.get_market_boards(top_n=top_n)
    items = boards.get(name) or []
    label = _BOARD_LABELS.get(name, name)
    if not items:
        return _msg(f"**{label}**：暂无候选。")
    lines = [f"📋 **{label}** Top {top_n}（仅供观察）", ""]
    for i, row in enumerate(items, 1):
        sym = _short_sym(row["symbol"])
        st = _STATE_LABELS.get(row.get("final_state"), row.get("final_state"))
        score = row.get("score")
        lines.append(f"{i}. {sym} · {st} · 分数 {score:.0f}"
                      if score is not None
                      else f"{i}. {sym} · {st}")
    return _msg("\n".join(lines))


def _cmd_state(svc, payload: dict) -> dict:
    symbol = _options(payload).get("symbol")
    if not symbol:
        return _msg("用法：`/state <symbol>`")
    detail = svc.get_symbol_detail(symbol)
    if detail is None:
        return _msg(f"⚠ 未找到 `{symbol}` 的 snapshot。")
    l = detail["latest"]
    sc = l["scores"]
    ps = l["period_states"]
    ss = l["symbol_state"]
    p4h = ps.get("4h") or {}
    lines = [
        f"🔎 **{_short_sym(symbol)}** · {_STATE_LABELS.get(l['final_state'], l['final_state'])}",
        f"价格 {l['price']} · 4h ATR {l.get('current_4h_atr_pct')}%",
        f"4h: {p4h.get('move_state', '—')} / {p4h.get('location_state', '—')} / {p4h.get('energy_state', '—')}",
        f"MAD: {ss.get('mad_state', '—')} · 资金费率: {ss.get('funding_state', '—')}",
        (f"分数：异常 {sc['anomaly_score']:.0f} · 冲击 {sc['impulse_score']:.0f} · "
         f"上涨衰竭 {sc['up_exhaustion_score']:.0f} · 下跌衰竭 {sc['down_exhaustion_score']:.0f}"),
    ]
    return _msg("\n".join(lines))


def _cmd_watch(svc, payload: dict) -> dict:
    if not is_admin(payload):
        return _denied()
    opts = _options(payload)
    symbol = opts.get("symbol")
    status = opts.get("status")
    if not symbol or not status:
        return _msg("用法：`/watch <symbol> <status>`")
    try:
        _upsert_watchlist_status(svc, symbol, status)
    except ValueError as exc:
        return _msg(f"⚠ {exc}")
    return _msg(f"✅ `{_short_sym(symbol)}` 已设为 **{_WATCH_LABELS.get(status, status)}**。")


def _cmd_note(svc, payload: dict) -> dict:
    if not is_admin(payload):
        return _denied()
    symbol = _options(payload).get("symbol")
    if not symbol:
        return _msg("用法：`/note <symbol>`")
    existing = svc.get_watchlist_entry(symbol) or {}
    return _modal(
        custom_id=f"note_modal:{symbol}",
        title=f"为 {_short_sym(symbol)[:40]} 添加备注",
        components=[{
            "type": 1, "components": [{
                "type": 4, "custom_id": "note_text",
                "label": "人工备注（例：等待 1h 回落确认）",
                "style": 2, "required": False, "max_length": 500,
                "value": existing.get("note") or "",
            }],
        }],
    )


def _cmd_ignore(svc, payload: dict) -> dict:
    if not is_admin(payload):
        return _denied()
    symbol = _options(payload).get("symbol")
    if not symbol:
        return _msg("用法：`/ignore <symbol>`")
    _upsert_watchlist_status(svc, symbol, "IGNORED",
                             default_note="通过 Discord /ignore 设置")
    return _msg(f"✅ `{_short_sym(symbol)}` 已设为 **已忽略**，不再推送。")


def _cmd_quality(svc, payload: dict) -> dict:
    issues = svc.list_quality_issues(limit=15)
    if not issues:
        return _msg("✅ 全部 symbol 数据状态正常。")
    lines = [f"⚠ **数据异常 symbol**（{len(issues)} 个）", ""]
    for it in issues:
        sym = _short_sym(it["symbol"])
        lines.append(f"• {sym} · `{it['status']}` · {it.get('reason') or '—'}")
    return _msg("\n".join(lines))


def _cmd_validation(svc, payload: dict) -> dict:
    rows = svc.get_validation_summary()
    if not rows:
        return _msg("尚无 outcome 数据（首次扫描后 26h 才能验证）。")
    lines = ["📊 **24h 后置验证统计**", ""]
    for r in rows[:10]:
        st = _STATE_LABELS.get(r["final_state"], r["final_state"])
        hr = r.get("hit_rate")
        hr_s = f"{hr*100:.0f}%" if hr is not None else "—"
        lines.append(f"• {st} · n={r['cnt']} · 命中率 {hr_s} · 样本 {r['sample_status']}")
    return _msg("\n".join(lines))


def _cmd_system(svc, payload: dict) -> dict:
    s = svc.get_system_status()
    hbs = {h["job_name"]: h for h in s.get("heartbeats") or []}
    dq = s.get("data_quality") or {}
    lines = [
        "⚙️ **系统状态**",
        f"扫描覆盖：{s.get('snapshot_total', 0)} 币 · 数据质量：{'正常' if dq.get('ok') else '需关注'}",
        f"扫描心跳：{(hbs.get('scan') or {}).get('last_status', '—')}",
        f"回填心跳：{(hbs.get('backfill') or {}).get('last_status', '—')}",
        f"推送心跳：{(hbs.get('discord') or {}).get('last_status', '—')}",
        f"Discord：{'已配置' if (s.get('discord') or {}).get('configured') else '未配置'}"
        + f" · 今日 {(s.get('discord') or {}).get('alerts_today', 0)} 条",
    ]
    return _msg("\n".join(lines))


def _cmd_alerts(svc, payload: dict) -> dict:
    limit = int(_options(payload).get("limit") or 10)
    recent = svc.store.recent_alert_sends(limit=limit)
    if not recent:
        return _msg("暂无推送记录。")
    lines = [f"📨 **最近 {len(recent)} 条推送**", ""]
    for p in recent:
        sym = _short_sym(p["symbol"])
        lines.append(f"• {sym} · `{p['alert_type']}`")
    return _msg("\n".join(lines))


def _cmd_silence(svc, payload: dict) -> dict:
    if not is_admin(payload):
        return _denied()
    opts = _options(payload)
    symbol = opts.get("symbol")
    alert_type = opts.get("alert_type") or "ALL"
    minutes = int(opts.get("minutes") or 60)
    if alert_type == "ALL":
        # 对所有主要 alert_type 都加
        for at in ("PANIC_DOWN", "BLOWOFF_UP", "CHAOS_NO_TRADE",
                    "anomaly_top", "exhaustion_top",
                    "up_exhaustion_state", "down_exhaustion_state"):
            svc.store.silence_add(symbol, at, minutes,
                                     set_by=_extract_user_id(payload))
    else:
        svc.store.silence_add(symbol, alert_type, minutes,
                                 set_by=_extract_user_id(payload))
    return _msg(f"🔇 `{_short_sym(symbol)}` 的 `{alert_type}` 已静音 {minutes} 分钟。")


def _cmd_rescan(svc, payload: dict) -> dict:
    if not is_admin(payload):
        return _denied()
    import asyncio
    try:
        asyncio.get_event_loop().create_task(svc.rescan(force=True))
    except Exception:
        # 在测试或同步环境直接同步触发；忽略错误
        pass
    return _msg("⏳ 扫描已触发。稍后 `/overview` 或 `/boards` 查看结果。")


def _cmd_backfill(svc, payload: dict) -> dict:
    if not is_admin(payload):
        return _denied()
    import asyncio
    try:
        asyncio.get_event_loop().create_task(svc.validate_outcomes())
    except Exception:
        pass
    return _msg("⏳ outcome 回填已触发。")


_COMMANDS = {
    "overview": _cmd_overview, "boards": _cmd_boards, "board": _cmd_board,
    "state": _cmd_state, "watch": _cmd_watch, "note": _cmd_note,
    "ignore": _cmd_ignore, "quality": _cmd_quality, "validation": _cmd_validation,
    "system": _cmd_system, "alerts": _cmd_alerts, "silence": _cmd_silence,
    "rescan": _cmd_rescan, "backfill": _cmd_backfill,
}


# ============================================================================
# Button / Select / Modal 处理
# ============================================================================
def _component_button_or_select(svc, payload: dict) -> dict:
    data = payload.get("data") or {}
    custom_id = data.get("custom_id") or ""
    parts = custom_id.split(":", 2)
    action = parts[0] if parts else ""

    if action == "wl" and len(parts) >= 3:
        # custom_id 格式: wl:<status>:<symbol>
        status, symbol = parts[1], parts[2]
        if not is_admin(payload):
            return _denied()
        _upsert_watchlist_status(svc, symbol, status,
                                 default_note="通过 Discord 按钮设置")
        label = _WATCH_LABELS.get(status, status)
        return _msg(f"✅ `{_short_sym(symbol)}` 已设为 **{label}**。")

    if action == "note" and custom_id.startswith("note:"):
        symbol = custom_id.split(":", 1)[1]
        if not is_admin(payload):
            return _denied()
        existing = svc.get_watchlist_entry(symbol) or {}
        return _modal(
            custom_id=f"note_modal:{symbol}",
            title=f"为 {_short_sym(symbol)[:40]} 备注",
            components=[{
                "type": 1, "components": [{
                    "type": 4, "custom_id": "note_text",
                    "label": "人工备注", "style": 2, "required": False,
                    "max_length": 500, "value": existing.get("note") or "",
                }],
            }],
        )

    if action == "silence" and len(parts) >= 3:
        # silence:<alert_type>:<symbol>  (60min 默认)
        alert_type, symbol = parts[1], parts[2]
        if not is_admin(payload):
            return _denied()
        svc.store.silence_add(symbol, alert_type, 60,
                                 set_by=_extract_user_id(payload))
        return _msg(f"🔇 `{_short_sym(symbol)}` / `{alert_type}` 已静音 60 分钟。")

    return _msg(f"⚠ 未识别按钮：`{custom_id}`")


def _modal_submit(svc, payload: dict) -> dict:
    data = payload.get("data") or {}
    custom_id = data.get("custom_id") or ""
    if not custom_id.startswith("note_modal:"):
        return _msg("⚠ 未识别 modal 提交。")
    symbol = custom_id.split(":", 1)[1]
    # 取出 note_text
    note_text = ""
    for row in data.get("components") or []:
        for c in row.get("components") or []:
            if c.get("custom_id") == "note_text":
                note_text = c.get("value") or ""
    if not is_admin(payload):
        return _denied()
    # 保留现有 status；若无则默认 REVIEWED（人工有备注 = 已查看）
    existing = svc.get_watchlist_entry(symbol) or {}
    status = existing.get("status") or "REVIEWED"
    svc.upsert_watchlist_entry(symbol, status, note=note_text,
                               tags=existing.get("tags") or [])
    return _msg(f"📝 `{_short_sym(symbol)}` 备注已保存（{len(note_text)} 字符）。")


# ============================================================================
# 主入口
# ============================================================================
async def handle_interaction(service, request) -> dict:
    """FastAPI route 调用。

    返回 dict（FastAPI 自动序列化为 JSON）或抛 HTTPException(401) 签名失败。
    """
    from fastapi import HTTPException
    sig = request.headers.get("X-Signature-Ed25519", "")
    ts = request.headers.get("X-Signature-Timestamp", "")
    body = await request.body()
    body_str = body.decode("utf-8") if body else ""

    public_key = os.getenv("DISCORD_PUBLIC_KEY", "")
    if not verify_signature(public_key, sig, ts, body_str):
        raise HTTPException(401, "invalid signature")

    try:
        payload = json.loads(body_str) if body_str else {}
    except Exception:
        raise HTTPException(400, "invalid JSON")

    return handle_payload(service, payload)


def handle_payload(service, payload: dict) -> dict:
    """已校验完的 payload → response（纯函数，无 IO 外部依赖）。

    单独抽出便于测试无需通过 FastAPI request 对象。
    """
    itype = payload.get("type", 0)
    user_id = _extract_user_id(payload)

    if itype == InteractionType.PING:
        return {"type": ResponseType.PONG}

    response: dict
    cmd_or_id = "?"
    if itype == InteractionType.APPLICATION_COMMAND:
        name = (payload.get("data") or {}).get("name", "")
        cmd_or_id = name
        handler = _COMMANDS.get(name)
        if not handler:
            response = _msg(f"⚠ 未实现的命令：`/{name}`")
        else:
            try:
                response = handler(service, payload)
            except Exception as exc:                       # noqa: BLE001
                log.exception("命令 %s 执行失败", name)
                response = _msg(f"⚠ 执行出错：{exc}")

    elif itype == InteractionType.MESSAGE_COMPONENT:
        cmd_or_id = (payload.get("data") or {}).get("custom_id", "?")
        try:
            response = _component_button_or_select(service, payload)
        except Exception as exc:                           # noqa: BLE001
            log.exception("按钮 %s 执行失败", cmd_or_id)
            response = _msg(f"⚠ 执行出错：{exc}")

    elif itype == InteractionType.MODAL_SUBMIT:
        cmd_or_id = (payload.get("data") or {}).get("custom_id", "?")
        try:
            response = _modal_submit(service, payload)
        except Exception as exc:                           # noqa: BLE001
            log.exception("modal %s 执行失败", cmd_or_id)
            response = _msg(f"⚠ 执行出错：{exc}")

    else:
        response = _msg("⚠ 未支持的交互类型。")

    # 落 audit log（失败不抛）
    try:
        service.store.log_discord_interaction(
            itype, cmd_or_id, user_id=user_id,
            payload=_safe_log_payload(payload), response=response)
    except Exception as exc:                               # noqa: BLE001
        log.warning("interaction log 写入失败: %s", exc)

    return response


def _safe_log_payload(payload: dict) -> dict:
    """落 audit 用的精简 payload —— 抹掉 token / 大字段。"""
    keep = {"type", "id", "channel_id", "guild_id", "version"}
    out = {k: v for k, v in payload.items() if k in keep}
    data = payload.get("data")
    if data:
        out["data"] = {k: v for k, v in data.items()
                        if k in ("name", "type", "custom_id", "options",
                                   "component_type")}
    user_id = _extract_user_id(payload)
    if user_id:
        out["user_id"] = user_id
    return out


# ============================================================================
# Alert 消息组件（V1 提醒消息附按钮）
# ============================================================================
def alert_message_components(symbol: str, primary_alert_type: str,
                               dashboard_url: str) -> list:
    """给 Discord webhook 推送消息附加的按钮组件。"""
    detail_url = f"{dashboard_url.rstrip('/')}/?symbol={symbol}"
    # 第 1 行：链接 + 主操作
    row1 = {
        "type": 1,
        "components": [
            {"type": 2, "style": 5, "label": "查看详情", "url": detail_url},
            {"type": 2, "style": 1, "label": "重点关注",
             "custom_id": f"wl:IMPORTANT:{symbol}"},
            {"type": 2, "style": 2, "label": "观察中",
             "custom_id": f"wl:WATCHING:{symbol}"},
        ],
    }
    # 第 2 行：忽略 / 备注 / 静音
    row2 = {
        "type": 1,
        "components": [
            {"type": 2, "style": 4, "label": "忽略",
             "custom_id": f"wl:IGNORED:{symbol}"},
            {"type": 2, "style": 2, "label": "备注",
             "custom_id": f"note:{symbol}"},
            {"type": 2, "style": 2, "label": "静音 60 分钟",
             "custom_id": f"silence:{primary_alert_type}:{symbol}"},
        ],
    }
    return [row1, row2]
