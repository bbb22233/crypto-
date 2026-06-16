# 代码审查修复文档

日期：2026-06-16

本文档对应本轮代码审查发现的问题。优先级按实际影响排序：

- P1：会污染核心市场状态或历史数据，优先修。
- P2：会造成覆盖缺失、统计偏差或多交易所语义错误。
- P3：用户操作或文档体验问题，可跟随修复。

验证方式：每轮修复后运行 `.venv/bin/python -m pytest -q`；最终结果以本轮收尾记录为准。

---

## 修复总览

| 编号 | 优先级 | 问题 | 主要文件 | 状态 |
| --- | --- | --- | --- | --- |
| F1 | P1 | `NaN` 指标未被识别为资料不足 | `src/fx/states/composite.py`, `src/fx/states/quality.py`, `src/fx/ops/data_quality.py` | 已修 |
| F2 | P2 | 多交易所扫描未使用 providers dict 的 exchange key | `src/fx/scanner/batch.py` | 已修 |
| F3 | P2 | 杠杆代币过滤误杀合法币种，如 `JUP` | `src/fx/data/universe.py` | 已修 |
| F4 | P2/P3 | System 页推送统计低估实际发送次数 | `src/fx/output/store.py`, `src/fx/notify/discord.py` | 已修 |
| F5 | P3 | 订阅新增/删除大小写正则化不一致 | `src/fx/output/store.py` | 已修 |
| F6 | P3 | README 与现有系统不一致 | `README.md` | 已修 |

---

## F1：`NaN` 指标未被识别为资料不足

### 影响

指标层在历史 K 线不足、rolling window 不够、布林带退化等场景会产生 `NaN`。当前分类器只把 `None` 当成缺失，导致 `NaN` 穿透到状态分类。

可重现现象：

- rank / MAD 字段为 `NaN`。
- `classify_composite_state()` 仍返回 `NORMAL_ROTATION`。
- `insufficient_reasons=[]`。
- snapshot、boards、outcome 统计被污染。

### 根因

`src/fx/states/composite.py` 的 `_insufficient_reasons()` 只检查：

```python
if v is None:
    reasons.append(...)
```

但 `engine.compute()` 和相关指标函数会返回 `float("nan")`。

同类缺口也存在于：

- `src/fx/states/quality.py`
- `src/fx/ops/data_quality.py`

### 修复方案

新增一个小 helper，统一判断必需数值是否可用：

```python
import math

def _is_missing_number(value) -> bool:
    if value is None:
        return True
    if isinstance(value, float):
        return not math.isfinite(value)
    return False
```

应用位置：

- `composite._insufficient_reasons()`
- `quality._missing_rank_fields()`
- `quality._funding_missing()`，资金费率 `NaN` 也应视为 missing
- `ops.data_quality._has_rank_missing()`
- `ops.data_quality.check_funding_missing()`

### 测试

新增 regression tests：

- `classify_composite_state()` 遇到 `NaN` rank/MAD 时返回 `INSUFFICIENT_DATA`。
- `classify_symbol_quality()` 遇到 `NaN` rank 时返回 `WARMING_UP` 或 `RANK_INCOMPLETE`。
- `check_rank_missing()` 能统计 `NaN` rank。
- `check_funding_missing()` 能统计 `NaN` funding。

---

## F2：多交易所扫描未使用 providers dict 的 exchange key

### 影响

`run_multi_scan({"okx": provider, "bybit": provider})` 按文档应输出：

```text
okx:BTC/USDT:USDT
bybit:BTC/USDT:USDT
```

但如果 provider 本身没有 `exchange_id` 属性，当前 `_build_metrics()` 会把 `exchange=None` 传给 `engine.compute()`，最终两个交易所同名币撞成裸 symbol，后者覆盖前者。

### 根因

`src/fx/scanner/batch.py` 中 `_build_metrics()` 使用：

```python
exchange = getattr(provider, "exchange_id", None)
```

而 `run_multi_scan()` 的 `_per_exchange(ex_id, provider)` 没把 `ex_id` 传进去。

### 修复方案

让 `_build_metrics()` 接受显式 exchange id：

```python
async def _build_metrics(..., exchange_id: Optional[str] = None):
    exchange = exchange_id or getattr(provider, "exchange_id", None)
```

然后：

- `run_scan()` 保持旧行为。
- `run_multi_scan()` 调用 `_collect_metrics(..., exchange_id=ex_id)`。
- `_collect_metrics()` 内部继续用这个 exchange id 写 `_universe_cache` key。

### 测试

新增测试覆盖：

- provider 没有 `exchange_id` 属性时，`run_multi_scan()` 仍使用 dict key namespace。
- 同一 symbol 在两所同时出现时不会覆盖。

---

## F3：杠杆代币过滤误杀合法币种

### 影响

`JUP/USDT:USDT` 会被误判为杠杆代币，因为 base `JUP` 以 `UP` 结尾。类似合法币种会永远不进 universe。

### 根因

`src/fx/data/universe.py`：

```python
_LEVERAGED = re.compile(r"(UP|DOWN|BULL|BEAR)$")
```

