# 加密扫盘器 第二轮修复文档

承接 `AUDIT_FIXES.md`（已完成 23 项 + 4 项测试盲区），本文档对应**两轮新审查（按目录 5 个 + 跨档切角 5 个）**总计 **~70 项新发现**，按依赖与风险排序为 7 个 Phase。

每项给出：**编号 / 位置 / 根因 / 修复方案 / 验证**。

---

## 事后复核标记（重要）

报告完成后经用户复核，下列条目状态调整。**正文中以 ✅ ❌ ⚠️ 在标题旁标记**：

- ✅ **已修 / 已不成立**：CLEAN-1 中的 `subscription remove` 已 normalize；BIZ-8（"bw_rank 只在 1d 算"）经核查 [engine.py:74](src/fx/indicators/engine.py:74) 对每个 tf 都算 bw_rank，整条不成立；**DATA-1**（NaN 绕过 `is None`）已在更早一轮通过 [states/numbers.py](src/fx/states/numbers.py) 的 `is_missing_number()` 修复，REPAIR_PLAN 此条目过期。
- ⚠️ **不修（语义澄清）**：**DATA-2**（`prev_close` 已收线分支）— 现行 `c_c.iloc[-1]` 实际是 realtime anchor 语义，与「相对当前 K 的上一根 close」是不同字段；正常 cron + ccxt 路径下永远走未收线分支，已收线分支只在历史/测试/交易所未吐新 bar 时触发，两种语义都成立。详见 DATA-2 章节核对块。
- ⚠️ **方向对但量级/严重度被夸大**：PERF-1（`_rma` 向量化，ewm 与 Wilder seed 不完全等价，量级也非灾难）、PERF-2（`override_unclosed` copy 不是热点）、ASYNC-3（`threading.Lock` 只在 SQLite 操作时持锁，非整轮）、ASYNC-4（同进程已被 `asyncio.Lock` 串行化，race 仅在多进程场景才成立）。
- ⚠️ **方向对但措辞需修正**：TXN-2 标题改为 "at-least-once + idempotency key"（webhook 天生无法 exactly-once）；DRIFT-2 中 API 路径为 `/api/state/validation` 而非 `/api/validation`。
- 📝 **术语统一**：全文 "4 tf" 改为 "3 tf"（settings 实际为 `["1h","4h","1d"]`）。

**真正优先（用户判定）**：TXN-1、TXN-6、DRIFT-1、DRIFT-2、BIZ-1/3/4、PERF-6 — 已抽出独立 issue 文档：
- [`ISSUE_01_scan_atomicity.md`](ISSUE_01_scan_atomicity.md) — TXN-1 + TXN-6
- [`ISSUE_02_rule_version_binding.md`](ISSUE_02_rule_version_binding.md) — DRIFT-1
- [`ISSUE_03_outcome_validation.md`](ISSUE_03_outcome_validation.md) — DRIFT-2 + BIZ-1/3/4

---

## 修复分期总览

| Phase | 主题 | 编号区间 | 关键收益 |
|-------|------|---------|---------|
| 1 | 数据正确性补强 | DATA-1 ~ DATA-7 | 消除 NaN 静默通过、prev_close 跳变、percentile 视窗偏移 |
| 2 | 一致性与事务 | TXN-1 ~ TXN-6 | scan 写入原子化、告警去重不丢不重、SQLite 健壮性 |
| 3 | 性能与规模化 | PERF-1 ~ PERF-10 | CPU、内存、I/O 各降一个量级 |
| 4 | 并发与异步正确性 | ASYNC-1 ~ ASYNC-7 | 解决 sync sqlite 阻塞 loop、rescan 锁内 IO、race 重发 |
| 5 | 安全与对外暴露 | SEC-1 ~ SEC-5 | 默认无鉴权写端点收紧、Discord 命令权限、webhook 429 处理 |
| 6 | 失败模式与可观测 | RES-1 ~ RES-6 | SQLite 写失败显式红灯、universe fallback 可见、备份验证 |
| 7 | 契约/业务/清理 | DRIFT/BIZ/CLEAN | 规则规格文档、state_version 自动绑定、死代码、配置漂移 |

**强烈建议**：Phase 1+2 必须先合并，其余 Phase 都建立在「数据写入是原子的、且 NaN 不会冒充有效值」这个前提之上。

---

## Phase 1 ── 数据正确性补强

### ~~DATA-1~~ ✅ 已完成（核对：REPAIR_PLAN 此条过期）

**核对日期**：2026-06-17 后核对。

**实际状态**：
- [src/fx/states/composite.py:48,52](src/fx/states/composite.py:48) 已用 `is_missing_number(v)`
- [src/fx/states/quality.py:62,65,72,73](src/fx/states/quality.py:62) 同样
- 封装在 [src/fx/states/numbers.py](src/fx/states/numbers.py) 的 `is_missing_number()`，统一处理 `None | NaN`
- 本条目所述问题在更早一轮已修，本 REPAIR_PLAN 撰写时未察觉。条目作废。

---

### ~~DATA-2~~ ⚠️ 不修（核对：语义澄清后不视为 bug）

**核对日期**：2026-06-17 后核对。

**位置**：[src/fx/indicators/engine.py:77](src/fx/indicators/engine.py:77) `prev_close = float(c_c.iloc[-1])`。

**实际语义分析**：

| 末根状态 | `_last_bar_is_closed` | `closed` | `c_c.iloc[-1]` 等于 |
|---|---|---|---|
| 未收线（正常 cron）| False | `df.iloc[:-1]` | `df["close"].iloc[-2]`（前一根已收线 close）|
| 已收线（历史/测试/交易所未吐新 bar）| True | `df`（全部）| `df["close"].iloc[-1]`（剛收线那根的 close）|

