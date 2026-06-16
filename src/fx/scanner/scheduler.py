"""定时调度：按收线时刻触发扫描（UTC）+ outcome backfill + retention。

设计：三个 cron 错开独立运行 ——
  - ``scan``     在 minute=0 / second=10 触发 rescan（force=True）
  - ``validate`` 在 minute=30 / second=0 触发 outcome backfill（默认 cutoff=26h）
  - ``retention`` 每天 03:15 UTC 清理历史表

错开是为了：(1) scan/backfill 不在同一时刻竞争 API rate limit，
            (2) retention 避开整点任务；APScheduler 的
                max_instances=1+coalesce 保证不会重叠。
``timeframe_cron`` 仍保留为纯函数（可测、对外语义不变）。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Dict

log = logging.getLogger(__name__)

# 收线后延迟秒数（等交易所出新 K）
_CLOSE_DELAY_SEC = 10
# Backfill cron 的分钟偏移（不在扫描整点同时触发，避免 API 竞争）
_BACKFILL_MINUTE = 30
# Retention 每天跑一次，和 scan/backfill 错开。
_RETENTION_HOUR = 3
_RETENTION_MINUTE = 15


def timeframe_cron(timeframe: str) -> Dict:
    """返回 APScheduler CronTrigger 的 kwargs（UTC），对齐各周期收线时刻。"""
    tf = timeframe.lower()
    common = {"minute": 0, "second": _CLOSE_DELAY_SEC, "timezone": "UTC"}
    if tf == "1h":
        return {"hour": "*", **common}
    if tf == "4h":
        return {"hour": "0,4,8,12,16,20", **common}
    if tf == "8h":
        return {"hour": "0,8,16", **common}
    if tf == "1d":
        return {"hour": 0, **common}
    raise ValueError(f"未支持的调度周期: {timeframe!r}")


def register_scan_job(scheduler, service, on_result=None) -> None:
    """注册收线扫描 cron（minute=0, second=10）。"""
    from apscheduler.triggers.cron import CronTrigger

    async def _scan_job():
        summary = await service.rescan(force=True)
        if on_result:
            await on_result(summary)

    scheduler.add_job(
        _scan_job,
        CronTrigger(minute=0, second=_CLOSE_DELAY_SEC, timezone="UTC"),
        id="scan",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )


def register_validate_job(scheduler, service) -> None:
    """注册 outcome 自动 backfill cron（minute=30, second=0）。

    与 scan 错开 30 分钟。``max_instances=1+coalesce`` 保证一次只跑一轮。
    失败只记 warning 不抛 —— backfill 是后置统计，不能阻塞扫描。
    """
    from apscheduler.triggers.cron import CronTrigger

    async def _validate_job():
        try:
            stats = await service.validate_outcomes()
            log.info("auto-backfill: %s", stats)
        except Exception as exc:                       # noqa: BLE001
            log.warning("auto-backfill 失败: %s", exc)

    scheduler.add_job(
        _validate_job,
        CronTrigger(minute=_BACKFILL_MINUTE, second=0, timezone="UTC"),
        id="validate",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=300,
    )


def register_retention_job(scheduler, service) -> None:
    """注册每日 TTL 清理任务，避免 scan_snapshot / alert_log 无限增长。"""
    from apscheduler.triggers.cron import CronTrigger

    async def _retention_job():
        try:
            from ..ops.retention import cleanup
            stats = await asyncio.to_thread(cleanup, service.store)
            log.info("retention-cleanup: %s", stats)
        except Exception as exc:                       # noqa: BLE001
            log.warning("retention-cleanup 失败: %s", exc)

    scheduler.add_job(
        _retention_job,
        CronTrigger(hour=_RETENTION_HOUR, minute=_RETENTION_MINUTE,
                    second=0, timezone="UTC"),
        id="retention",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=3600,
    )


def start_scheduler(service, settings, on_result=None):
    """注册 scan + validate + retention cron 任务并启动调度器。

    on_result(summary): 每轮扫描后的回调（推送/落库已在 service.rescan 内完成）。
    """
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    scheduler = AsyncIOScheduler(timezone="UTC")
    register_scan_job(scheduler, service, on_result=on_result)
    register_validate_job(scheduler, service)
    register_retention_job(scheduler, service)
    scheduler.start()
    return scheduler
