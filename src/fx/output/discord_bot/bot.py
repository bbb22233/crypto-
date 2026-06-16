"""Discord Bot V1 —— WebSocket Gateway 模式（discord.py）。

只需 ``DISCORD_BOT_TOKEN``（同步命令时还需 ``DISCORD_APPLICATION_ID``，
discord.py 自动从 token 解析，所以实际只要 token 一个）。

架构：
  discord.py Gateway 连接 Discord
    │
    ▼
  on_app_command / on_interaction
    │
    ▼ 把 discord.Interaction 转成 dict payload
  notify.discord_interactions.handle_payload
    │
    ▼ 命令执行 → 响应 dict
  转回 discord.py 类型，调用 interaction.response.*

所有命令逻辑都复用 ``handle_payload``，bot 这里只是协议翻译层。
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Optional

log = logging.getLogger(__name__)


# ============================================================================
# Payload 转换：discord.py Interaction <-> 内部 dict
# ============================================================================
def _user_payload(interaction) -> dict:
    """discord.Interaction → member 字典（供 is_admin 用）。"""
    user = interaction.user
    roles = []
    if interaction.guild and hasattr(user, "roles"):
        roles = [str(r.id) for r in user.roles if hasattr(r, "id")]
    return {
        "user": {"id": str(user.id), "username": str(user)},
        "roles": roles,
    }


def _command_payload(interaction, name: str, options: Optional[dict] = None) -> dict:
    return {
        "type": 2,                            # APPLICATION_COMMAND
        "data": {
            "name": name,
            "options": [{"name": k, "value": v}
                         for k, v in (options or {}).items() if v is not None],
        },
        "member": _user_payload(interaction),
    }


def _component_payload(interaction, custom_id: str) -> dict:
    return {
        "type": 3,                            # MESSAGE_COMPONENT
        "data": {"custom_id": custom_id, "component_type": 2},
        "member": _user_payload(interaction),
    }


def _modal_submit_payload(interaction, custom_id: str,
                          field_values: dict) -> dict:
    return {
        "type": 5,                            # MODAL_SUBMIT
        "data": {
            "custom_id": custom_id,
            "components": [{"type": 1, "components": [
                {"type": 4, "custom_id": k, "value": v}
                for k, v in field_values.items()
            ]}],
        },
        "member": _user_payload(interaction),
    }


# ============================================================================
# 响应处理：handle_payload 输出 → discord.py 调用
# ============================================================================
async def _send_response(interaction, response: dict, service):  # pragma: no cover
    import discord
    rtype = response.get("type")
    data = response.get("data") or {}
    if rtype == 9:                          # MODAL
        modal = _build_modal(data, service)
        await interaction.response.send_modal(modal)
        return
    content = (data.get("content") or "")[:1900]
    ephemeral = bool(data.get("flags", 0) & 64)
    if interaction.response.is_done():
        await interaction.followup.send(content, ephemeral=ephemeral)
    else:
        await interaction.response.send_message(content, ephemeral=ephemeral)


def _build_modal(data: dict, service):  # pragma: no cover
    """从 handle_payload 的 modal response 构造 discord.ui.Modal。"""
    import discord
    from ...notify.discord_interactions import handle_payload

    custom_id = data.get("custom_id") or "modal"
    title = (data.get("title") or "输入")[:45]

    class _RuntimeModal(discord.ui.Modal):
        def __init__(self):
            super().__init__(title=title, custom_id=custom_id, timeout=600)
            for row in data.get("components") or []:
                for c in row.get("components") or []:
                    if c.get("type") == 4:    # TEXT_INPUT
                        style = (discord.TextStyle.paragraph
                                 if c.get("style") == 2
                                 else discord.TextStyle.short)
                        ti = discord.ui.TextInput(
                            label=(c.get("label") or "输入")[:45],
                            custom_id=c.get("custom_id"),
                            style=style,
                            required=bool(c.get("required")),
                            max_length=c.get("max_length"),
                            default=c.get("value") or "",
                        )
                        self.add_item(ti)

        async def on_submit(self, interaction: "discord.Interaction"):
            field_values = {ti.custom_id: ti.value for ti in self.children
                              if hasattr(ti, "custom_id")}
            payload = _modal_submit_payload(interaction, self.custom_id,
                                              field_values)
            response = handle_payload(service, payload)
            await _send_response(interaction, response, service)

    return _RuntimeModal()


# ============================================================================
# 注册 13 个 slash commands（discord.py 强类型 API）
# ============================================================================
def _register_commands(tree, service):  # pragma: no cover - 需 discord.py
    import discord
    from discord import app_commands
    from ...notify.discord_interactions import handle_payload

    async def _exec(interaction, name, options=None):
        payload = _command_payload(interaction, name, options)
        try:
            response = handle_payload(service, payload)
        except Exception as exc:                       # noqa: BLE001
            log.exception("命令 %s 失败", name)
            await interaction.response.send_message(
                f"⚠ 执行出错：{exc}", ephemeral=True)
            return
        await _send_response(interaction, response, service)

    # ---- 只读命令 ----
    @tree.command(name="overview", description="查看市场总览：状态分布、异常数量")
    async def cmd_overview(interaction):
        await _exec(interaction, "overview")

    @tree.command(name="boards", description="查看所有 5 个市场榜单（Top 3）")
    async def cmd_boards(interaction):
        await _exec(interaction, "boards")

    @tree.command(name="board", description="查看单个榜单详情")
    @app_commands.describe(name="榜单名", top_n="前 N（默认 10）")
    @app_commands.choices(name=[
        app_commands.Choice(name="异常榜", value="anomaly_board"),
        app_commands.Choice(name="冲击榜", value="impulse_board"),
        app_commands.Choice(name="衰竭榜", value="exhaustion_board"),
        app_commands.Choice(name="MAD 偏离榜", value="mad_board"),
        app_commands.Choice(name="压缩榜", value="compression_board"),
    ])
    async def cmd_board(interaction, name: app_commands.Choice[str],
                          top_n: Optional[int] = 10):
        await _exec(interaction, "board",
                      {"name": name.value, "top_n": top_n})

    @tree.command(name="state", description="查看单币种最新状态详情")
    @app_commands.describe(symbol="完整 symbol，例 okx:BTC/USDT:USDT")
    async def cmd_state(interaction, symbol: str):
        await _exec(interaction, "state", {"symbol": symbol})

    @tree.command(name="quality", description="数据质量异常 symbol 列表")
    async def cmd_quality(interaction):
        await _exec(interaction, "quality")

    @tree.command(name="validation", description="状态识别 24h 后置验证统计")
    async def cmd_validation(interaction):
        await _exec(interaction, "validation")

    @tree.command(name="system", description="系统状态（扫描 / 回填 / Discord / 数据质量）")
    async def cmd_system(interaction):
        await _exec(interaction, "system")

    @tree.command(name="alerts", description="最近 N 条推送记录")
    @app_commands.describe(limit="条数（默认 10）")
    async def cmd_alerts(interaction, limit: Optional[int] = 10):
        await _exec(interaction, "alerts", {"limit": limit})

    # ---- 写权限命令 ----
    @tree.command(name="watch", description="设置 symbol 的人工观察状态")
    @app_commands.describe(symbol="完整 symbol", status="观察状态")
    @app_commands.choices(status=[
        app_commands.Choice(name="重点关注", value="IMPORTANT"),
        app_commands.Choice(name="观察中", value="WATCHING"),
        app_commands.Choice(name="已查看", value="REVIEWED"),
        app_commands.Choice(name="已忽略", value="IGNORED"),
        app_commands.Choice(name="未处理", value="NEW"),
    ])
    async def cmd_watch(interaction, symbol: str,
                          status: app_commands.Choice[str]):
        await _exec(interaction, "watch",
                      {"symbol": symbol, "status": status.value})

    @tree.command(name="note", description="为 symbol 添加 / 修改备注（弹出 modal）")
    @app_commands.describe(symbol="完整 symbol")
    async def cmd_note(interaction, symbol: str):
        await _exec(interaction, "note", {"symbol": symbol})

    @tree.command(name="ignore", description="快捷将 symbol 标记为已忽略（不再推送）")
    @app_commands.describe(symbol="完整 symbol")
    async def cmd_ignore(interaction, symbol: str):
        await _exec(interaction, "ignore", {"symbol": symbol})

    @tree.command(name="silence", description="静音 symbol 的某 alert 类型一段时间")
    @app_commands.describe(symbol="完整 symbol", alert_type="Alert 类型",
                             minutes="静音分钟数（默认 60）")
    @app_commands.choices(alert_type=[
        app_commands.Choice(name="全部类型", value="ALL"),
        app_commands.Choice(name="暴拉过热 BLOWOFF_UP", value="BLOWOFF_UP"),
        app_commands.Choice(name="恐慌下跌 PANIC_DOWN", value="PANIC_DOWN"),
        app_commands.Choice(name="混乱观望 CHAOS_NO_TRADE", value="CHAOS_NO_TRADE"),
        app_commands.Choice(name="异常榜前列 anomaly_top", value="anomaly_top"),
        app_commands.Choice(name="衰竭榜前列 exhaustion_top",
                              value="exhaustion_top"),
    ])
    async def cmd_silence(interaction, symbol: str,
                            alert_type: app_commands.Choice[str],
                            minutes: Optional[int] = 60):
        await _exec(interaction, "silence",
                      {"symbol": symbol, "alert_type": alert_type.value,
                       "minutes": minutes})

    @tree.command(name="rescan", description="立即触发一轮扫描")
    async def cmd_rescan(interaction):
        await _exec(interaction, "rescan")

    @tree.command(name="backfill", description="立即触发 outcome 回填")
    async def cmd_backfill(interaction):
        await _exec(interaction, "backfill")


# ============================================================================
# 按钮 / Modal 拦截：on_interaction 路由到 handle_payload
# ============================================================================
def _setup_event_handlers(client, service):  # pragma: no cover - 需 discord.py
    import discord
    from ...notify.discord_interactions import handle_payload

    @client.event
    async def on_interaction(interaction: "discord.Interaction"):
        # discord.py 已经自动处理 application_command；这里只接 component 按钮。
        # （Modal submit 在 Modal 类的 on_submit 里处理）
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = interaction.data.get("custom_id") or ""
        payload = _component_payload(interaction, custom_id)
        try:
            response = handle_payload(service, payload)
        except Exception as exc:                       # noqa: BLE001
            log.exception("button %s 失败", custom_id)
            await interaction.response.send_message(
                f"⚠ 执行出错：{exc}", ephemeral=True)
            return
        await _send_response(interaction, response, service)


# ============================================================================
# 入口
# ============================================================================
def run_bot(service, settings=None, token: Optional[str] = None):  # pragma: no cover
    """启动 discord.py 客户端。token 缺省读环境变量 ``DISCORD_BOT_TOKEN``。

    若传入 ``settings`` 则同时启动扫描调度（scan + backfill cron）。
    """
    import discord
    from discord import app_commands

    token = token or os.getenv("DISCORD_BOT_TOKEN")
    if not token:
        raise RuntimeError("缺少 DISCORD_BOT_TOKEN")

    intents = discord.Intents.default()
    client = discord.Client(intents=intents)
    tree = app_commands.CommandTree(client)
    _register_commands(tree, service)
    _setup_event_handlers(client, service)

    _started = {"sync": False, "scheduler": False}

    @client.event
    async def on_ready():
        if not _started["sync"]:
            _started["sync"] = True
            guild_id = os.getenv("DISCORD_GUILD_ID")
            if guild_id:
                guild = discord.Object(id=int(guild_id))
                tree.copy_global_to(guild=guild)
                synced = await tree.sync(guild=guild)
                log.info("已同步 %d 个命令到 guild %s", len(synced), guild_id)
            else:
                synced = await tree.sync()
                log.info("已同步 %d 个全局命令（生效需 1 小时左右）", len(synced))
            print(f"✅ {client.user} 已上线，注册 {len(synced)} 个命令")

        if settings is not None and not _started["scheduler"]:
            _started["scheduler"] = True
            from ...scanner.scheduler import start_scheduler
            start_scheduler(service, settings)
            print("✅ 定时扫描已启动（每小时整点）")

    client.run(token)