**两种语义都成立**，本字段实际是 **realtime anchor** 而非「相对当前 K 的上一根 close」：
- 正常 cron + ccxt + `override_unclosed` 流程下，末根永远是未收线 K → 走未收线分支 → 取上一根真正收盘 ✓
- 在「交易所还没吐出新开的未收线 K，只回传到刚收完的那根」的真实场景下，已收线分支取 `iloc[-1]`（刚收完那根）作为下一个 realtime bar 的 anchor 也是对的；改成 `iloc[-2]` 反而会落后一根

**决定不修**。AUDIT_FIXES M2 line 174 的一句话与现行实现的语义歧义，但实际运行路径正确，没有可重现的 bug 触发场景。

**未来约束**：如果某天需要「相对当前 K 的上一根已收线 close」的语义（与 realtime anchor 不同），**应新增独立字段**（如 `previous_closed_close`），不要覆盖现有 `prev_close`，避免破坏 realtime watch 的 anchor 行为。

---

### DATA-1（原条目，已被上方核对作废）：MAD 在历史不足时返回 NaN，绕过 `_insufficient_reasons` 的 `is None` 检查

**位置**：[src/fx/states/composite.py:46](src/fx/states/composite.py:46)，配合 [src/fx/indicators/mad.py:24](src/fx/indicators/mad.py:24)、[src/fx/states/quality.py:88](src/fx/states/quality.py:88)。

**根因**：`mad.daily_mad` 在日线历史 < `ma_short`/`ma_long` 时返回 `float('nan')`（不是 `None`）；`_insufficient_reasons` 只做 `v is None` 判断，NaN 被放行；下游 `_classify_daily_position`/`_classify_mad_state` 中所有 `abs(NaN) <= …`、`NaN > 0` 一律 False，最终静默归为 `MIDLINE`/`MAD_NEUTRAL`。新币、ma72 不足直接被误判进榜单。

**修复**：

```python
# src/fx/states/composite.py 顶部
import math
def _is_missing(v) -> bool:
    return v is None or (isinstance(v, float) and math.isnan(v))

# _insufficient_reasons / quality._funding_missing / _missing_rank_fields 全部改用 _is_missing
```

或在源头修：`mad.daily_mad` 在 NaN 出口处显式 `return None`，`percentile_rank` 同理。

**验证**：新增 `tests/test_quality_nan.py`：构造历史 < ma_long 的 daily df，断言 `composite.summarize(...).symbol_state == "INSUFFICIENT_DATA"`。

---

### DATA-2（原条目，已被上方核对作废）：`engine._period_metrics` 已收线时 `prev_close` 取到自己

**位置**：[src/fx/indicators/engine.py:77](src/fx/indicators/engine.py:77)。

**根因（原审查员视角）**：`prev_close = float(c_c.iloc[-1])`。当末根 K 已收线时 `closed == df`，`c_c.iloc[-1]` 就是当根 close 本身，与 `close.iloc[-1]` 相等——与 `AUDIT_FIXES.md M2` 中规定的「末根本就已收线，则 `prev_close = c_c.iloc[-2]`」相违。realtime watch 的 anchor 会跟着收线跳变。

**核对结论**：见上方 ~~DATA-2~~ 块。此字段是 realtime anchor 语义而非「相对当前 K 的上一根 close」，现行实现两分支语义一致，正常 cron 路径正确，不修。

---

### DATA-3：`percentile_rank` 在切窗前过滤 NaN，实际视窗被拉长

**位置**：[src/fx/indicators/percentile.py:20](src/fx/indicators/percentile.py:20)。

**根因**：`arr = arr[~np.isnan(arr)]` 在 `arr[-window:]` 之前执行；对 ATR/Bollinger/`change_pct` 这类前段必然 NaN warm-up 的序列，rank 视窗实际比文档宣告的长 14~21 根，与「过去 N 根的百分位」语义不符。

**修复**：

```python
def percentile_rank(arr, window=None, current=None):
    if window is not None and window > 0:
        arr = arr[-window:]          # 先切窗
    arr = arr[~np.isnan(arr)]        # 再过滤
    ...
```

**验证**：新增单测：构造一个前 20 根为 NaN、后 200 根递增的序列，window=200，断言 rank 等价于「最后 200 根中（含 20 个 NaN）的非 NaN 排名」而非「最后 200 个非 NaN 的排名」。

---

### DATA-4：`elapsed_fraction` 时钟漂移时返回 1/span 而非告警

**位置**：[src/fx/indicators/timeframe.py:33](src/fx/indicators/timeframe.py:33)。

**根因**：`now < open_time`（NTP 回退、bar index 异常）时返回 `1.0/span`，把「未来时刻的 bar」当作「刚开盘」处理，下游 `remaining_energy` 算出来看似正常但偏离设计语义。

**修复**：

```python
if elapsed_sec < 0:
    log.warning("elapsed_fraction: now<open_time, tf=%s open=%s now=%s", tf, open_time, now)
    return 0.0   # 或 raise，由 caller 决定 fallback
```

**验证**：`tests/test_timeframe.py` 新增 `now < open_time` 用例。

---

### DATA-5：`outcome.price_anchor <= 0` 未挡 NaN

**位置**：[src/fx/states/outcome.py:64](src/fx/states/outcome.py:64)。

**根因**：`if price_anchor is None or price_anchor <= 0`：`NaN <= 0` 为 False，NaN 会继续走除法产生 NaN outcome 写入库。

**修复**：

```python
import math
if price_anchor is None or math.isnan(price_anchor) or price_anchor <= 0:
    return ...
```

**验证**：构造 anchor=float('nan') 的用例，断言 outcome 被标 invalid 而非 NaN 入库。

---

### DATA-6：无前缀 snapshot 在 outcome backfill 时随机挑 provider

**位置**：[src/fx/states/outcome.py:222](src/fx/states/outcome.py:222)。

**根因**：`provider = providers.get(exch) if exch else next(iter(providers.values()), None)`。多所模式下旧 snapshot 若无前缀，会拉到错误交易所的未来 K 线污染 outcome 统计。

**修复**：

