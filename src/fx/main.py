"""CLI 入口。

- ``fx demo``    : 合成数据跑通指标计算闭环（无需联网）
- ``fx run-scan``: 连真实交易所跑一轮
- ``fx serve``   : 启动看板
- ``fx schedule``: 按收线 cron 定时扫描
- ``fx bot``     : Discord 交互机器人
- ``fx watch``   : WS 实时异动监控
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from .config import Settings
from .indicators import engine
from .indicators.timeframe import timeframe_seconds


def _synth_frame(tf: str, n: int, *, seed: int, vol: float, drift: float) -> pd.DataFrame:
    """生成一段合成 OHLC（随机游走），用于离线 demo。"""
    rng = np.random.default_rng(seed)
    step = timeframe_seconds(tf)
    end = datetime.now(timezone.utc).replace(microsecond=0)
    idx = pd.to_datetime([end - timedelta(seconds=step * (n - 1 - i)) for i in range(n)], utc=True)
    rets = rng.normal(drift, vol, n)
    close = 100 * np.exp(np.cumsum(rets))
    spread = np.abs(rng.normal(0, vol, n)) * close
    high = close + spread
    low = close - spread
    open_ = np.concatenate([[close[0]], close[:-1]])
    return pd.DataFrame({"open": open_, "high": high, "low": low,
                         "close": close, "volume": rng.random(n) * 1000}, index=idx)


def _demo(settings: Settings) -> int:
    profiles = {
        "CALMUSDT": dict(vol=0.005, drift=0.0),
        "WILDUSDT": dict(vol=0.05, drift=0.01),
        "MIDUSDT": dict(vol=0.02, drift=0.0),
    }
    for i, (sym, p) in enumerate(profiles.items()):
        frames = {}
        for tf in settings.timeframes:
            n = max(settings.percentile_window.get(tf, 200),
                    settings.derived_percentile_window + settings.mad.ma_long) + 5
            frames[tf] = _synth_frame(tf, n, seed=i * 10 + hash(tf) % 7,
                                      vol=p["vol"], drift=p["drift"])
        funding = list(np.random.default_rng(i).normal(0.0001, 0.0002, 99))
        m = engine.compute(sym, frames, settings, funding)
        p1d = m.periods.get("1d")
        print(f"{sym:10s}  1d 涨跌={p1d.change_pct:+.2f}%  %B={p1d.pctB:.2f}  "
              f"带宽位={p1d.bandwidth_pct_rank:.0f}  剩余动能={p1d.remaining_energy_pct:+.2f}  "
              f"ATR位@4h={m.periods['4h'].atr_pct_rank:.0f}  MAD21位={m.mad21_pct_rank:.0f}")
    return 0


def _build_providers(settings: Settings, use_pro: bool = False):
    """按 settings.active_exchanges 构造多个 provider（id -> provider）。"""
    from .data.binance import create_provider
    return {eid: create_provider(eid, settings, use_pro=use_pro)
            for eid in settings.active_exchanges}


def _build_notifier(settings: Settings = None):
    """按环境变量组装推送通道（Discord/钉钉/Telegram，可多选）。都未配置则返回 None。"""
    import os

    from .output.notify.base import MultiNotifier
    from .output.notify.webhook import (DingTalkNotifier, DiscordWebhookNotifier,
                                        TelegramNotifier)
    notifiers = []
    if os.getenv("DISCORD_WEBHOOK_URL"):
        notifiers.append(DiscordWebhookNotifier(os.environ["DISCORD_WEBHOOK_URL"]))
    if os.getenv("DINGTALK_WEBHOOK_URL"):
        notifiers.append(DingTalkNotifier(os.environ["DINGTALK_WEBHOOK_URL"]))
    if os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"):
        notifiers.append(TelegramNotifier(os.environ["TELEGRAM_BOT_TOKEN"],
                                          os.environ["TELEGRAM_CHAT_ID"]))
    if not notifiers:
        return None
    return notifiers[0] if len(notifiers) == 1 else MultiNotifier(notifiers)


def _build_alert_router(store):
    """从环境变量构造 Discord AlertRouter；未配置 DISCORD_WEBHOOK_URL 时返回 None。"""
    import os
    from .notify.discord import AlertRouter
    webhook = os.getenv("DISCORD_WEBHOOK_URL")
    if not webhook:
        return None
    dashboard = os.getenv("FX_DASHBOARD_URL", "http://127.0.0.1:8000")
    cooldown = int(os.getenv("FX_ALERT_COOLDOWN_MIN", "60"))
    top_n = int(os.getenv("FX_ALERT_TOP_N", "3"))
    return AlertRouter(store, webhook, dashboard_url=dashboard,
                        cooldown_minutes=cooldown, top_n=top_n)


def _build_service(settings: Settings, providers=None, notifier=None):
    """组装 ScanService（接真实交易所，可同时扫多家）。需 live 依赖与网络。"""
    from .output.store import Store
    from .service import ScanService
    providers = providers if providers is not None else _build_providers(settings)
    notifier = notifier if notifier is not None else _build_notifier(settings)
    store = Store("fx.db")
    alert_router = _build_alert_router(store)
    return ScanService(settings, store, providers, notifier=notifier,
                        alert_router=alert_router)


def _run_scan(settings: Settings) -> int:
    import asyncio
    svc = _build_service(settings)
    summary = asyncio.run(svc.rescan())
    from .output.discord_bot.commands import format_scan
    print(format_scan(summary))
    return 0


def _serve(settings: Settings) -> int:
    """启动 Web 看板。默认绑定 127.0.0.1，公网部署应使用反向代理 + TLS。"""
    import os
    import uvicorn
    from .output.web.app import create_app
    host = os.getenv("FX_HOST", "127.0.0.1")
    port = int(os.getenv("FX_PORT", "8000"))
    app = create_app(_build_service(settings))
    uvicorn.run(app, host=host, port=port)
    return 0


def _schedule(settings: Settings) -> int:
    """按收线 cron 定时扫描（需 APScheduler + 网络）。"""
    import asyncio

    from .scanner.scheduler import start_scheduler

    svc = _build_service(settings)

    async def _main():
        start_scheduler(svc, settings)
        print("定时扫盘已启动。Ctrl-C 退出。")
        await asyncio.Event().wait()

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
    return 0


def _bot(settings: Settings) -> int:
    """启动 Discord WebSocket bot：13 个 slash 命令 + 按钮 + Modal。

    最少环境变量：``DISCORD_BOT_TOKEN``（discord.py 自动从 token 解析 application_id）。
    可选：``DISCORD_GUILD_ID``（开发阶段限制到单 guild，命令立刻生效）。
    若设了 ``DISCORD_WEBHOOK_URL`` 也会保留主动推送（webhook 路径）。
    """
    from .output.discord_bot.bot import run_bot
    run_bot(_build_service(settings), settings=settings)
    return 0


def _discord_sync_commands(settings: Settings) -> int:
    """注册 / 更新 Discord global slash commands。

    需环境变量 ``DISCORD_APPLICATION_ID`` + ``DISCORD_BOT_TOKEN``。
    可选 ``DISCORD_GUILD_ID`` —— 设了就只注册到该 guild（开发更快）。
    """
    import json as _json
    import os
    import asyncio
    import httpx
    from .notify.discord_commands import COMMAND_DEFS

    app_id = os.getenv("DISCORD_APPLICATION_ID")
    bot_token = os.getenv("DISCORD_BOT_TOKEN")
    guild_id = os.getenv("DISCORD_GUILD_ID")
    if not app_id or not bot_token:
        print("❌ 缺少 DISCORD_APPLICATION_ID 或 DISCORD_BOT_TOKEN", file=sys.stderr)
        return 1

    if guild_id:
        url = (f"https://discord.com/api/v10/applications/"
                f"{app_id}/guilds/{guild_id}/commands")
        scope = f"guild={guild_id}"
    else:
        url = f"https://discord.com/api/v10/applications/{app_id}/commands"
        scope = "global（生效需 1 小时左右）"

    async def _put():
        async with httpx.AsyncClient(timeout=15) as client:
            # PUT 用批量覆盖：服务端命令列表与本地完全一致
            r = await client.put(url, json=COMMAND_DEFS,
                                  headers={"Authorization": f"Bot {bot_token}"})
            r.raise_for_status()
            return r.json()

    result = asyncio.run(_put())
    print(f"✅ 已同步 {len(result)} 个命令 ({scope})")
    for c in result:
        print(f"  /{c['name']}  {c.get('description', '')}")
    return 0


def _backup_db(settings: Settings) -> int:
    """SQLite online backup → backups/fx_YYYYMMDD_HHMMSS.db。"""
    from datetime import datetime
    from .output.store import Store
    store = Store("fx.db")
    try:
        stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        dst = f"backups/fx_{stamp}.db"
        path = store.backup_to(dst)
        print(f"备份完成 → {path}")
    finally:
        store.close()
    return 0


def _retention_cleanup(settings: Settings) -> int:
    """按 TTL 清理旧数据。symbol_watchlist 永不删除。"""
    import json as _json
    from .ops.retention import cleanup
    from .output.store import Store
    store = Store("fx.db")
    try:
        stats = cleanup(store)
        print(_json.dumps(stats, ensure_ascii=False, indent=2))
    finally:
        store.close()
    return 0


def _validate_outcomes(settings: Settings) -> int:
    """跑 state_outcome 验证 backfill：找出≥24h 前未验证的 snapshot，拉未来 K，写表。"""
    import asyncio
    import json as _json
    svc = _build_service(settings)
    stats = asyncio.run(svc.validate_outcomes())
    print(_json.dumps(stats, ensure_ascii=False, indent=2))
    summary = svc.get_validation_summary()
    if summary:
        print("\nValidation summary (累计):")
        for row in summary:
            hr = row.get("hit_rate")
            hr_s = f"{hr*100:5.1f}%" if hr is not None else "  —  "
            ar = row.get("avg_return_24h")
            ar_s = f"{ar:+5.2f}%" if ar is not None else "  —  "
            print(f"  {row['final_state']:25s} n={row['cnt']:4d} hit={hr_s} "
                  f"avg_ret_24h={ar_s}")
    return 0


def _watch(settings: Settings) -> int:
    """扫一轮播种参考 → WS 实时异动告警。"""
    import asyncio

    from .output.discord_bot.commands import format_realtime_alert
    from .scanner import realtime

    providers = _build_providers(settings, use_pro=True)
    notifier = _build_notifier(settings)
    svc = _build_service(settings, providers=providers, notifier=notifier)
    monitor = realtime.RealtimeMonitor(timeframe=settings.realtime.timeframe,
                                       energy_mult=settings.realtime.energy_mult)

    async def on_alert(alert):
        text = format_realtime_alert(alert)
        print(text)
        if notifier:
            await notifier.send(text)

    async def _main():
        summary = await svc.rescan()
        monitor.seed_from_summary(summary)
        tasks = []
        for eid, provider in providers.items():
            prefix = f"{eid}:"
            symbols = [k[len(prefix):] for k in summary.get("metrics", {}) if k.startswith(prefix)]
            if symbols:
                tasks.append(realtime.watch(provider, symbols, monitor,
                                            on_alert=on_alert, exchange_id=eid))
        await asyncio.gather(*tasks)

    asyncio.run(_main())
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="fx", description="加密市场状态识别器 / 扫盘器")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="离线合成数据跑通指标")
    sub.add_parser("run-scan", help="连交易所跑一轮（需 live 依赖 + 网络）")
    sub.add_parser("serve", help="启动 Web 看板")
    sub.add_parser("schedule", help="定时收线扫描")
    sub.add_parser("bot", help="启动 Discord 交互机器人")
    sub.add_parser("watch", help="WS 实时异动监控")
    sub.add_parser("validate-outcomes", help="跑 state_outcome 验证 backfill")
    sub.add_parser("backup-db", help="SQLite 在线备份到 backups/")
    sub.add_parser("retention-cleanup",
                     help="按 TTL 清理 snapshot/outcome/event/alert_log")
    sub.add_parser("discord-sync-commands",
                     help="注册 Discord slash commands（需 bot token）")

    args = parser.parse_args(argv)
    settings = Settings.load()

    # 启动时打印规则版本，便于运维确认部署后版本是否如预期变化。
    from .states.types import STATE_RULE_VERSION
    from .states.outcome import OUTCOME_RULE_VERSION
    print(f"[fx] rule versions: state={STATE_RULE_VERSION} outcome={OUTCOME_RULE_VERSION}",
          file=sys.stderr)

    if args.cmd == "demo":
        return _demo(settings)
    if args.cmd == "run-scan":
        return _run_scan(settings)
    if args.cmd == "serve":
        return _serve(settings)
    if args.cmd == "schedule":
        return _schedule(settings)
    if args.cmd == "bot":
        return _bot(settings)
    if args.cmd == "watch":
        return _watch(settings)
    if args.cmd == "validate-outcomes":
        return _validate_outcomes(settings)
    if args.cmd == "backup-db":
        return _backup_db(settings)
    if args.cmd == "retention-cleanup":
        return _retention_cleanup(settings)
    if args.cmd == "discord-sync-commands":
        return _discord_sync_commands(settings)
    print(f"未知命令 {args.cmd!r}。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
