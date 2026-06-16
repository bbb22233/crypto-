# Issue 01 — 扫描结果单一事务 + 写失败可观测

**优先级**：🔴 必修
**对应 REPAIR_PLAN**：TXN-1 + TXN-6
**估计工作量**：S（半天）

---

## 目标

让一轮 `_do_rescan` 的写入要么全部成功、要么对外不可见；写入失败必须在 dashboard / `system_event` 表上**显式可见**，而不是只 `log.warning`。

## 当前状态

[src/fx/service.py:116](src/fx/service.py:116) 当前流程：

```python
async with self._rescan_lock:
    ...
    self.store.save_result(summary)         # ① 先写 scan_result（latest）
    self._persist_snapshots(snapshots)      # ② 再写 scan_snapshot
    self._refresh_data_quality()            # ③ 写 symbol_data_quality
    await self._dispatch_alerts(...)        # ④ 网络 IO
```

**问题 1（TXN-1）**：① 与 ② 之间任一步抛错，`scan_result` 已写、`scan_snapshot` 没写。dashboard 顶端「最新一轮」 vs boards / drilldown 数据不一致，且只能等下次 `force=True` 才会修复。

**问题 2（TXN-6）**：`_persist_snapshots`（[service.py:208](src/fx/service.py:208)）的 `except Exception: log.warning(...)` 把 SQLite 写失败完全吞掉。生产环境磁盘满 / `database is locked` 时扫描看起来「成功」，dashboard 仍绿灯，运维只能从日志字符串里发现。

## 不在范围内（避免 scope creep）

- ❌ 把整个 `_do_rescan` 包成事务（含网络 IO）：那需要 outbox 模式，不在本 issue 范围
- ❌ Webhook 重发的 idempotency：见 REPAIR_PLAN TXN-2
- ❌ `_dispatch_alerts` 放进事务：alert 失败不应回滚扫描

## 验收标准

1. **原子写入**：mock `save_snapshots` 抛 `sqlite3.OperationalError`，断言：
   - `load_result().as_of` 仍是上一轮的值（未被 ① 污染）
   - `fetch_latest_snapshots()` 与 `load_result()` 返回的 run_id 一致
2. **可观测**：同样的 mock 场景下，断言：
   - `system_event` 表新增一条 `severity='critical'`, `kind='scan_persist_failed'` 记录
   - `/api/system/status` 响应的 `health` 字段为 `degraded`
   - `/readyz` 返回 503
3. **正常路径不受影响**：现有 `tests/test_service*.py` 全数通过。

## 实施草图

### 1. Store 提供事务上下文

[src/fx/output/store.py](src/fx/output/store.py)：

```python
@contextmanager
def transaction(self):
    with self._lock:
        try:
            self._conn.execute("BEGIN")
            yield self._conn
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

# save_result / save_snapshots / refresh_data_quality 增加 cur 可选参数
# 若传入则复用，不再各自 commit
def save_result(self, summary, *, conn=None):
    target = conn or self._conn
    ...
```

### 2. Service 合并三步为单一事务

[src/fx/service.py:116](src/fx/service.py:116)：

```python
async with self._rescan_lock:
    summary, snapshots = await self._do_rescan_core(force=force)
    try:
        await asyncio.to_thread(self._persist_atomically, summary, snapshots)
    except Exception as e:
        await asyncio.to_thread(
            self.store.system_event_create,
            kind="scan_persist_failed",
            severity="critical",
            extra={"error": repr(e), "run_id": summary.get("run_id")},
        )
        self._health_state = "degraded"
        raise
    self._last_summary = copy.deepcopy(summary)
    # alert 在事务外
    asyncio.create_task(self._dispatch_alerts_safe(summary))

def _persist_atomically(self, summary, snapshots):
    with self.store.transaction() as conn:
        self.store.save_result(summary, conn=conn)
        self.store.save_snapshots(snapshots, conn=conn)
        self.store.refresh_data_quality(conn=conn)
```

### 3. Health 端点 / dashboard 红灯

[src/fx/output/web/app.py](src/fx/output/web/app.py)：

```python
@app.get("/api/system/status")
def system_status():
    recent_critical = svc.store.system_event_count_since(
        kind="scan_persist_failed", severity="critical", since_ms=now_ms - 3600_000
    )
    health = "degraded" if recent_critical > 0 else "ok"
    return {..., "health": health, "critical_events_1h": recent_critical}

@app.get("/readyz")
def readyz():
    if svc._health_state == "degraded":
        raise HTTPException(503)
    return {"ok": True}
```

Dashboard 顶端读 `health` 字段，红灯+一行错误摘要。

### 4. 测试

新增 [tests/test_scan_atomicity.py](tests/test_scan_atomicity.py)：

```python
async def test_save_snapshots_failure_does_not_pollute_result(svc, monkeypatch):
    prev_as_of = svc.store.load_result()["as_of"]
    monkeypatch.setattr(svc.store, "save_snapshots", lambda *a, **k: raise_op_err())
    with pytest.raises(Exception):
        await svc.rescan(force=True)
    assert svc.store.load_result()["as_of"] == prev_as_of  # 未污染
    events = svc.store.system_events_since(0)
    assert any(e["kind"] == "scan_persist_failed" for e in events)

async def test_readyz_degrades_after_persist_failure(svc, client, monkeypatch):
    ...
    r = await client.get("/readyz")
    assert r.status_code == 503
```

## 风险与回滚

- **风险**：把三步写入合到单一 transaction 后，长 transaction 期间 `_lock` 持锁时间略长。但在 WAL（见 TXN-3，可单独 PR）下读不受影响。
- **回滚**：保留旧的 `save_result/save_snapshots` 独立路径作为 fallback；新事务接口默认关闭，env `FX_ATOMIC_PERSIST=1` 启用。验证一周稳定后默认开启。

## 完成定义（DoD）

- [ ] 三处 store 函数支持复用 `conn`
- [ ] `_persist_atomically` 合并写入
- [ ] `system_event` 表新增 `scan_persist_failed` 记录
- [ ] `/readyz` + `health` 字段
- [ ] 新单测 + 现有测试全数通过
- [ ] 跑一次真实 `fx run-scan`，确认正常路径无回归