```python
if not exch:
    log.warning("snapshot %s lacks exchange prefix; skip backfill", snapshot.symbol)
    skipped_no_provider += 1
    continue
provider = providers.get(exch)
if provider is None:
    log.warning("no provider for exchange=%s; skip", exch)
    skipped_no_provider += 1
    continue
```

**验证**：构造 symbol 不含 `:` 前缀的 snapshot，断言 backfill skip 计数 +1 而非随机出 outcome。

---

### DATA-7：`ohlc.remaining_energy_pct` 缺 NaN guard

**位置**：[src/fx/indicators/ohlc.py:60](src/fx/indicators/ohlc.py:60)。

**根因**：engine 调用前已加保护，但函数本身对外暴露时无防护。

**修复**：函数开头加 `if math.isnan(atr_pct_value) or math.isnan(amplitude_pct_value): return float('nan')`。

**验证**：单测覆盖 NaN 入参。

---

## Phase 2 ── 一致性与事务

### TXN-1：`save_result` 与 `_persist_snapshots` 不在同一事务

**位置**：[src/fx/service.py:84-87](src/fx/service.py:84)。

**根因**：依序调用 `save_result` → `_persist_snapshots` → `_refresh_data_quality` → `_dispatch_alerts`，其中 `_persist_snapshots` 半路异常被吞（只 `log.warning`）。结果：`scan_result.payload` 显示「本轮 N 个 symbol」，但 `scan_snapshot` 空或半满，**永久不一致**直到下次 `force=True`。

**修复**：把这四步包进 `Store.run_scan_transaction(...)` 上下文：

```python
with self.store.txn() as cur:
    self.store.save_result(summary, cur=cur)
    self.store.save_snapshots(snapshots, cur=cur)
    self.store.refresh_data_quality(cur=cur)
# alert 放事务外（参考 ASYNC-1）
```

事务回滚时 `_last_summary` 不更新。

**验证**：`tests/test_service_atomicity.py`：让 `save_snapshots` 抛错，断言 `load_result()` 仍是上一轮的 `as_of`。

---

### TXN-2 ⚠️：告警 at-least-once + idempotency key（原标题 "exactly-once" 不准确）

**位置**：[src/fx/notify/discord.py:344-368](src/fx/notify/discord.py:344)。

**根因**：`notifier.send()` 200 OK → `alert_mark_sent` → `_log_outcome`。若 `mark_sent` 前 crash/SIGKILL/disk full，冷却表无记录，下轮 dispatch 重发；webhook 5xx 但实际送达，重试 = 用户收 N 条。

**注**：HTTP webhook 端没有 idempotency 协议，无法做到 exactly-once。本条目标是 at-least-once + idempotency key 减少**放大**，不是消除重复。

**修复**：

```python
# 发送前先写 pending
alert_log_id = self.store.alert_log_create(symbol, alert_type, "pending", payload_hash)
sent_ok = await notifier.send(...)
# 用 alert_log_id 作 idempotency key（同 id 不重发）
self.store.alert_log_finalize(alert_log_id, "sent" if sent_ok else "failed")
if sent_ok:
    self.store.alert_mark_sent(symbol, alert_type, payload_hash)
```

Webhook URL 模板支持 `?nonce={alert_log_id}`，Discord 服务端不会因此重复显示。

**验证**：模拟 `alert_mark_sent` 抛错，断言重启后下轮不会重发同 payload_hash 的告警。

---

### TXN-3：SQLite 缺 `PRAGMA WAL/busy_timeout/foreign_keys`

**位置**：[src/fx/output/store.py:88](src/fx/output/store.py:88) `_init`。

**根因**：全进程单连线单锁，dashboard 读被 batch insert 串行化；FK 约束（`state_outcome.snapshot_id → scan_snapshot.id`）形同注释。

**修复**：

```python
self._conn.executescript("""
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;
PRAGMA foreign_keys=ON;
""")
```

并在 `scan_snapshot` 上对 `state_outcome` 加 `ON DELETE CASCADE`。

**验证**：`tests/test_store_pragmas.py`：断言 `PRAGMA journal_mode` 返回 `wal`、`foreign_keys` 返回 1。

---

### TXN-4：`delete_old_rows` 对 `scan_snapshot` 无 LIMIT 全表 DELETE

**位置**：[src/fx/output/store.py:606](src/fx/output/store.py:606)。

**根因**：SQLite 单写锁，retention 一次砍几十万行整库卡数秒~分钟；不 cascade 到 `state_outcome`。

**修复**：

```python
while True:
    cur.execute(f"""
        DELETE FROM {table}
        WHERE rowid IN (
            SELECT rowid FROM {table} WHERE {ts_col} < ? LIMIT 5000
        )
    """, (cutoff,))
    if cur.rowcount == 0: break
    self._conn.commit()
```

配合 TXN-3 的 `ON DELETE CASCADE` 自动清理孤儿 outcome。

**验证**：往 `scan_snapshot` 写 100k 行，跑 retention，断言整体耗时 < 5s 且无 long lock。

---

### TXN-5：`heartbeat_finish` 用 `total_changes` 判命中是 race-prone

**位置**：[src/fx/output/store.py:541-549](src/fx/output/store.py:541)。

**根因**：`self._conn.total_changes` 是连线生命周期累计值，不是本次 UPDATE 命中数；第一次写入后永远非零；逻辑实质靠后续 SELECT 兜底，且 `INSERT OR REPLACE` 会抹掉并行 `heartbeat_start` 的 `last_started_at`。

**修复**：直接对称改写为 `INSERT ... ON CONFLICT(job_name) DO UPDATE` 配 `excluded.*`：

```python
cur.execute("""
INSERT INTO job_heartbeat(job_name, last_finished_at, last_status, last_error, updated_at)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(job_name) DO UPDATE SET
  last_finished_at = excluded.last_finished_at,
  last_status = excluded.last_status,
  last_error = excluded.last_error,
  updated_at = excluded.updated_at
""", (...))
```

