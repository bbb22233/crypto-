"""ScanService —— Discord bot 与 Web 看板共享的业务大脑。

精简版：聚合 触发扫盘 / 查询结果 / 订阅管理。规则编辑、清单告警、状态分类
等都已移除（旧 DSL 规则引擎删了），等新的标签系统接入后再加回相应能力。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Union

from .config import Settings
from .data.base import DataProvider
from .data.cache import KlineCache
from .output.serialize import result_summary
from .output.store import Store
from .scanner import batch

log = logging.getLogger(__name__)


class ScanService:
    # 同一进程内 rescan 的最小间隔（秒）。短于这个间隔的请求复用上一轮结果，
    # 防止 Web 看板自动刷新 / 外部脚本无节流地触发真实扫描。定时任务用 force=True 绕过。
    _MIN_RESCAN_INTERVAL = 30.0

    def __init__(self, settings: Settings, store: Store,
                 provider: Union[DataProvider, Dict[str, DataProvider], None] = None,
                 notifier=None,
                 alert_router=None):
        self.settings = settings
        self.store = store
        self.notifier = notifier        # 可选：标签告警接入后会用
        self.alert_router = alert_router  # Discord AlertRouter；None 时跳过推送
        if provider is None:
            self.providers: Dict[str, DataProvider] = {}
        elif isinstance(provider, dict):
            self.providers = provider
        else:
            eid = getattr(provider, "exchange_id", None) or "default"
            self.providers = {eid: provider}
        self._caches: Dict[str, KlineCache] = {}
        self._rescan_lock = asyncio.Lock()
        self._last_rescan_at: float = 0.0
        self._last_summary: Optional[dict] = None
        self._closed = False
        # 持久化失败标记。一旦扫描结果写入失败（save_result + snapshots 事务
        # 回滚），dashboard 顶端转红、/readyz 返回 503。下一轮 scan 成功后
        # 自动复位。运维不需要手动 reset。
        self._degraded = False
        self._degraded_reason: Optional[str] = None
        self._degraded_at_ms: Optional[int] = None

    async def close(self) -> None:
        """Close providers, notifiers and the backing store; safe to call more than once."""
        if self._closed:
            return
        self._closed = True

        async def _close_obj(obj, label: str) -> None:
            close = getattr(obj, "close", None)
            if close is None:
                return
            try:
                result = close()
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:                       # noqa: BLE001
                log.warning("%s close 失败: %s", label, exc)

        seen = set()
        for eid, provider in self.providers.items():
            ident = id(provider)
            if ident in seen:
                continue
            seen.add(ident)
            await _close_obj(provider, f"provider:{eid}")

        if self.notifier is not None:
            await _close_obj(self.notifier, "notifier")
        if self.alert_router is not None:
            await _close_obj(self.alert_router, "alert_router")

        self.store.close()

    # ---- 扫盘 ----
    async def rescan(self, symbols: Optional[List[str]] = None,
                     force: bool = False) -> dict:
        """触发一轮扫描（多交易所同时），落库，返回结果摘要。

        ``force=True`` 时绕过节流（定时任务用）。同一时刻多个调用被锁串行化；
        在 ``_MIN_RESCAN_INTERVAL`` 内的非 force 调用复用最近一轮 summary。
        """
        if not self.providers:
            raise RuntimeError("未配置数据源 provider，无法扫盘")
        async with self._rescan_lock:
            now = time.monotonic()
            if (not force and symbols is None and self._last_summary is not None
                    and now - self._last_rescan_at < self._MIN_RESCAN_INTERVAL):
                return self._last_summary
            summary = await self._do_rescan(symbols)
            self._last_rescan_at = time.monotonic()
            self._last_summary = summary
            return summary

    async def _do_rescan(self, symbols: Optional[List[str]]) -> dict:
        from .ops.heartbeat import heartbeat_scope
        async with heartbeat_scope(self.store, "scan"):
            if len(self.providers) == 1 and symbols is not None:
                (eid, prov), = self.providers.items()
                cache = self._caches.setdefault(eid, KlineCache())
                result = await batch.run_scan(prov, self.settings,
                                                cache=cache, symbols=symbols)
            else:
                result = await batch.run_multi_scan(self.providers, self.settings,
                                                      caches=self._caches)
            summary = result_summary(result)
            run_id, ts_ms, snapshot_rows = self._build_snapshot_rows(result, summary)
            # 关键路径：scan_result + scan_snapshot 必须原子写入。任一失败
            # 全部回滚，避免 dashboard 顶端 "latest" 与 boards 数据不一致。
            try:
                with self.store.transaction():
                    self.store.save_result(summary)
                    if snapshot_rows:
                        self.store.save_snapshots(run_id, ts_ms, snapshot_rows)
                log.info("scan persisted run_id=%s snapshots=%d",
                         run_id, len(snapshot_rows))
                self._clear_degraded()
            except Exception as exc:                       # noqa: BLE001
                self._mark_degraded(exc, run_id=run_id,
                                     snapshot_count=len(snapshot_rows))
                raise
            # 派生写入与告警在事务外。失败只 warning，不影响核心一致性。
            try:
                self._refresh_data_quality(summary)
            except Exception as exc:                       # noqa: BLE001
                log.warning("data_quality 刷新失败: %s", exc)
            await self._dispatch_alerts()
            return summary

    def _build_snapshot_rows(self, result, summary: dict
                              ) -> tuple[str, int, list[dict]]:
        """从扫描结果构造 (run_id, ts_ms, rows)。纯函数，便于在事务前预先组装。

        与旧 ``_persist_snapshots`` 的 row 结构完全一致；本方法仅做拆分，
        不改变写入数据。
        """
        run_id = str(uuid.uuid4())
        ts_ms = int(result.as_of.timestamp() * 1000)
        rows = []
        for key, comp_summary in summary.get("composites", {}).items():
            metric = summary["metrics"].get(key, {})
            periods = metric.get("periods") or {}
            p1d = periods.get("1d") or {}
            p4h = periods.get("4h") or {}
            rows.append({
                "symbol": key,
                "price": p1d.get("close"),
                "final_state": comp_summary["final_state"],
                "main_tf": comp_summary["main_tf"],
                "scores": comp_summary["scores"],
                "period_states_json": json.dumps(comp_summary["period_states"], ensure_ascii=False),
                "symbol_state_json": json.dumps(comp_summary["symbol_state"], ensure_ascii=False),
                "scores_json": json.dumps(comp_summary["scores"], ensure_ascii=False),
                "state_version": comp_summary["state_version"],
                "current_4h_atr_pct": p4h.get("atr_pct"),
            })
        return run_id, ts_ms, rows

    def _mark_degraded(self, exc: Exception, *, run_id: str,
                        snapshot_count: int) -> None:
        """记录持久化失败：写 system_event，置 degraded 标记。

        ``/readyz`` 在 degraded 状态下返回 503；下一轮 scan 成功后自动复位。
        write_event 自身失败时 fallback 到 log.error，避免吞掉真正的错误根因。
        """
        self._degraded = True
        self._degraded_reason = f"{type(exc).__name__}: {exc}"
        self._degraded_at_ms = int(time.time() * 1000)
        log.error("scan 持久化失败 run_id=%s: %s", run_id, exc)
        try:
            self.store.write_event(
                event_type="scan_persist_failed",
                level="error",
                message=str(exc)[:500],
                payload={
                    "run_id": run_id,
                    "snapshot_count": snapshot_count,
                    "exc_type": type(exc).__name__,
                },
            )
        except Exception as inner:                          # noqa: BLE001
            log.error("write_event 自身失败（事件丢失）: %s", inner)

    def _clear_degraded(self) -> None:
        if self._degraded:
            log.info("scan 持久化恢复，clear degraded")
        self._degraded = False
        self._degraded_reason = None
        self._degraded_at_ms = None

    def is_degraded(self) -> bool:
        """对外暴露 readiness 状态；/readyz 与 dashboard 都读这个。"""
        return self._degraded

    def degraded_info(self) -> Optional[dict]:
        if not self._degraded:
            return None
        return {
            "reason": self._degraded_reason,
            "since_ms": self._degraded_at_ms,
        }

    def _refresh_data_quality(self, summary: dict,
                                now_ms: Optional[int] = None,
                                stale_threshold_ms: int = 3 * 3600_000) -> None:
        """每轮扫描后刷新 symbol_data_quality 表：

        1. 本轮扫描的 symbol：按内容 classify（DATA_OK / WARMING_UP /
           RANK_INCOMPLETE / FUNDING_INCOMPLETE）
        2. 不在本轮扫描的旧 symbol：updated_at 老于阈值 → STALE_DATA
           （QUARANTINED 保留不变）
        """
        from .states.quality import (SymbolDataStatus,
                                      classify_universe_quality)
        now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        existing = self.store.fetch_quality_map()
        metrics = summary.get("metrics") or {}

        # 1. 本轮命中的：按内容重新分类
        classifications = classify_universe_quality(
            metrics, existing_quality_map=existing, now_ms=now_ms)
        quality_updates = []
        for sym, c in classifications.items():
            if c.get("status") == SymbolDataStatus.QUARANTINED:
                # 已隔离的不重写（人工干预解除）
                continue
            quality_updates.append({
                "symbol": sym,
                "status": c["status"],
                "reason": c.get("reason"),
                "missing_fields": c.get("missing_fields") or [],
            })

        # 2. 旧的、本轮没扫到的 → 看是否过旧
        scanned = set(metrics.keys())
        for sym, q in existing.items():
            if sym in scanned:
                continue
            if q.get("status") == SymbolDataStatus.QUARANTINED:
                continue
            age_ms = now_ms - (q.get("updated_at") or now_ms)
            if age_ms > stale_threshold_ms:
                quality_updates.append({
                    "symbol": sym,
                    "status": SymbolDataStatus.STALE_DATA,
                    "reason": f"超过 {round(age_ms / 3600_000, 1)} 小时未在扫描中出现",
                    "missing_fields": [],
                })

        self.store.upsert_symbol_quality_many(quality_updates, now_ms=now_ms)

    async def _dispatch_alerts(self) -> None:
        """触发 Discord 推送；失败永不抛，绝不阻塞扫描主流程。"""
        if self.alert_router is None:
            return
        try:
            stats = await self.alert_router.dispatch()
            log.info("alert dispatch: %s", stats)
        except Exception as exc:                       # noqa: BLE001
            log.warning("alert dispatch 失败: %s", exc)

    # ---- 查询 ----
    def get_latest(self) -> Optional[dict]:
        result = self.store.load_result()
        if not result:
            return None
        # 在 metrics 的每個 symbol 裡附上 watchlist_status
        metrics = result.get("metrics") or {}
        if metrics:
            watchmap = self.store.get_watchlist_map(symbols=list(metrics.keys()))
            for key, entry in watchmap.items():
                if key in metrics:
                    metrics[key]["watchlist_status"] = entry.get("status")
        return result

    def get_symbol(self, symbol: str) -> Optional[dict]:
        latest = self.get_latest()
        if not latest:
            return None
        return latest.get("metrics", {}).get(symbol)

    # ---- Outcome 验证 ----
    async def validate_outcomes(self, lookahead_hours: int = 24,
                                cutoff_hours: int = 26,
                                max_batch: int = 5000) -> dict:
        """对历史 snapshot 跑 outcome 验证，写入 state_outcome 表。

        默认 cutoff=26h（24h lookahead + 2h buffer 抗交易所落库/时钟漂移），
        max_batch=5000（一轮上限，避免压爆 API）。无 provider 时直接报错。
        """
        if not self.providers:
            raise RuntimeError("未配置数据源 provider，无法验证 outcome")
        from .ops.heartbeat import heartbeat_scope
        from .states import validate_pending
        async with heartbeat_scope(self.store, "backfill"):
            now_ms = int(time.time() * 1000)
            return await validate_pending(self.providers, self.store, now_ms,
                                            lookahead_hours=lookahead_hours,
                                            cutoff_hours=cutoff_hours,
                                            max_batch=max_batch)

    def get_validation_summary(self, state_version: Optional[str] = None,
                                outcome_version: Optional[str] = None,
                                since_ms: Optional[int] = None) -> list:
        """按 (state_version, outcome_version, final_state) 聚合 outcome 统计。"""
        return self.store.validation_summary(state_version=state_version,
                                              outcome_version=outcome_version,
                                              since_ms=since_ms)

    def get_state_transitions(self, symbol: Optional[str] = None,
                               since_ms: Optional[int] = None,
                               state_version: Optional[str] = None) -> dict:
        """聚合状态转移：A → B 的频次。透传 Store 同名方法。"""
        return self.store.fetch_state_transitions(
            symbol=symbol, since_ms=since_ms, state_version=state_version)

    def get_market_boards(self, top_n: int = 20) -> dict:
        """从最新一轮 scan_snapshot 派生 5 个 UNVALIDATED 榜单。

        每行附 ``watchlist_status`` 与 ``data_quality_status``。质量
        不可信（STALE/QUARANTINED/RANK_INCOMPLETE）的 symbol 直接排除。
        """
        from .states.boards import build_boards
        snapshots = self.store.fetch_latest_snapshots()
        watchlist = self.store.get_watchlist_map()
        quality = self.store.fetch_quality_map()
        return build_boards(snapshots, top_n=top_n,
                              watchlist_map=watchlist,
                              quality_map=quality)

    # ---- Watchlist / Notes ----
    def list_watchlist(self, status: Optional[str] = None) -> list:
        return self.store.list_watchlist(status=status)

    def upsert_watchlist_entry(self, symbol: str, status: str,
                                note: Optional[str] = None,
                                tags: Optional[list] = None) -> dict:
        return self.store.upsert_watchlist_entry(symbol, status,
                                                   note=note, tags=tags)

    def delete_watchlist_entry(self, symbol: str) -> bool:
        return self.store.delete_watchlist_entry(symbol)

    def get_watchlist_entry(self, symbol: str) -> Optional[dict]:
        return self.store.get_watchlist_entry(symbol)

    # ---- Data Quality V1 查询 ----
    def list_quality_issues(self, limit: int = 200) -> list:
        """非 DATA_OK 的 symbol 列表，System 页面展示用。"""
        return self.store.fetch_quality_issues(limit=limit)

    def get_quality_entry(self, symbol: str) -> Optional[dict]:
        return self.store.fetch_symbol_quality(symbol)

    # ---- System status（Dashboard System 页用） ----
    def get_system_status(self) -> dict:
        """汇总最近扫描 / backfill / Discord / 推送记录。不泄漏 secret。"""
        import os
        from datetime import datetime, timezone, timedelta

        from .states.types import STATE_RULE_VERSION
        from .states.outcome import OUTCOME_RULE_VERSION

        latest = self.get_latest()
        last_scan_iso = latest.get("as_of") if latest else None
        last_scan_ts_ms = None
        if last_scan_iso:
            try:
                last_scan_ts_ms = int(datetime.fromisoformat(
                    last_scan_iso.replace("Z", "+00:00")).timestamp() * 1000)
            except Exception:
                last_scan_ts_ms = None

        # 今日 00:00 UTC 起的推送数
        now_utc = datetime.now(timezone.utc)
        today_start = datetime(now_utc.year, now_utc.month, now_utc.day,
                                tzinfo=timezone.utc)
        today_start_ms = int(today_start.timestamp() * 1000)

        from .ops.data_quality import run_all_checks

        return {
            "last_scan_at": last_scan_iso,
            "last_scan_at_ms": last_scan_ts_ms,
            "last_backfill_at_ms": self.store.last_backfill_at_ms(),
            "scheduler_jobs": [
                {"id": "scan", "schedule": "每小时 00:10 UTC",
                 "description": "收线扫描"},
                {"id": "validate", "schedule": "每小时 30:00 UTC",
                 "description": "outcome 回填"},
            ],
            "discord": {
                "configured": bool(os.getenv("DISCORD_WEBHOOK_URL")),
                "cooldown_minutes": int(os.getenv("FX_ALERT_COOLDOWN_MIN", "60")),
                "top_n": int(os.getenv("FX_ALERT_TOP_N", "3")),
                "alerts_today": self.store.alert_send_count_since(today_start_ms),
            },
            "recent_pushes": self.store.recent_alert_sends(limit=20),
            "snapshot_total": (latest and len(latest.get("metrics", {}))) or 0,
            # Ops V1 扩展：心跳 / 数据质量 / 最近错误
            "heartbeats": self.store.list_heartbeats(),
            "data_quality": run_all_checks(self.store),
            "recent_errors": self.store.list_events(level="error", limit=10),
            # 规则版本（自动派生自 thresholds / outcome 常量）
            "rule_versions": {
                "state": STATE_RULE_VERSION,
                "outcome": OUTCOME_RULE_VERSION,
            },
            # 持久化健康度。degraded=True 时 dashboard 顶端转红。
            "degraded": self._degraded,
            "degraded_info": self.degraded_info(),
        }

    # ---- 单币种详情（Drilldown）----
    def get_symbol_detail(self, symbol: str, history_hours: int = 72,
                          board_top_n: int = 20) -> Optional[dict]:
        """组合：最新 snapshot + 近 72h 历史 + 状态路径 + 当前 board 名次。

        无该 symbol 的 snapshot → 返回 None（API 层翻译为 404）。
        ``board_top_n`` 决定 board_membership 的 rank 范围；超出 Top N 的视为「未上榜」。
        """
        now_ms = int(time.time() * 1000)
        since_ms = now_ms - history_hours * 3600 * 1000
        rows = self.store.fetch_snapshots(symbol=symbol, since_ms=since_ms,
                                            limit=10000)
        if not rows:
            return None
        # fetch_snapshots 按 timestamp DESC 返回；翻转成时间升序便于绘 history 与 path
        rows = list(reversed(rows))
        latest = _decode_snapshot(rows[-1])

        # 状态路径：去重连续相同 final_state
        state_path = []
        prev_state = None
        for r in rows:
            if r["final_state"] != prev_state:
                state_path.append({
                    "final_state": r["final_state"],
                    "timestamp": r["timestamp"],
                    "state_version": r["state_version"],
                })
                prev_state = r["final_state"]

        # History 时序（保留所有点，前端可以画分数随时间变化的趋势）
        history = [{
            "timestamp": r["timestamp"],
            "price": r.get("price"),
            "final_state": r["final_state"],
            "anomaly_score": r.get("anomaly_score"),
            "impulse_score": r.get("impulse_score"),
            "mad_score": r.get("mad_score"),
            "compression_score": r.get("compression_score"),
            "up_exhaustion_score": r.get("up_exhaustion_score"),
            "down_exhaustion_score": r.get("down_exhaustion_score"),
            "state_version": r.get("state_version"),
        } for r in rows]

        # Board 当前 membership：从最新一轮 boards 找该 symbol 的位置
        boards = self.get_market_boards(top_n=board_top_n)
        membership = {}
        for name, items in boards.items():
            rank = None
            score = None
            direction = None
            for i, item in enumerate(items, start=1):
                if item.get("symbol") == symbol:
                    rank, score = i, item.get("score")
                    direction = item.get("direction")
                    break
            membership[name] = {"rank": rank, "score": score,
                                 "direction": direction}

        return {
            "symbol": symbol,
            "history_hours": history_hours,
            "latest": latest,
            "state_path": state_path,
            "history": history,
            "board_membership": membership,
            "watchlist": self.store.get_watchlist_entry(symbol),
        }

    # ---- 订阅（标签系统接入后会重新与告警对接，目前只存读）----
    def subscribe(self, user_id: str, target: str) -> bool:
        return self.store.add_subscription(user_id, target)

    def unsubscribe(self, user_id: str, target: str) -> bool:
        return self.store.remove_subscription(user_id, target)

    def list_subscriptions(self, user_id: str) -> List[str]:
        return self.store.list_subscriptions(user_id)


# ---- 模块级辅助（不属于 ScanService）----
def _decode_snapshot(row: dict) -> dict:
    """SQLite snapshot row → 前端友好结构（解析 JSON 列、合并 scores）。"""
    return {
        "id": row.get("id"),
        "timestamp": row.get("timestamp"),
        "symbol": row.get("symbol"),
        "price": row.get("price"),
        "final_state": row.get("final_state"),
        "main_tf": row.get("main_tf"),
        "state_version": row.get("state_version"),
        "current_4h_atr_pct": row.get("current_4h_atr_pct"),
        "scores": {
            "anomaly_score": row.get("anomaly_score"),
            "impulse_score": row.get("impulse_score"),
            "compression_score": row.get("compression_score"),
            "mad_score": row.get("mad_score"),
            "up_exhaustion_score": row.get("up_exhaustion_score"),
            "down_exhaustion_score": row.get("down_exhaustion_score"),
        },
        "period_states": _safe_json(row.get("period_states_json")),
        "symbol_state": _safe_json(row.get("symbol_state_json")),
    }


def _safe_json(s):
    if s is None:
        return {}
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s)
    except Exception:
        return {}
