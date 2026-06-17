"""FastAPI 看板 + JSON API。

精简版：仅扫描触发 / 结果查询。规则编辑器已移除（等新标签系统接入再加）。

鉴权（SEC-1 fail-closed）：所有写端点（POST /api/rescan、PUT/DELETE
/api/watchlist、POST /api/state/run-validation）强制要求 ``FX_API_KEY``：
- 未设 ``FX_API_KEY`` → 写端点返回 503（明确告知运维「未配置」）
- 设置后必须随请求送 ``X-API-Key`` header，否则 401

旧版「未设跳过」的本地友好行为被移除（公网暴露时一秒变 RCE）。本地开发
请显式 ``FX_API_KEY=dev fx serve`` + 测试发请求带 ``X-API-Key: dev``。
读端点（GET）不受影响，仍公开。
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from .dashboard import DASHBOARD_HTML

API_KEY_ENV = "FX_API_KEY"


def create_app(service):  # pragma: no cover - 需 fastapi
    from fastapi import Depends, FastAPI, Header, HTTPException
    from fastapi.responses import HTMLResponse, JSONResponse

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            close = getattr(service, "close", None)
            if close is not None:
                await close()

    def require_api_key(x_api_key: str = Header(None)):
        expected = os.getenv(API_KEY_ENV)
        if not expected:
            # SEC-1：fail-closed。未配置 FX_API_KEY 时禁用写端点。
            # 503 而非 401 —— 这是配置错误（运维端要修），不是客户端鉴权失败。
            raise HTTPException(
                503,
                "write endpoints disabled: FX_API_KEY not configured. "
                "Set FX_API_KEY env var before exposing this service.",
            )
        if x_api_key != expected:
            raise HTTPException(401, "无效的 X-API-Key")

    app = FastAPI(title="fx 加密扫盘看板", lifespan=lifespan)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/readyz")
    def readyz():
        checks = {}
        status = {}
        try:
            with service.store._lock:
                service.store._conn.execute("SELECT 1").fetchone()
            checks["db"] = {"ok": True}
        except Exception as exc:                       # noqa: BLE001
            checks["db"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        if checks["db"]["ok"]:
            try:
                status = service.get_system_status()
                checks["system"] = {"ok": True}
            except Exception as exc:                   # noqa: BLE001
                checks["system"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        else:
            checks["system"] = {"ok": False, "error": "db unavailable"}

        latest_ok = bool(status.get("last_scan_at"))
        checks["latest_scan"] = {
            "ok": latest_ok,
            "last_scan_at": status.get("last_scan_at"),
            "snapshot_total": status.get("snapshot_total", 0),
        }
        dq = status.get("data_quality") or {}
        dq_checks = dq.get("checks") or {}
        freshness_checks = {
            name: dq_checks.get(name) or {"ok": False, "reason": "missing check"}
            for name in ("snapshot_freshness", "stale_klines")
        }
        data_freshness_ok = all(c.get("ok") for c in freshness_checks.values())
        checks["data_freshness"] = {
            "ok": data_freshness_ok,
            "checks": freshness_checks,
        }
        checks["data_quality"] = {
            "ok": bool(dq.get("ok")),
            "blocking": False,
            "checks": dq_checks,
        }
        # Scan 持久化失败（save_result + scan_snapshot 事务回滚）→ degraded。
        # 一旦下一轮 scan 成功自动复位。
        persist_ok = not service.is_degraded()
        checks["persist"] = {
            "ok": persist_ok,
            **(service.degraded_info() or {}),
        }

        blocking = ("db", "system", "latest_scan", "data_freshness", "persist")
        ok = all(checks[name].get("ok") for name in blocking)
        return JSONResponse({"ok": ok, "checks": checks},
                            status_code=200 if ok else 503)

    @app.get("/api/scan/latest")
    def latest():
        return service.get_latest() or {}

    @app.post("/api/rescan", dependencies=[Depends(require_api_key)])
    async def rescan():
        return await service.rescan()

    @app.get("/api/symbol/{symbol:path}")
    def symbol(symbol: str):
        snap = service.get_symbol(symbol)
        if snap is None:
            raise HTTPException(404, "未找到该币种")
        return snap

    @app.get("/api/state/validation")
    def state_validation(state_version: str = None,
                          outcome_version: str = None,
                          since_ms: int = None):
        """按 (state_version, outcome_version, final_state) 聚合 outcome 验证统计。

        ``outcome_version`` 透传至 store 层。不传时跨 outcome 版本汇总；传入
        具体版本时仅看该规则版本下的命中率（避免新旧规则混算）。
        """
        return {"summary": service.get_validation_summary(
            state_version=state_version,
            outcome_version=outcome_version,
            since_ms=since_ms)}

    @app.get("/api/boards")
    def market_boards(top_n: int = 20):
        """5 个 UNVALIDATED 市场观察榜。仅情报展示，不是交易信号。"""
        return service.get_market_boards(top_n=top_n)

    @app.get("/api/watchlist")
    def watchlist_list(status: str = None):
        """全部人工标注的 symbol，按 updated_at 倒序。可按 status 过滤。"""
        return {"items": service.list_watchlist(status=status)}

    @app.put("/api/watchlist", dependencies=[Depends(require_api_key)])
    def watchlist_upsert(symbol: str, payload: dict):
        """新建/覆盖 watchlist 条目。body: {status, note?, tags?}。"""
        status = payload.get("status")
        if not status:
            raise HTTPException(400, "缺少 status")
        try:
            return service.upsert_watchlist_entry(
                symbol, status, note=payload.get("note"),
                tags=payload.get("tags"))
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.delete("/api/watchlist", dependencies=[Depends(require_api_key)])
    def watchlist_delete(symbol: str):
        removed = service.delete_watchlist_entry(symbol)
        return {"removed": removed}

    @app.get("/api/system/status")
    def system_status():
        """Dashboard 系统状态页用：scan/backfill 时间、Discord 状态、最近推送。"""
        return service.get_system_status()

    @app.get("/api/system/quality")
    def system_quality(limit: int = 200):
        """数据质量异常 symbol 列表（非 DATA_OK）。System 页面展示用。"""
        return {"items": service.list_quality_issues(limit=limit)}

    @app.get("/api/symbol-detail")
    def symbol_detail(symbol: str, history_hours: int = 72):
        """单币种详情：最新 snapshot + 状态路径 + 历史 + board 名次。

        symbol 用 query param 传递，避免 path 解析时 / 和 : 的歧义。
        Discord 推送的 link 与 dashboard 深链都用这个端点。
        """
        detail = service.get_symbol_detail(symbol, history_hours=history_hours)
        if detail is None:
            raise HTTPException(404, "no snapshot for symbol")
        return detail

    @app.post("/api/state/run-validation", dependencies=[Depends(require_api_key)])
    async def state_run_validation(lookahead_hours: int = 24, max_batch: int = 200):
        """手动触发一次 outcome 验证 backfill。"""
        return await service.validate_outcomes(lookahead_hours=lookahead_hours,
                                                 max_batch=max_batch)

    @app.get("/", response_class=HTMLResponse)
    def dashboard():
        return DASHBOARD_HTML

    return app