**验证**：并发 100 次 `heartbeat_start + heartbeat_finish`，断言 `last_started_at` 不被抹。

---

### TXN-6：SQLite 写失败的「无声降级」鏈

**位置**：[src/fx/service.py:171](src/fx/service.py:171)、[src/fx/notify/discord.py:283](src/fx/notify/discord.py:283)、[src/fx/ops/heartbeat.py:65](src/fx/ops/heartbeat.py:65)。

**根因**：三处 `except Exception: log.warning`。磁盘满/`database is locked` 时扫描看起来「成功」，但状态时序、告警审计、心跳全丢，dashboard 仍绿灯。

**修复**：

1. 三处 `except` 内 `self.store.system_event_create('sqlite_write_failed', severity='critical', extra={...})`，失败次数累计到 N 次后触发红灯。
2. `data_quality.run_all_checks` 加 SQLite 健康度检查：`PRAGMA quick_check` + 最近 1 小时 `system_event` 中 severity=critical 的数量。
3. Dashboard 顶端显示红灯。

**验证**：测试中 mock store 写失败，断言 `system_event` 表有红灯记录，dashboard JSON 顶端 `health.sqlite='red'`。

---

## Phase 3 ── 性能与规模化

### PERF-1 ⚠️：`_rma` 纯 Python 逐行循环 ⇒ 向量化（量级被夸大，等价性需谨慎）

**位置**：[src/fx/indicators/engine.py:30](src/fx/indicators/engine.py:30)。

**根因**：200 sym × 3 tf × ~233 K × 14 期 ≈ **每轮 ~140k Python 迭代**。**复核说明**：CPU 实测大约几十 ms/轮，称不上「灾难」；且 `ewm(alpha=1/period, adjust=False)` 与 Wilder 首根 SMA seed 在数值上不完全等价，需要单独 seed 处理。降级为可选优化。

**修复**：

```python
def _rma(values: pd.Series, period: int) -> pd.Series:
    # Wilder's RMA 等价于 alpha=1/period 的 EMA（首根 seed 用 SMA）
    sma_seed = values.iloc[:period].mean()
    seeded = values.copy()
    seeded.iloc[:period] = float('nan')
    seeded.iloc[period - 1] = sma_seed
    return seeded.ewm(alpha=1.0 / period, adjust=False).mean()
```

**验证**：与旧 `_rma` 输出在已知序列上误差 < 1e-9；benchmark 200 sym × 4 tf 全跑应从 ~300 ms 降到 < 30 ms。

---

### PERF-2 ⚠️：`override_unclosed` 每帧整 df 复制 ⇒ inplace 改末根（量级被夸大）

**位置**：[src/fx/data/binance.py:38](src/fx/data/binance.py:38)。

**根因**：200 × 3 = 600 次 ~257-row × 5-col DataFrame 复制 ≈ ~12 MB/轮。**复核说明**：算出来是真，但 GC 在毫秒级处理，非热点；降级为可选优化。

**修复**：先解除 cache 共享后只改末根：

```python
df = df.copy(deep=False)        # 仅复制管理层，share data buffer
last = df.index[-1]
df.at[last, 'close'] = live_price
df.at[last, 'high'] = max(df.at[last, 'high'], live_price)
df.at[last, 'low']  = min(df.at[last, 'low'],  live_price)
return df
```

**验证**：用 `tracemalloc` 跑一轮 200-sym scan，断言 peak alloc 比修前少 ≥ 10 MB。

---

### PERF-3：去掉 `scan_result.payload` 整包 JSON 重复

**位置**：[src/fx/service.py:142-172](src/fx/service.py:142)、[src/fx/output/store.py:254](src/fx/output/store.py:254)。

**根因**：每 symbol 的 period_states/symbol_state/scores 在 `_persist_snapshots` 单独 dumps，又被 `save_result` 整体再 dumps 一次，**同一份数据三份 RAM**。

**修复**：dashboard `/api/scan/latest` 改派生 `scan_snapshot`（latest run）：

```python
# service.get_latest_summary() -> 从 fetch_latest_snapshots() 拼装
# scan_result 只留 as_of/run_id/symbol_count/state_version 等元信息
```

**验证**：peak alloc 再降 ~5 MB；`scan_result` 表大小（90d 保留）应从 GB 级降到 MB 级。

---

### PERF-4：`fetch_latest_snapshots` 子查询 + 200 次 row lookup

**位置**：[src/fx/output/store.py:318-334](src/fx/output/store.py:318)。

**根因**：`WHERE timestamp = (SELECT MAX(timestamp) ...)` 走两次索引；且 `SELECT *` 拉回三个 JSON blob ~30 KB × 200。

**修复**：

```python
# 维护单行元表 latest_run
# 或改 WHERE run_id = (SELECT run_id FROM scan_snapshot ORDER BY id DESC LIMIT 1)
# 列表视图用 SELECT 显式短字段，drilldown 再查 JSON
```

**验证**：dashboard `/api/scan/latest` 响应大小从 ~500 KB 降到 < 100 KB；p95 < 50 ms。

---

### PERF-5：`build_boards` 每 snapshot 多次 `json.loads`

**位置**：boards 路径每 snapshot × 2 JSON 列 × 5 boards = **~2000 次 `json.loads`/轮**。

**修复**：在 `fetch_latest_snapshots` 出口处 reparse 一次，缓存在 row 对象上。

**验证**：boards 路径 wall-time 减半。

---

### PERF-6：dashboard `setInterval(loadLatest, 5000)` 完整重拉 + DOM 重建

**位置**：[src/fx/output/web/dashboard.py](src/fx/output/web/dashboard.py) 前端 JS。

**根因**：每 5s 拉 ~300-500 KB JSON + 重建 3200 个 DOM 节点。

**修复**：