这个规则对 base 名称做结尾匹配，过于宽泛。

### 修复方案

保守做法：

- 对 swap 市场不启用这类 spot 杠杆 token 后缀过滤，或
- 使用明确 token 形态白名单/黑名单，而不是单纯 suffix。

建议先改为更窄的规则，只过滤明显杠杆 token：

```python
_LEVERAGED = re.compile(r"(\d+[LS]|BULL|BEAR|UP|DOWN)$")
```

但这仍可能误杀尾缀为 `UP` 的币。更安全方案是维护明确列表或基于交易所 market metadata 判断。

本项目当前目标是 USDT swap，建议：

- `market_type == "spot"` 时才启用 `UP/DOWN/BULL/BEAR` 后缀过滤。
- swap 只保留 metadata 或明确黑名单过滤。

### 测试

新增测试：

- `JUP/USDT:USDT` 在 swap universe 中不被剔除。
- 现货杠杆 token 如 `BTCUP/USDT` 仍可被剔除。

---

## F4：System 页推送统计低估实际发送次数

### 影响

System 页的「今日推送」和「最近推送」使用 `alert_send_log`，但这张表是 cooldown 状态表，主键为 `(symbol, alert_type)`，发送新消息时会 UPSERT 覆盖旧时间。

同一个 symbol/alert_type 冷却后再次发送：

- 实际发了 2 次。
- `alert_send_count_since()` 只计 1 次。
- `recent_alert_sends()` 只显示最后一次。

### 根因

`src/fx/output/store.py`：

```python
alert_mark_sent()  # UPSERT 到 alert_send_log
recent_alert_sends()
alert_send_count_since()
```

但 append-only 历史实际写在 `alert_log`：

```python
alert_log_write(..., status="sent")
```

### 修复方案

保留 `alert_send_log` 作为 cooldown state，不再拿它当历史统计。

新增或修改：

```python
def recent_alert_sends(self, limit=20):
    SELECT symbol, alert_type, created_at AS sent_at_ms
    FROM alert_log
    WHERE status='sent'
    ORDER BY created_at DESC
    LIMIT ?

def alert_send_count_since(self, since_ms):
    SELECT COUNT(*)
    FROM alert_log
    WHERE status='sent' AND created_at >= ?
```

注意：`alert_log.created_at` 是毫秒；保持 API 字段名 `sent_at_ms`，避免前端改动。

### 测试

新增测试：

- 同一 `(symbol, alert_type)` 连续两次 sent 后，今日 count 为 2。
- 最近推送显示两条 append-only 记录。
- cooldown 仍读取 `alert_send_log` 的最后发送时间。

---

## F5：订阅新增/删除大小写正则化不一致

### 影响

用户订阅小写 symbol：

```text
/sub btc/usdt:usdt
```

存储时会变成 `BTC/USDT:USDT`。随后：

```text
/unsub btc/usdt:usdt
```

删除失败，因为删除路径没有做同样的正则化。

### 根因

`src/fx/output/store.py`：

```python
add_subscription()     # target.upper() ...
remove_subscription()  # raw target
```

### 修复方案

抽出统一 helper：

```python
def _normalize_subscription_target(target: str) -> str:
    return target.upper() if "/" in target or target.isupper() else target
```

应用到：

- `add_subscription()`
- `remove_subscription()`

可选：`subscribe()` 层也可提前正则化，但 Store 层必须自洽。

### 测试

新增测试：

- add lower-case symbol 后，用 lower-case 删除成功。
- add upper-case symbol 后，用 upper-case 删除成功。
- 非 symbol target 如 `top` 行为保持不变。

---

## F6：README 与现有系统不一致

### 影响

README 仍描述旧系统，容易误导运行和维护：

- 写「35 个测试」，实际当前是 240 个测试。
- 写 `config/rules.json`，但旧规则引擎已移除。
- 写 `/rules /setrule` slash commands，当前 bot 已换成 boards/watchlist/validation/system 等命令。
- 写 Telegram/钉钉/Discord 订阅告警分发，但当前主要 alert router 是 Discord webhook，旧订阅告警路径已移除。

### 修复方案

更新 README：

- 改为当前状态机 / boards / watchlist / outcome validation / data quality 架构。
- 删除旧 `rules.json` 与旧规则命令。
- 更新测试数量描述，或改成不写死数量。
- CLI 列表补齐 `schedule`、`validate-outcomes`、`backup-db`、`retention-cleanup`、`discord-sync-commands`。

### 测试

文档修复无需单元测试，但建议补一个轻量 smoke check：

- README 不再包含 `config/rules.json`。
- README 不再包含 `/setrule`。

---

## 建议修复顺序

1. F1：先堵住 `NaN` 数据污染。
2. F2：修多交易所 key，避免历史数据覆盖。
3. F3：修 universe 误过滤，避免合法币缺席。
4. F4：修 System 统计口径。
5. F5：修订阅删除体验。
6. F6：最后更新 README。

每完成一个编号，建议跑：

```bash
.venv/bin/python -m pytest -q
```

---

## 已确认不用的观察项