1. `/api/scan/latest` 响应加 `ETag: as_of` header；前端带 `If-None-Match` 命中 304 跳过重渲染。
2. 表格用 `<table>.replaceChildren()` 或仅 diff 变化的行。

**验证**：浏览器 devtools 看每 5s 网络请求大小从 500 KB 降到 < 1 KB（304 命中）。

---

### PERF-7：engine 内 numpy 重建 + per-period `_last_bar_is_closed` 重复

**位置**：[src/fx/indicators/engine.py:43-94](src/fx/indicators/engine.py:43)。

**根因**：`closed.to_numpy()` 每个 (sym, tf) 重建 4-7 次 = ~5600 次/轮。

**修复**：`_period_metrics` 开头算一次：

```python
closed_np = closed[['high','low','close','open']].to_numpy()
is_closed_flag = _last_bar_is_closed(df, tf, now)
```

下游全部传 ndarray + flag。

**验证**：benchmark 再降 10-20 ms/轮。

---

### PERF-8：outcome backfill 无 outcome 层并发限制

**位置**：[src/fx/states/outcome.py:184](src/fx/states/outcome.py:184)。

**根因**：冷启动一次拉 5000 个 future K，配合 tenacity 重试 3×5000 串行化在 sem 上，可达 30+ 分钟锁死 `heartbeat_scope("backfill")`。

**修复**：

```python
DEFAULT_BACKFILL_BATCH = 500
sem = asyncio.Semaphore(getattr(settings, 'outcome_concurrency', 8))
async def _one_guarded(s):
    async with sem:
        return await _one(s)
```

并把 `max_batch` 默认从 5000 降到 500。

**验证**：冷启动 5000 pending 跑完应在 < 5 分钟；`heartbeat_scope("backfill")` 不会拖过 cron 一周期。

---

### PERF-9：`save_outcome` 每笔一个 commit/fsync

**位置**：[src/fx/output/store.py:355](src/fx/output/store.py:355)。

**修复**：新增 `save_outcomes(rows: list)` 批量版本，单 transaction executemany。

**验证**：1000 outcome backfill 耗时从 ~30s 降到 < 2s。

---

### PERF-10：`get_watchlist_map` 用变长 `IN (?,?,...)` placeholder

**位置**：[src/fx/output/store.py:782](src/fx/output/store.py:782)。

**根因**：超过 SQLITE_MAX_VARIABLE_NUMBER（旧版 999）直接 `OperationalError`。

**修复**：分块 500 查询合并结果。

**验证**：传入 2000 个 symbol 不报错。

---

## Phase 4 ── 并发与异步正确性

### ASYNC-1：`_rescan_lock` 内执行 `_dispatch_alerts`（网络 IO）

**位置**：[src/fx/service.py:62-70](src/fx/service.py:62)。

**根因**：alert dispatch 可耗数秒；持锁期间 web rescan 全排队、节流 30s 视窗被吃光、scheduler `misfire_grace=120` 可能被挤掉。

**修复**：

```python
async with self._rescan_lock:
    summary = await self._do_rescan_core(force=force)
    self._last_summary = copy.deepcopy(summary)  # 修 ASYNC-2
# 锁外
asyncio.create_task(self._dispatch_alerts_safe(summary))
```

**验证**：手工跑 rescan + 同时压 web 5 个并发 rescan，第二个 rescan 节流时间 < 100 ms。

---

### ASYNC-2：`_last_summary` 以引用返回污染缓存

**位置**：[src/fx/service.py:66](src/fx/service.py:66)。

**修复**：返回 `copy.deepcopy(self._last_summary)`，或在节流命中分支前 deepcopy。

**验证**：调用方修改 summary 后，下次节流命中返回的 summary 与修改值无关。

---

### ASYNC-3 ⚠️：同步 SQLite 在 async `_do_rescan` 中阻塞 loop（只在 SQLite 操作时窗，非整轮）

**位置**：[src/fx/service.py:84-87](src/fx/service.py:84)、[src/fx/ops/heartbeat.py:45](src/fx/ops/heartbeat.py:45)。

**修复**：

```python
await asyncio.to_thread(self.store.save_snapshots, rows)
```

或在 Store 上提供 async wrapper 统一处理。Heartbeat 的 `__aenter__/__aexit__` 同理。

**验证**：scan 期间另起协程跑 `asyncio.sleep(0.01)` 100 次，断言总耗时 < 1.5s（说明 loop 未被阻塞）。

---

### ASYNC-4 ⚠️：alert dedup `read-then-write` race（同进程已被 `_rescan_lock` 串行化，仅多进程场景成立）

**位置**：[src/fx/notify/discord.py:289-358](src/fx/notify/discord.py:289)。

**根因**：cron `_dispatch_alerts` 与 Discord `/rescan` 同时跑，第一次 `mark_sent` 未落盘前第二次 `_filter_cooldown` 读到 `last=None` → 重复推送。**复核说明**：[service.py:48](src/fx/service.py:48) `_rescan_lock = asyncio.Lock()` + scheduler `max_instances=1` 已串行化同一进程内并发；此 race 仅在多进程或不同 alert 通道并发时成立。优先级降级。

**修复**：路由器内加 `asyncio.Lock`，或把 cooldown 检查 + mark 包成单条 SQL：

```sql
INSERT INTO alert_send_log(symbol, alert_type, last_sent_ms)
VALUES (?, ?, ?)
ON CONFLICT(symbol, alert_type) DO UPDATE SET last_sent_ms=excluded.last_sent_ms
WHERE excluded.last_sent_ms - last_sent_ms >= ?
RETURNING last_sent_ms;
```

返回行数 = 0 表示冷却中跳过。

**验证**：并发 2 个 dispatch task 跑同一 symbol，断言 webhook 只发一次。

---

### ASYNC-5：`async with _rescan_lock` 中途被 cancel

**位置**：[src/fx/service.py:62](src/fx/service.py:62)。

**修复**：

```python
try:
    async with self._rescan_lock:
        ...
except asyncio.CancelledError:
    log.warning("rescan cancelled mid-flight; rolling back")
    # _last_summary 不动；TXN-1 的事务自动回滚
    raise
```

**验证**：手工 cancel 一个跑到一半的 rescan，断言 `load_result().as_of` 仍是上一轮。

---

### ASYNC-6：scheduler 进程重启漏跑

**位置**：[src/fx/scanner/scheduler.py:95](src/fx/scanner/scheduler.py:95)。

**根因**：`AsyncIOScheduler` 默认 memory jobstore，重启后 `misfire_grace_time` 无前次 `next_run_time` 可比，跳过的整点 cron 不会 catch-up。

**修复**：

1. 用 `SQLAlchemyJobStore(url='sqlite:///fx.db')` 持久化。
2. 或启动时主动跑一次 `_scan_job()` 触发补跑。

**验证**：进程 kill 10 分钟后重启，断言整点 snapshot 不缺。

---

### ASYNC-7：进程退出未关闭 scheduler / ccxt session

**位置**：[src/fx/main.py](src/fx/main.py) 各子命令出口。

**修复**：

```python
try:
    await run()
finally:
    if scheduler: scheduler.shutdown(wait=False)
    for p in providers.values():
        try: await p.close()
        except Exception: pass
```

**验证**：Ctrl+C 退出无「Unclosed client session」warning。

---

## Phase 5 ── 安全与对外暴露

### SEC-1：`FX_API_KEY` 未设置时所有写端点匿名可用

**位置**：[src/fx/output/web/app.py:22-27](src/fx/output/web/app.py:22)。

**根因**：`POST /api/rescan`、`PUT/DELETE /api/watchlist`、`POST /api/state/run-validation` 全裸奔；`note` 可匿名广播。

**修复**：fail-closed：

```python
if not API_KEY:
    log.error("FX_API_KEY unset; refusing to enable write endpoints")
    app.state.write_enabled = False

@app.post("/api/rescan")
async def rescan(...):
    if not app.state.write_enabled: raise HTTPException(503, "write endpoints disabled")
    if request.headers.get("X-API-Key") != API_KEY: raise HTTPException(401)
```

或启动时若未设置则随机生成 token 并打到 stdout（`fx serve --print-token` 模式）。

**验证**：未设 env 跑 `fx serve`，`curl -X POST /api/rescan` 返回 503/401。

---

### SEC-2：写端点无限速、无 Origin 验证

**修复**：

1. 加 `slowapi` 或自写令牌桶，每 IP `POST /api/rescan` 每分钟 5 次上限。
2. 验证 `Origin` header 在 allowed list 内。

**验证**：脚本压测 60 次/分钟，前 5 次 200、之后 429。

---

### SEC-3：Discord `/rescan` `/sub` 零权限检查

**位置**：[src/fx/output/discord_bot/bot.py:40-63](src/fx/output/discord_bot/bot.py:40)。

**修复**：

```python
DISCORD_ADMIN_IDS = set(os.getenv('DISCORD_ADMIN_IDS','').split(','))
def admin_only(it: discord.Interaction):
    return str(it.user.id) in DISCORD_ADMIN_IDS

if cmd == "/rescan" and not admin_only(it):
    await it.response.send_message("⛔ 仅管理员可触发", ephemeral=True); return
```

`/sub target` 用正则 `^[A-Z0-9]+/[A-Z]+(:[A-Z]+)?$` 校验。

**验证**：非 admin 用户调 `/rescan` 返回拒绝；`/sub xxx*xx` 返回格式错误。

---

### SEC-4：webhook 429 未读 `Retry-After`、4xx 反复重试

**位置**：[src/fx/output/notify/webhook.py:29-40](src/fx/output/notify/webhook.py:29)。

**修复**：

```python
async def _post_with_retry(...):
    for attempt in range(3):
        r = await client.post(...)
        if r.status_code == 429:
            await asyncio.sleep(float(r.headers.get('Retry-After', 5)))
            continue
        if 400 <= r.status_code < 500 and r.status_code != 429:
            return False   # 永久错误不重试
        if r.is_success: return True
        await asyncio.sleep(min(2 ** attempt, 30))
    return False
```

**验证**：mock 服务先返 429（Retry-After:2）再返 200，断言重试间隔 ~2s 而非 ~3s 固定退避。

---

### SEC-5：dashboard 部分 backend 字段未 escape

**位置**：[src/fx/output/web/dashboard.py:1196,1264-1289,1318-1321](src/fx/output/web/dashboard.py:1196)。

**根因**：`dq-${it.status}`、period/symbol state 名、`main_tf`、`state_version` 等直接拼 HTML；目前后端是 enum/白名单 OK，但风格脆弱。

**修复**：建一个 `escAttr(s)` + `escHtml(s)`，对**所有**进入 HTML 的 backend 字段统一 escape，例外明确注释。

**验证**：往 watchlist 表手工塞含 `"><script>alert(1)</script>` 的 status，断言渲染后无脚本执行。

---

## Phase 6 ── 失败模式与可观测

### RES-1：universe fallback 永久卡旧宇宙

**位置**：[src/fx/scanner/batch.py:36,65-72](src/fx/scanner/batch.py:36)。

**修复**：

1. `_universe_cache` 从模块级 dict 改为存 SQLite 表 `universe_cache(exch, symbols_json, fetched_at_ms)`，跨重启可用。
2. fallback 时写 `system_event('universe_fallback', extra={age_ms})`，dashboard 顶端显示 ⚠️。
3. fallback universe 超过 TTL（默认 24h）时直接抛错，宁可整轮失败。

**验证**：断网跑 5 分钟，dashboard 顶端出现「universe stale 5m」黄灯。

---

### RES-2：webhook 失败积压 alert_log 爆炸

**位置**：dispatch 路径。

**修复**：连续 N 条失败时 break + `system_event('notifier_unhealthy')`，下一轮 cron 启动前自检。