`src/fx/notify/discord_interactions.py` 有 HTTP interaction handler，但当前项目已确认只使用 discord.py Gateway bot。因此不挂 HTTP Interactions 路由，`.env.example` 也不配置 `DISCORD_PUBLIC_KEY`。

---

## 第二轮全面审核修复记录

| ID | 严重度 | 问题 | 修复状态 |
| --- | --- | --- | --- |
| F7 | P2 | Discord `note:<symbol>` 按钮解析会把 `okx:AERO/USDT:USDT` 截成 `okx` | 已修 |
| F8 | P2 | Discord watchlist 状态更新会覆盖人工 `note` / `tags` | 已修 |
| F9 | P2 | `state_outcome` 以 `snapshot_id` 唯一，无法按新 `outcome_version` 重跑同一历史 snapshot | 已修 |
| F10 | P3 | Bybit symbol 在 Discord / dashboard 中未短名显示 | 已修 |

### 已完成修复

- `note:` custom_id 改为只切第一个冒号，保留完整交易所前缀 symbol。
- Discord `/watch`、`/ignore`、watchlist 按钮、modal 备注保存都会保留已有 tags；状态更新不再吞掉人工备注。
- `state_outcome` 唯一键改为 `(snapshot_id, outcome_version)`，并加入旧库迁移：旧的 `snapshot_id UNIQUE` 表会自动重建为版本化唯一键。
- `validate_pending()` 查询 pending snapshot 时按当前 `outcome_version` 判断，旧版本已回填不再阻止新版本重跑。
- `_short_sym()` 补齐 `bybit:` 前缀处理，dashboard JS 同步更新。

### 回归测试

新增覆盖：

- Discord 备注按钮保留完整 `okx:...` symbol。
- Discord 状态更新保留已有 `note` / `tags`。
- Modal 保存备注时保留已有 tags。
- 同一 snapshot 可写入多个 outcome version，重复同版本仍幂等。
- 旧 SQLite schema 迁移后可写入多个 outcome version。
- Dashboard / Discord Bybit 短名显示。

---

## 性能与数据库优化记录

| ID | 类型 | 优化点 | 修复状态 |
| --- | --- | --- | --- |
| P1 | SQLite | 启用 WAL、`synchronous=NORMAL`、30s `busy_timeout`、外键检查 | 已完成 |
| P2 | 写入性能 | `symbol_data_quality` 支持批量 upsert，扫描后只提交一次 | 已完成 |
| P3 | 写入性能 | outcome backfill 支持批量插入，失败时降级单笔隔离坏记录 | 已完成 |
| P4 | 运维 | `fx schedule` 自动注册每日 retention cleanup，防止历史表无限增长 | 已完成 |

### 新增测试

- 文件型 SQLite Store 默认使用 WAL / busy timeout / foreign keys。
- 批量 data quality upsert 保留 `first_seen_at`。
- 批量 outcome 写入对重复 `(snapshot_id, outcome_version)` 仍幂等。
- Scheduler 注册 `scan` / `validate` / `retention` 三个 job，且时间错开。

---

## 生产化收尾记录

| ID | 类型 | 优化点 | 修复状态 |
| --- | --- | --- | --- |
| R1 | 配置 | 补齐 `.env.example`，覆盖 Web、服务写操作 API key、告警、Discord Gateway bot 与可选通知渠道；交易所行情只使用公开 market-data API，不配置私有交易所 key | 已完成 |
| R2 | 可观测性 | 新增 `GET /healthz` 与 `GET /readyz`，区分进程存活与服务是否已有可用扫描数据 | 已完成 |
| R3 | 生命周期 | `ScanService.close()` 统一关闭 provider、notifier、alert router 与 SQLite store，FastAPI shutdown 自动调用 | 已完成 |
| R4 | 可观测性 | `/readyz` 只阻塞 DB、系统、最新扫描与数据新鲜度；rank/insufficient 等数据质量问题作为 degraded 诊断返回 | 已完成 |
| R5 | 稳定性 | `true_range()` 对空 K 线返回空序列，避免真实交易所少数 symbol 无数据时出现 pandas `iloc` 边界错误 | 已完成 |

### 新增测试

- `.env.example` 包含当前运行所需环境变量，且不包含已放弃的 HTTP Interactions `DISCORD_PUBLIC_KEY`。
- `.env.example` 不要求 Binance / OKX / Bybit 私有 API key，避免误导部署者配置交易所凭证。
- `/healthz` 固定返回 200。
- `/readyz` 在首次扫描前返回 503，有新鲜 scan_result 与 snapshot 后返回 200。
- `/readyz` 在数据新鲜但存在 rank / insufficient 警告时仍返回 200，并把 `data_quality.blocking=false` 暴露给监控。
- `ScanService.close()` 可重复调用，并会关闭 provider / notifier / alert router / store。
- 空 K 线输入下 `true_range()` 返回空序列，不再触发 `iloc` 边界错误。

### 最终验证

- `.venv/bin/python -m pytest -q`：`272 passed, 1 warning`。
- `.venv/bin/python -m compileall -q src tests`：通过。