**验证**：DNS 故障注入，断言 `alert_log` 失败行 ≤ N 条而非全部 200 条。

---

### RES-3：时钟倒退让冷却 / 静音 / 心跳全失效

**位置**：[src/fx/notify/discord.py:290](src/fx/notify/discord.py:290) 等。

**修复**：所有「下次能做的时间」比较加护栏：

```python
if last_sent_ms > now_ms:
    log.warning("clock skew: last_sent_ms > now_ms; treating as expired")
    last_sent_ms = 0   # 强制视为过期
```

**验证**：把 `time.time` mock 成倒退 1 小时，断言 alert 仍能发出。

---

### RES-4：`backup_to` 无 integrity_check + retention 编排缺失

**位置**：[src/fx/output/store.py:612-627](src/fx/output/store.py:612)、[src/fx/main.py](src/fx/main.py) 备份/清理子命令。

**修复**：

```python
def backup_to(self, dst: Path):
    other = sqlite3.connect(dst)
    try:
        with self._lock:
            self._conn.backup(other)
        cur = other.execute("PRAGMA integrity_check")
        if cur.fetchone()[0] != "ok":
            raise RuntimeError("backup integrity_check failed")
    except Exception:
        dst.unlink(missing_ok=True)
        raise
    finally:
        other.close()
```

并加 `fx db backup-and-retain` 编排命令：先 backup 验证通过、再跑 retention。

**验证**：手工损坏 dst，断言 backup 返回错误并删除半成品。

---

### RES-5：alert webhook 5xx 视为失败但实际可能送达 ⇒ 加 idempotency

参见 TXN-2 解法。

---

### RES-6：`settings.yaml` 解析失败直接 die

**修复**：CLI 入口前置一个 `fx config check` 子命令；启动时解析失败给出明确的 schema 错误位置而非 traceback。

**验证**：故意写错 yaml 跑 `fx serve`，错误信息指向具体行/字段。

---

## Phase 7 ── 契约、业务、清理

### DRIFT-1：`STATE_RULE_VERSION` 与 `thresholds.py` 完全解耦

**位置**：[src/fx/states/types.py:14](src/fx/states/types.py:14)。

**根因**：字面常量 `"state_v1.0.0"`；改任一阈值不会自动 bump，`validation_summary` 把两套规则的 hit_rate 混算。

**修复**：

```python
import hashlib, json
from . import thresholds
def _compute_state_version() -> str:
    payload = {k: getattr(thresholds, k) for k in dir(thresholds) if k.isupper()}
    h = hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:8]
    return f"state_v{h}"
STATE_RULE_VERSION = _compute_state_version()
```

`outcome.py` 中 `OUTCOME_RULE_VERSION` 同理对 `UP_REVERSAL_MAX_DOWN_PCT` 等做 hash。

**验证**：改 `AMP_RANK_PANIC=85→90`，重启后 `STATE_RULE_VERSION` 自动变；`validation_summary` 不再混算。

---

### DRIFT-2：`/api/state/validation` 丢掉 `outcome_version`（路径名修正）

**位置**：[src/fx/output/web/app.py:108](src/fx/output/web/app.py:108)。

**修复**：

```python
@app.get("/api/validation")
def validation_summary(state_version: str | None = None,
                       outcome_version: str | None = None):
    return svc.get_validation_summary(state_version, outcome_version, ...)
```

dashboard 前端加 outcome_version 选择器。

**验证**：传入 outcome_version 后命中率拆分正确。

---

### DRIFT-3：metrics 在 `/api/scan/latest` vs `/api/symbol-detail` 字段分歧

**修复**：抽 `metric_to_snapshot_row(m: SymbolMetrics) -> dict` 公共函数；两条路径都从它派生，确保字段同源。

---

### DRIFT-4：必备字段清单在 composite/quality 重复硬编码

**位置**：[src/fx/states/composite.py](src/fx/states/composite.py)、[src/fx/states/quality.py:21](src/fx/states/quality.py:21)。

**修复**：在 `states/__init__.py` 公开 `REQUIRED_RANK_FIELDS`，两处 import。

---

### DRIFT-5：alert_type 字串三处副本

**位置**：[src/fx/notify/discord.py:33-37](src/fx/notify/discord.py:33)、`discord_commands.py:131-135`、`discord_interactions.py:369-371`。

**修复**：单一真实源放 `notify/discord.py`，其余 import。

---

### DRIFT-6：`Settings.timeframes` 与 `percentile_window` 键集合无校验

**修复**：

```python
@model_validator(mode='after')
def _check_keys(self):
    extra = set(self.percentile_window) - set(self.timeframes)
    if extra:
        raise ValueError(f"percentile_window has unused keys: {extra}")
    return self
```

---

### BIZ-1：reversal 阈值固定 ±2% 对所有币

**位置**：[src/fx/states/outcome.py:36](src/fx/states/outcome.py:36)。

**修复**：

```python
UP_REVERSAL_DRAW_K = 0.5   # k × atr_pct_1d 作为 drawdown 阈值
is_up_reversal = (r24h < 0) and (mx_dn <= -UP_REVERSAL_DRAW_K * atr_pct_1d)
```

并按 vol bucket 分组统计 hit_rate。

---

### BIZ-2：`_is_chaos` 漏掉 QUIET_MOVE/MIXED_MOVE 场景

**位置**：[src/fx/states/composite.py:78](src/fx/states/composite.py:78)。

**修复**：增加分支「两个 TF 都是 MIXED_MOVE + 都 EXTREME_VOL」也判 CHAOS。

---

### BIZ-3：`is_up_reversal` 把「冲高回落但收正」判为未反转

**位置**：[src/fx/states/outcome.py:108](src/fx/states/outcome.py:108)。

**修复**：用 max_up 出现时刻 + close 相对 max_up 的回撤比例。

---

### BIZ-4：`is_up_continuation` 用 `r4h > 0` 二值化灌水 hit_rate

**位置**：[src/fx/states/outcome.py:114](src/fx/states/outcome.py:114)。

**修复**：`r4h > k * atr_pct_4h`，k 默认 0.3。

---

### BIZ-5：scores 上限不可解释 + 多 score 重复加分

**位置**：[src/fx/states/scores.py](src/fx/states/scores.py)。

**修复**：每个 score 函数 docstring 标注上限；规范到 0-100；同一信号最多在一个 score 中加权（funding crowded 集中到 exhaustion_score）。

---

### BIZ-6：funding 在过滤规则里未当 gating

**位置**：scores.py + composite.py。

**修复**：UP/DOWN_EXHAUSTION 增加硬条件「funding crowded」或拉高 funding 在 exhaustion_score 中的权重（10→25）。

---

### BIZ-7：分类器无遲滯（hysteresis）

**位置**：composite.py 最终归类。

**修复**：进入 / 退出阈值不同（如进 ≥70、出 < 60）；或要求 N 根连续确认。

---

### ~~BIZ-8：4h vol 分类的 bw_rank 形同虚设~~ ❌ 不成立

**复核**：[engine.py:74](src/fx/indicators/engine.py:74) 对每个 tf 都计算 `bw_rank`（用 `derived_percentile_window`，名字误导审查员），4h 的 vol 分类是有 BW 信号参与的。整条作废。

---

### CLEAN-1：死代码与漂移

- 删 [src/fx/output/notify/base.py:42](src/fx/output/notify/base.py:42) `dispatch_alerts()`
- 删 [src/fx/scanner/scheduler.py:26](src/fx/scanner/scheduler.py:26) `timeframe_cron`
- 删 `pyproject.toml` 中 `sqlmodel`
- 删 `config/settings.yaml` 中 `"8h": 168`
- 删 [src/fx/config.py:26](src/fx/config.py:26) `UniverseCfg.refresh_minutes`
- 删 [src/fx/scanner/realtime.py:138](src/fx/scanner/realtime.py:138) 未被传入的 `price_cache` 参数
- 修 `_universe_cache` 模块级 dict ⇒ ScanService 实例属性
- ~~修 `subscription` 表 remove 时未 normalize 大小写~~ ✅ 已修

---

### CLEAN-2：README / .env.example / 测试数 漂移

- README 「过滤规则」章节重写，与 `thresholds.py` 当前数值对齐（或新增独立 `docs/rules.md`）
- README 「35 个测试」改为实际数
- 删 README 对 `config/rules.json` 的引用（已不存在）
- `.env.example`：把 `DINGTALK_WEBHOOK` 改为 `DINGTALK_WEBHOOK_URL`；补 `DISCORD_WEBHOOK_URL`、`FX_API_KEY`、`FX_HOST`、`FX_PORT`、`FX_DASHBOARD_URL`、`FX_ALERT_COOLDOWN_MIN`、`FX_ALERT_TOP_N`；删未用的 `BINANCE_API_KEY`/`SECRET`
- `.gitignore`：补 `backups/`、`fx.db`

---

### CLEAN-3：测试硬戳 `_lock`/`_conn`

**位置**：`tests/test_data_quality.py:60-71`、`tests/test_discord_alerts.py::_seed`。

**修复**：改用公共 `Store.save_snapshots()` 接口；schema 演进时测试与实际路径同步失败。

---

### CLEAN-4：补强缺失的单测

- `src/fx/states/scores.py` 每个 score 函数 parametrize 覆盖阈值分支
- `src/fx/scanner/scheduler.py::register_*_job` 用 fake scheduler 验证 `add_job` 调用与 `misfire_grace_time` 配置
- `src/fx/output/web/app.py` 鉴权失败路径
- `src/fx/notify/discord.py::AlertRouter` 在 webhook 429/5xx 下的重试与冷却行为
- DATA-1/DATA-2/DATA-3 新增对应单测（已在每条 verify 中列出）

---

## 部署 checklist（Phase 2+3 完成后）

- [ ] `pragma journal_mode` 在生产 DB 上确认是 `wal`
- [ ] 生产 `.env` 设置了 `FX_API_KEY` 和 `DISCORD_ADMIN_IDS`
- [ ] `STATE_RULE_VERSION` 在部署前后是否变化（变化即规则改动，统计应分桶）
- [ ] 备份脚本验证：能从 backup 恢复出可读 DB
- [ ] 监控：`system_event` 表 severity=critical 的告警接到值班通道

---

## 单点失败风险（修完上述后仍存在的）

1. **单进程**：scheduler / WS / web 同进程，任一 panic 整体下线。需 Phase 8 拆 worker（不在本文档范围）。
2. **单 SQLite**：写入吞吐有上限，~200 sym × 4 tf × 1 row/m 仍 OK，但若扩到 1000 sym 需迁移 PostgreSQL。
3. **ccxt 公共 API**：限频上限是交易所给的，没有商业 key 时无法升级。

---

## 修复优先级总结

| 优先级 | 编号 | 一句话理由 |
|--------|------|------------|
| 🔴 必修（用户判定优先） | **TXN-1, TXN-6, DRIFT-1, DRIFT-2, BIZ-1, BIZ-3, BIZ-4, PERF-6** | 一致性 / 版本统计 / 策略可信度 — 直接影响生产可信度 |
| 🟡 高 | ~~DATA-1~~ ✅ 已修、~~DATA-2~~ ⚠️ 不修（语义澄清）、DATA-5, DATA-6, TXN-3, TXN-4, TXN-5, SEC-1, SEC-3, RES-1, RES-2 | 正确性、安全、可观测 |
| 🟢 中 / 可选 | PERF-1/2 ⚠️、ASYNC-3 ⚠️、ASYNC-4 ⚠️、其余 PERF/ASYNC/RES/CLEAN | 量级未达紧急，或同进程已 mitigation |
| ❌ 作废 | BIZ-8 | bw_rank 实际对每个 tf 都算 |
