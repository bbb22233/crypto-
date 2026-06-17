# 加密扫盘器修复文档

本文档对应前期审计发现的 23 项问题（C1–C2、H1–H7、M1–M7、L1–L7）+ 4 项测试盲区（T1–T4）。每项给出：定位、根因、修复方案（含代码片段）、验证方式、影响范围。

---

## 修复分期建议

按依赖与风险排序，建议分 4 个 PR 推进。Phase 1 不上线则其余修复都建立在错误信号之上。

| Phase | 范围 | 编号 | 主题 |
|-------|------|------|------|
| 1 | 数据正确性（最高优先） | C1, C2, M3, H4, M2 | 信号不再随未收线 K 漂移 |
| 2 | 稳定性与速率 | H1, H2, H3, H5, M1, L1, L4 | 整轮不被单点拖垮、不滥用 weight |
| 3 | 安全与对外暴露 | H6, H7, M6, M7, M5 | API/规则改写需鉴权 |
| 4 | 清理与轻量优化 | M4, L2, L3, L5, L6, L7 | 资源、死代码、文档 |

每 Phase 完成后跑一轮 `pytest` + 一次真实 `fx run-scan` 验证。Phase 1 之后建议新增 T1–T4 对应的测试（见末段）。

---

## Phase 1 ── 数据正确性

### C1 / C2 / M3：未收线 K 污染所有 rank 类指标

**位置**：[src/fx/indicators/engine.py:23-57](src/fx/indicators/engine.py:23)，配合 [src/fx/data/binance.py:34-43](src/fx/data/binance.py:34) 的 `override_unclosed`。

**根因**：
- `fetch_ohlcv` 末根是未收线 K。
- `override_unclosed` 用现价覆盖 close、修正 high/low，但 amplitude 仍是「截至当前的部分振幅」。
- `_period_metrics` 同时对 amplitude、ATR、bandwidth 调 `percentile_rank`，把这根「部分 bar」放进序列尾，跟历史完整 bar 比排名。
- 排程在收线后 10 秒触发（[scheduler.py:12](src/fx/scanner/scheduler.py:12)），未收线 K 此时只有 10 秒数据，振幅 ≈ 0 → rank 系统性 ≈ 0。
- 直接后果：分类分数（`atr_pct_rank@4h + amp_pct_rank@4h` 的 mean）被腰斩；squeeze 清单的 `remaining_energy > 0.5 × atr_pct` 在 1d 收线触发时永远不成立。

**修复方案**：把指标分成两类——

| 类别 | 例子 | 取值依据 |
|------|------|----------|
| 现价快照型 | `pctB`、`mad21_pct`、`mad72_pct` | 用未收线 K 的覆盖 close（合理，描述「当前价位」） |
| 已完成 bar 统计型 | `amp_pct_rank`、`atr_pct_rank`、`bandwidth_pct_rank`、`amplitude_pct`、`atr_pct` 的 rank 参与值 | 必须基于最近**已收线**的 bar |
| 进行中度量型 | `remaining_energy_pct` | 仍用未收线 K（这是它的设计目的）|

实施步骤（仅改 `engine.py`，不动外部接口）：

```python
# src/fx/indicators/engine.py
from .timeframe import elapsed_fraction, timeframe_seconds


def _last_bar_is_closed(df: pd.DataFrame, tf: str, now: datetime) -> bool:
    """末根 K 是否已收线（开盘时刻 + 周期 ≤ now）。"""
    last_open = df.index[-1].to_pydatetime()
    if last_open.tzinfo is None:
        last_open = last_open.replace(tzinfo=timezone.utc)
    return (now - last_open).total_seconds() >= timeframe_seconds(tf)


def _period_metrics(tf: str, df: pd.DataFrame, settings: Settings,
                    now: datetime) -> PeriodMetrics:
    high, low, close, open_ = df["high"], df["low"], df["close"], df["open"]
    n = settings.percentile_window.get(tf)

    # ---- 统计型：用已收线序列做 rank ----
    df_closed = df if _last_bar_is_closed(df, tf, now) else df.iloc[:-1]
    h_c, l_c, c_c = df_closed["high"], df_closed["low"], df_closed["close"]

    amp_closed = ohlc.amplitude_pct(h_c, l_c, c_c)
    atrp_closed = ohlc.atr_pct(h_c, l_c, c_c, settings.atr_period)
    upper_c, middle_c, lower_c = bollinger.bollinger(
        c_c, settings.bollinger.period, settings.bollinger.std_mult)
    bw_closed = bollinger.bandwidth_pct(upper_c, middle_c, lower_c)

    # ---- 现价快照型：用完整 df（含未收线 K，已被覆盖）----
    upper, middle, lower = bollinger.bollinger(
        close, settings.bollinger.period, settings.bollinger.std_mult)
    pctb_now = float(bollinger.pct_b(close, upper, lower).iloc[-1])
    bw_now = float(bollinger.bandwidth_pct(upper, middle, lower).iloc[-1])

    # ---- 进行中度量型：剩余动能用当前 bar ----
    amp_running = ohlc.amplitude_pct(high, low, close)
    amp_now = float(amp_running.iloc[-1]) if not np.isnan(amp_running.iloc[-1]) else 0.0
    atr_now = float(atrp_closed.iloc[-1])  # ATR 用已收线计算后挪用即可
    elapsed = elapsed_fraction(df.index[-1].to_pydatetime(), tf, now)
    rem = ohlc.remaining_energy_pct(atr_now, amp_now, elapsed)

    bw_rank = None
    if tf == "1d":
        bw_rank = percentile_rank(bw_closed.to_numpy(), settings.derived_percentile_window)

    return PeriodMetrics(
        timeframe=tf,
        open=float(open_.iloc[-1]),
        high=float(high.iloc[-1]),
        low=float(low.iloc[-1]),
        close=float(close.iloc[-1]),       # 现价覆盖后的快照
        amplitude_pct=amp_now,             # 当前 bar 进行中振幅（展示用）
        atr_pct=atr_now,
        remaining_energy_pct=rem,
        amp_pct_rank=percentile_rank(amp_closed.to_numpy(), n),   # 已收线 rank
        atr_pct_rank=percentile_rank(atrp_closed.to_numpy(), n),  # 已收线 rank
        pctB=pctb_now,                     # 现价快照
        bandwidth_pct=bw_now,              # 现价快照
        bandwidth_pct_rank=bw_rank,        # 已收线 rank
    )
```

`daily_mad_series` 也要切到已收线（[engine.py:79-81](src/fx/indicators/engine.py:79)）：

```python
daily = frames.get("1d")
if daily is not None and len(daily):
    price = float(daily["close"].iloc[-1])
    daily_closed = daily if _last_bar_is_closed(daily, "1d", now) else daily.iloc[:-1]
    m.mad21_pct, m.mad72_pct = mad.daily_mad(
        daily_closed["close"], price, settings.mad.ma_short, settings.mad.ma_long)
    mad21_series = mad.daily_mad_series(daily_closed["close"], settings.mad.ma_short)
    m.mad21_pct_rank = percentile_rank(
        mad21_series.to_numpy(), settings.derived_percentile_window)
```

**验证**：
1. 新增 [test_indicators.py](tests/test_indicators.py) 测试：构造一段历史 + 一根开盘 10 秒的未收线 K，断言 `amp_pct_rank` 不为 0、不为 100，且与「丢掉末根重算」一致。
2. 真实环境：`fx run-scan` 在 00:00:10 与 00:30:00 两个时刻分别跑，比较 squeeze 命中数应稳定（之前 00:00:10 永远空）。

**影响范围**：纯指标计算改动，不影响数据契约、规则配置、存储格式。所有现有规则文件无需改动。

**Migration note**：旧的 `override_unclosed` 仍保留（用于 close 字段的快照），但其在数据层的语义更明确：它服务于「现价快照」而非「rank 输入」。

---

### H4：pctB 在带宽 ≈ 0 时产生 ±inf

**位置**：[src/fx/indicators/bollinger.py:23-26](src/fx/indicators/bollinger.py:23)、校验侧 [src/fx/rules/evaluator.py:25-26](src/fx/rules/evaluator.py:25)。

**根因**：`(close - lower) / (upper - lower)` 在 `upper == lower` 时为 `inf`；`_is_valid` 只检 None/NaN，不挡 inf；`inf > 0.9` 为 True 即假命中。

**修复方案**：源头 + 校验侧双重防御。

```python
# src/fx/indicators/bollinger.py
def pct_b(close: pd.Series, upper: pd.Series, lower: pd.Series) -> pd.Series:
    width = upper - lower
    # 带宽极小（< close 的 1e-9）时返回 NaN，避免数值放大成 inf
    result = (close - lower) / width
    return result.where(width.abs() > close.abs() * 1e-9, other=np.nan)
```

```python
# src/fx/rules/evaluator.py
def _is_valid(x: Optional[float]) -> bool:
    if x is None:
        return False
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return False
    return True
```

**验证**：新增 test 构造 `close = upper = lower = 100`，断言 `pct_b` 返回 NaN；`evaluate_condition(metric=inf, op=">", value=0.9)` 返回 False。

**影响范围**：极低波动幣会从规则评估中被剔除（之前可能假阳性进 top），是想要的行为。

---

### M2：realtime seed anchor 取未收线 K 的覆盖 close

**位置**：[src/fx/scanner/realtime.py:85-95](src/fx/scanner/realtime.py:85)。

**根因**：`seed_from_summary` 把当前 timeframe 的 `close`（已被现价覆盖）当作 `prev_close` 喂给 monitor。下一轮扫描 close 变化 → LiveBar 的 anchor 跳变 → 已累积的振幅分母被改写 → 异动阈值忽紧忽松。

**修复方案**：在 engine 计算时额外暴露「上一根已收线 close」给 summary，realtime 用它而非当前 close。

实施：
- 在 `PeriodMetrics` 增加字段 `prev_close: float`（[models.py:14-30](src/fx/models.py:14)）。
- `_period_metrics` 里用 `df_closed["close"].iloc[-1]`（已收线序列的末值，即上一根 1d 真正收盘）填进去。如果末根本就已收线，则 `prev_close = close.iloc[-2]`。
- `realtime.seed_from_summary` 改读 `p.get("prev_close")`。

> **2026-06-17 语义澄清**（针对第二轮审查的 DATA-2 误报）：本字段实际是
> **realtime anchor** 语义，不是「相对当前 K 的上一根 close」。现行实现
> 两分支统一为「最近一根已收线 K 的 close」：
> - 未收线分支：`c_c.iloc[-1]` = `df["close"].iloc[-2]`（前一根已收线）
> - 已收线分支：`c_c.iloc[-1]` = `df["close"].iloc[-1]`（刚收线那根；
>   下一个 realtime bar 的 anchor）
>
> 本句话「末根已收线则 `iloc[-2]`」是早期撰写时的口误。正常 cron + ccxt +
> `override_unclosed` 路径下永远走未收线分支，已收线分支只在历史/测试
> 与「交易所未吐新 bar」场景出现，现行行为正确。**未来如需「相对当前 K
> 的上一根 close」语义，应新增独立字段（如 `previous_closed_close`），
> 不要覆盖现有 `prev_close`，避免破坏 realtime watch 的 anchor 行为。**

```python
# realtime.py
def seed_from_summary(self, summary: dict) -> None:
    for sym, snap in summary.get("metrics", {}).items():
        p = snap.get("periods", {}).get(self.timeframe)
        if not p:
            continue
        atrp = p.get("atr_pct")
        prev_close = p.get("prev_close")  # 真正的上一周期收盘
        if atrp is not None and prev_close:
            self.set_reference(sym, atrp, prev_close)
```

**验证**：扩充 [test_realtime.py](tests/test_realtime.py)：模拟两轮 seed，中间现价变化，断言 anchor 不变。

---

## Phase 2 ── 稳定性与速率

### H1：多 cron job 在同一时刻并行调用 rescan

**位置**：[src/fx/scanner/scheduler.py:44-56](src/fx/scanner/scheduler.py:44)。

**根因**：4 个 timeframe 各注册独立 cron job，dedup 用「cron 表达式完全相同」判定，但 `hour:"*"` 与 `hour:"0,4,8,12,16,20"` 是不同表达式，都在 00:00 触发；APScheduler 同时启动 4 个 `_job()`，4 份 rescan 并发跑、各自比对「上一轮」、推 4 份重复告警。

**修复方案**：合并为单个 cron + service 级别的锁。

```python
# src/fx/scanner/scheduler.py
def start_scheduler(service, settings, on_result=None):
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.cron import CronTrigger

    scheduler = AsyncIOScheduler(timezone="UTC")

    async def _job():
        # 每个整点触发一次；service 内部决定是否真的需要重算
        summary = await service.rescan()
        if on_result:
            await on_result(summary)

    # 单一小时触发；coalesce + max_instances=1 防重叠
    scheduler.add_job(_job, CronTrigger(minute=0, second=_CLOSE_DELAY_SEC, timezone="UTC"),
                      id="scan", max_instances=1, coalesce=True, misfire_grace_time=120)
    scheduler.start()
    return scheduler
```

`ScanService.rescan` 加锁防止 Web 端 `POST /api/rescan` 与定时任务交叠（也顺便修 M6）：

```python
# src/fx/service.py
class ScanService:
    def __init__(self, ...):
        ...
        self._rescan_lock = asyncio.Lock()

    async def rescan(self, symbols=None):
        async with self._rescan_lock:
            return await self._do_rescan(symbols)

    async def _do_rescan(self, symbols):
        # 原 rescan 主体
        ...
```

**验证**：[test_scheduler.py](tests/test_scheduler.py) 新增并发测试，10 个 task 同时 `await svc.rescan()`，断言 `_collect_metrics` 被调用次数等于实际并发轮数而非 N×T。

**Migration note**：旧调度配置（多个 job id `scan-1h`/`scan-4h` ...）会被替换为单一 `scan`。重启 scheduler 时 APScheduler 不会保留旧 job（in-memory 模式），无需 migration。

---

### H2：tenacity 重试条件过宽，4xx 也重试 4 次

**位置**：[src/fx/data/ratelimit.py:36-40](src/fx/data/ratelimit.py:36)。

**根因**：`retry_if_exception_type(Exception)` 把 `ccxt.BadSymbol`（币下架）、`ccxt.AuthenticationError`、HTTP 400 全部重试 4 次，指数退避到 16 秒。200 币里 5 个下架 → 浪费 150+ 秒、~60 次废请求，反复打无效端点接近触发 Binance IP ban。

**修复方案**：白名单重试类型，限定网络与限频错误。

```python
# src/fx/data/ratelimit.py
try:
    import ccxt
    from tenacity import (retry, retry_if_exception_type, stop_after_attempt,
                          wait_exponential)
    _RETRY_TYPES = (ccxt.NetworkError, ccxt.RateLimitExceeded, ccxt.ExchangeNotAvailable,
                    ccxt.RequestTimeout, asyncio.TimeoutError)
    _HAS_TENACITY = True
except Exception:
    _HAS_TENACITY = False


@staticmethod
async def _with_retry(coro_fn):
    @retry(stop=stop_after_attempt(3),
           wait=wait_exponential(multiplier=1, min=2, max=8),
           retry=retry_if_exception_type(_RETRY_TYPES),
           reraise=True)
    async def _call():
        return await coro_fn()
    return await _call()
```

如果 ccxt 没装（离线测试），保留无重试 fallback。

**验证**：构造一个抛 `ccxt.BadSymbol` 的 fake provider，断言 `RateLimiter.run` 不重试（仅 1 次调用）。

---

### H3：KlineCache 无 gap 检测，币种重新进入 universe 时拼接断层

**位置**：[src/fx/data/cache.py:22-36](src/fx/data/cache.py:22)。

**根因**：`refresh_bars=3` 与几小时前的缓存直接 `pd.concat`，中间 gap 被跳过。ATR（14 期 RMA）、布林（21 期 rolling）在断层处算出失真值，pandas 不会报错。

**修复方案**：刷新时检查 cached 末根与 fetch 首根的时间间隔；超过 1 个周期就视为有 gap，重新全量拉。

```python
# src/fx/data/cache.py
from ..indicators.timeframe import timeframe_seconds


class KlineCache:
    def __init__(self, refresh_bars: int = 3):
        self._refresh_bars = refresh_bars
        self._store: Dict[Tuple[str, str], pd.DataFrame] = {}

    async def get_window(self, provider, symbol, timeframe, required):
        key = (symbol, timeframe)
        cached = self._store.get(key)

        if cached is None or len(cached) < required:
            df = await provider.fetch_ohlcv(symbol, timeframe, required)
        else:
            recent = await provider.fetch_ohlcv(symbol, timeframe, self._refresh_bars)
            tf_sec = timeframe_seconds(timeframe)
            # cached 末根开盘 vs recent 首根开盘 的间隔
            gap = (recent.index[0] - cached.index[-1]).total_seconds()
            if gap > tf_sec * 1.5:
                # 中间有缺，全量重拉
                df = await provider.fetch_ohlcv(symbol, timeframe, required)
            else:
                df = pd.concat([cached, recent])
                df = df[~df.index.duplicated(keep="last")].sort_index()

        df = df.tail(required)
        self._store[key] = df
        return df
```

**验证**：测试模拟 cached 末根为 T、recent 首根为 T + 5×周期，断言 fetch_ohlcv 被以 `required` 长度调用而非 `refresh_bars`。

---

### H5：fetch_top_volume 失败阻断整轮

**位置**：[src/fx/scanner/batch.py:46-55](src/fx/scanner/batch.py:46)。

**根因**：`if symbols is None: symbols = await provider.fetch_top_volume(...)` 在 per-symbol try/except 之外。一次网络抖动或交易所维护 → 整所掉单，本轮无清单更新。

**修复方案**：缓存上一轮的 universe；fetch 失败时降级使用上次结果。

```python
# src/fx/scanner/batch.py
_universe_cache: Dict[str, List[str]] = {}  # 模块级 fallback（key = exchange_id）

async def _collect_metrics(provider, settings, cache, symbols, now):
    if symbols is None:
        eid = getattr(provider, "exchange_id", None) or "default"
        try:
            symbols = await provider.fetch_top_volume(settings.universe.top_n)
            _universe_cache[eid] = symbols
        except Exception as exc:
            fallback = _universe_cache.get(eid)
            if not fallback:
                log.error("fetch_top_volume 失败且无缓存可用 (%s): %s", eid, exc)
                return []
            log.warning("fetch_top_volume 失败 (%s)，沿用上轮 universe（%d 个）: %s",
                        eid, len(fallback), exc)
            symbols = fallback
    ...
```

**验证**：测试构造 provider 让 `fetch_top_volume` 首次成功、第二次抛错；断言第二轮返回上次的 symbols。

---

### M1：无 weight 计帐，冷启动可能超周期间隔

**位置**：[src/fx/data/ratelimit.py](src/fx/data/ratelimit.py)、[src/fx/scanner/batch.py:48](src/fx/scanner/batch.py:48)。

**根因**：当前只用 semaphore 限并发，不知道实际 weight 用量。冷启动 200 币 × (1 ticker + 4 klines + 1 funding) ≈ 1200 请求；按 Binance USDM weight（kline=5）单纯 kline 就 4000，远超 2400/min。ccxt `enableRateLimit` 只做客户端固定间隔限速，会拖到 10+ 分钟。

**修复方案**：分两层。

1. **轻量保护**：冷启动用更低并发；warm 期恢复。改 `_collect_metrics`：

```python
async def _collect_metrics(provider, settings, cache, symbols, now):
    ...
    # 检测冷启动：缓存为空 → 用低并发
    eid = getattr(provider, "exchange_id", "default")
    is_cold = not cache._store  # 或在 cache 里加 is_cold() 方法
    concurrency = 3 if is_cold else settings.ratelimit.max_concurrency
    sem = asyncio.Semaphore(concurrency)
    ...
```

2. **彻底**：在 `RateLimiter` 增加 weight token bucket（需结合 Binance 的 X-MBX-USED-WEIGHT-1M 响应头）。这是更大的工程量，建议先做 (1)，长期再做 (2)：

```python
# src/fx/data/ratelimit.py（草案，需要 ccxt 暴露响应头）
class WeightedRateLimiter:
    def __init__(self, max_weight_per_min: int = 2000):  # 留 20% buffer
        self._max = max_weight_per_min
        self._used = 0
        self._reset_at = time.time() + 60
        self._lock = asyncio.Lock()

    async def acquire(self, weight: int = 1):
        async with self._lock:
            now = time.time()
            if now >= self._reset_at:
                self._used = 0
                self._reset_at = now + 60
            while self._used + weight > self._max:
                wait = self._reset_at - now
                await asyncio.sleep(max(wait, 0.1))
                now = time.time()
                if now >= self._reset_at:
                    self._used = 0
                    self._reset_at = now + 60
            self._used += weight
```

调用处按操作 weight 标注（fetch_ohlcv=2、fetch_ticker=2、fetch_tickers=40、fetch_funding_rate_history=1，按 Binance 文档调整）。

**验证**：mock 出 100 个 symbol，断言冷启动并发不超 3、weight 不超阈值（需要在 RateLimiter 暴露 counter 给测试观察）。

---

### L1：新币数据不足时静默跳过

**位置**：[src/fx/rules/classifier.py:18-24](src/fx/rules/classifier.py:18)。

**根因**：`volatility_score` 在指标 NaN 时返回 None，`classify_state` 也返回 None，主循环 `continue`，无日志。

**修复方案**：在跳过处加 `log.debug`，并在 `_period_metrics` 之前先判断历史长度。

```python
# src/fx/rules/classifier.py
import logging
log = logging.getLogger(__name__)

def run(metrics_list, rules, as_of=None):
    result = ...
    skipped = 0
    for m in metrics_list:
        ...
        state = classify_state(m, rules)
        if state is None:
            skipped += 1
            continue
        ...
    if skipped:
        log.info("本轮跳过 %d 个币种（数据不足或指标缺失）", skipped)
    return result
```

**验证**：可视的运维信号，无新增 test 需要。

---

### L4：暂停交易币种无特殊处理

**位置**：[src/fx/data/universe.py:27-44](src/fx/data/universe.py:27)。

**根因**：`select_top_volume` 不读 ticker 的 status 或 last trade timestamp。暂停交易的币若 24h 成交量仍高，仍会进 Top N。

**修复方案**：增加新鲜度检查。ccxt 的 ticker 通常带 `timestamp`（最后一次更新毫秒）。

```python
# src/fx/data/universe.py
import time

def select_top_volume(tickers, cfg):
    candidates = []
    now_ms = int(time.time() * 1000)
    stale_threshold_ms = 10 * 60 * 1000  # 10 分钟无更新视为暂停

    for symbol, t in tickers.items():
        if not _matches_market(symbol, cfg.quote, cfg.market_type):
            continue
        if cfg.exclude_leveraged and _LEVERAGED.search(_base_of(symbol)):
            continue
        ts = t.get("timestamp")
        if ts and now_ms - ts > stale_threshold_ms:
            continue        # 行情数据过期，跳过
        qv = t.get("quoteVolume")
        if qv is None:
            continue
        candidates.append((symbol, float(qv)))

    candidates.sort(key=lambda x: x[1], reverse=True)
    return [s for s, _ in candidates[: cfg.top_n]]
```

**验证**：扩 [test_data.py](tests/test_data.py) 的 universe 测试，构造一个 `timestamp` 远早于 now 的 ticker，断言被剔除。

---

## Phase 3 ── 安全与对外暴露

### H6 / M7：API 与 Discord 指令零鉴权

**位置**：[src/fx/output/web/app.py:36-74](src/fx/output/web/app.py:36)、[src/fx/output/discord_bot/bot.py:66-68](src/fx/output/discord_bot/bot.py:66)、[src/fx/config.py:104](src/fx/config.py:104)（`score_agg: str`）。

**根因**：
- `POST /api/rescan`、`PUT /api/rules` 任何人可调用。
- `score_agg` 在 pydantic 是 str 不限枚举，写入 `"median"` 通过校验但 classifier 抛 ValueError → 持续 DoS。
- Discord `/setrule` 无角色判定。

**修复方案**：

1. **API key 鉴权**（FastAPI Depends）：

```python
# src/fx/output/web/app.py
import os
from fastapi import Depends, Header

API_KEY_ENV = "FX_API_KEY"

def require_api_key(x_api_key: str = Header(None)):
    expected = os.getenv(API_KEY_ENV)
    if not expected:
        raise HTTPException(503, "服务未配置 API key（设置环境变量 FX_API_KEY）")
    if x_api_key != expected:
        raise HTTPException(401, "无效的 API key")

# 改写敏感端点：
@app.post("/api/rescan", dependencies=[Depends(require_api_key)])
async def rescan():
    return await service.rescan()

@app.put("/api/rules", dependencies=[Depends(require_api_key)])
def replace_rules(payload: dict):
    ...
```

GET 端点（看板查询）保留无鉴权，但建议加 CORS 限制（见下）。

2. **`score_agg` 收紧为 Literal**：

```python
# src/fx/config.py
from typing import Literal

class ClassificationRule(BaseModel):
    score_metrics: List[str]
    score_agg: Literal["mean"] = "mean"
    high_vol_min: float = 60.0
    low_vol_max: float = 30.0
```

后续要加 median 时同时在 classifier 实现 + Literal 添加，强制成对修改。

3. **Discord owner / role 检查**：

```python
# src/fx/output/discord_bot/bot.py
ADMIN_USER_IDS = set(os.getenv("DISCORD_ADMIN_IDS", "").split(",")) - {""}

@tree.command(name="setrule", description="修改规则阈值")
async def setrule(it, path: str, value: str):
    if str(it.user.id) not in ADMIN_USER_IDS:
        await it.response.send_message("❌ 无权限：只有管理员可改规则。", ephemeral=True)
        return
    await it.response.send_message(await router.handle("setrule", str(it.user.id), [path, value]))
```

`PUT /api/rules` 与 `/setrule` 同样应用。

**验证**：
- [test_rules_editor.py](tests/test_rules_editor.py) 增 case：不带 `X-API-Key` 调用 `PUT /api/rules` 期望 401，带正确 key 期望 200。
- [test_discord.py](tests/test_discord.py) 增 case：非管理员调 `/setrule` 期望被拒。
- score_agg 非法值在 pydantic 加载时即报错。

**Migration note**：部署者需新增环境变量 `FX_API_KEY` 与 `DISCORD_ADMIN_IDS`。README 应增加部署 checklist。

---

### H7：Web 服务默认 0.0.0.0 无 TLS

**位置**：[src/fx/main.py:121](src/fx/main.py:121)。

**根因**：`uvicorn.run(app, host="0.0.0.0", port=8000)` 公网裸奔。

**修复方案**：默认 localhost，要对外服务由 reverse proxy 处理。

```python
# src/fx/main.py
def _serve(settings: Settings) -> int:
    import uvicorn
    from .output.web.app import create_app
    host = os.getenv("FX_HOST", "127.0.0.1")
    port = int(os.getenv("FX_PORT", "8000"))
    app = create_app(_build_service(settings))
    uvicorn.run(app, host=host, port=port)
    return 0
```

README 增加部署说明：要对外则用 `caddy`/`nginx` 反代 + Let's Encrypt，禁止直接绑定 0.0.0.0。

**影响范围**：本地开发不受影响（默认 127.0.0.1 仍可访问）。已部署的生产环境会在升级后失去对外访问，需配置 reverse proxy。

---

### M6：rescan 无节流

**位置**：[src/fx/output/web/app.py:36-38](src/fx/output/web/app.py:36)、[src/fx/output/web/dashboard.py:82](src/fx/output/web/dashboard.py:82)。

**根因**：看板自动扫描 60 秒一次，多分页/多人同时打开 → 同步并发触发；外部脚本无限 POST。

**修复方案**：服务端最小间隔 + 进行中复用结果。

由于 H1 已经在 `ScanService.rescan` 加锁，并发的请求会串行；但仍可能堆积。再加最小间隔：

```python
# src/fx/service.py
class ScanService:
    _MIN_RESCAN_INTERVAL = 30.0   # 秒
    
    def __init__(self, ...):
        ...
        self._rescan_lock = asyncio.Lock()
        self._last_rescan_at = 0.0
        self._last_summary: Optional[dict] = None

    async def rescan(self, symbols=None, force=False):
        async with self._rescan_lock:
            now = time.monotonic()
            if not force and self._last_summary is not None \
                    and now - self._last_rescan_at < self._MIN_RESCAN_INTERVAL:
                return self._last_summary    # 复用最近一轮
            summary = await self._do_rescan(symbols)
            self._last_rescan_at = now
            self._last_summary = summary
            return summary
```

定时任务调 `rescan(force=True)`，确保收线时一定真扫。

**验证**：测试中连续 5 次 `await svc.rescan()`，断言 `_do_rescan` 只被调用一次。

---

### M5：Telegram bot token 出现在 URL

**位置**：[src/fx/output/notify/webhook.py:36-43](src/fx/output/notify/webhook.py:36)。

**根因**：Telegram Bot API 设计如此，无法避免；但 httpx 在 DEBUG log、reverse proxy access log、未脱敏 trace 都会泄漏完整 URL。

**修复方案**：

1. 在 `TelegramNotifier` 设置 httpx 日志屏蔽（运行时无副作用）：

```python
# src/fx/output/notify/webhook.py
class TelegramNotifier(Notifier):
    def __init__(self, bot_token, chat_id):
        self._token = bot_token  # 避免直接拼在 self.url 暴露给 repr/log
        self.chat_id = chat_id

    @property
    def _url(self):
        return f"https://api.telegram.org/bot{self._token}/sendMessage"

    def __repr__(self):
        return f"TelegramNotifier(chat_id={self.chat_id})"
```

2. README 新增运维提醒：禁用 httpx DEBUG log；reverse proxy 配置去掉 access log 中的 Telegram URL；定期轮换 token。

3. 中长期：换用 Telegram Bot API 的 webhook 反向模式（接收端而非发送端持 token）超出范围。

**验证**：`repr(TelegramNotifier("abc", 123))` 不含 `abc`。

---

## Phase 4 ── 清理与轻量优化

### M4：webhook 每条消息新建 httpx.AsyncClient

**位置**：[src/fx/output/notify/webhook.py:17-21](src/fx/output/notify/webhook.py:17)。

**修复方案**：连线池常驻。

```python
class _WebhookNotifier(Notifier):
    def __init__(self, url: str):
        if not url:
            raise ValueError("webhook URL 不能为空")
        self.url = url
        self._client: Optional["httpx.AsyncClient"] = None

    async def _ensure_client(self):
        if self._client is None:
            import httpx
            self._client = httpx.AsyncClient(timeout=10)
        return self._client

    async def _post(self, payload: dict):
        client = await self._ensure_client()
        r = await client.post(self.url, json=payload)
        r.raise_for_status()

    async def close(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None
```

`MultiNotifier.close()` 串行调下游 close。`fx run-scan`/`fx schedule` 退出时调 close（atexit 或 finally）。

---

### L2：KlineCache 无界增长

**位置**：[src/fx/data/cache.py:20](src/fx/data/cache.py:20)。

**修复方案**：每轮扫描后清理不在当前 universe 的键。

```python
# src/fx/data/cache.py
class KlineCache:
    ...
    def evict_not_in(self, active_symbols: set):
        """淘汰不在 active_symbols 里的所有键。"""
        for key in list(self._store):
            sym, _tf = key
            if sym not in active_symbols:
                del self._store[key]
```

`batch.run_scan` / `run_multi_scan` 末尾调 `cache.evict_not_in(set(symbols))`。

---

### L5：webhook 失败不重试

**位置**：[src/fx/output/notify/base.py:21-26](src/fx/output/notify/base.py:21)、[src/fx/output/notify/webhook.py:20-21](src/fx/output/notify/webhook.py:20)。

**修复方案**：单次推送加 2 次重试（指数退避 1s/3s），仍失败则 log.warning。

```python
# src/fx/output/notify/webhook.py
import asyncio

async def _post(self, payload: dict, attempts: int = 3):
    client = await self._ensure_client()
    delay = 1.0
    for i in range(attempts):
        try:
            r = await client.post(self.url, json=payload)
            r.raise_for_status()
            return
        except Exception:
            if i == attempts - 1:
                raise
            await asyncio.sleep(delay)
            delay *= 3
```

`MultiNotifier` 把吞掉的异常改为 `log.warning("notifier %s send failed: %s", n, exc)`，避免完全沉默。

---

### L6：`esc()` 死代码

**位置**：[src/fx/output/web/dashboard.py:85](src/fx/output/web/dashboard.py:85)。

**修复方案**：直接删除。前端一致用 `.textContent` 已安全。

---

### L7：tree.sync() 在每次 reconnect 重复调用

**位置**：[src/fx/output/discord_bot/bot.py:23-25](src/fx/output/discord_bot/bot.py:23)。

**修复方案**：把 sync 与 scheduler 启动同一个 flag 守护。

```python
@client.event
async def on_ready():
    if _started["v"]:
        return                # reconnect 时跳过
    _started["v"] = True
    await tree.sync()
    if channel_id:
        from .notify import DiscordBotNotifier
        router.svc.notifier = DiscordBotNotifier(client, channel_id)
        if settings is not None:
            from ...scanner.scheduler import start_scheduler
            start_scheduler(router.svc, settings)
```

---

### L3：float 精度

**位置**：全局。

**结论**：掃盤場景 float64 足夠。如果未來引入下單／套利／持倉，那條代碼路徑改用 `decimal.Decimal`；現階段不修。文檔記錄即可。

---

## 测试盲区补充（T1–T4）

跑完 Phase 1–4 后建议追加以下测试，防止回归。

### T1：未收线 K 路径

新增 `tests/test_unclosed_kline.py`：
- 构造 100 根历史 + 1 根开盘 10 秒的「未收线 K」（amplitude 仅 0.01%）。
- 断言 `amp_pct_rank` 与「丢掉末根、对剩下 100 根算 rank」结果一致。
- 断言 `pctB` 反映当前价位（与 iloc[-1] 一致）。
- 断言 `remaining_energy_pct` 用 elapsed ≈ 10/86400 计算。

### T2：inf / 边界值

`tests/test_indicators.py` 新增：
- `pct_b(close=Series([100,100,100,100,100]), period=5)` → NaN，不爆 inf。
- `evaluate_condition(metric_value=math.inf, op=">", value=0.9)` → False。

### T3：缓存间隙

`tests/test_data.py` 新增：
- 首轮缓存末根 ts = T。
- 第二轮 fetch_ohlcv 第一次 mock 返回 ts = T + 5×周期 的 3 根（模拟币重新上架）。
- 断言 cache 触发全量重拉（fetch_ohlcv 被以 `required` 调用，而非 `refresh_bars`）。

### T4：调度并发

`tests/test_scheduler.py` 新增：
- 启动 service，10 个 task 同时 `await svc.rescan()`。
- 断言 `_collect_metrics` 调用次数 ≤ 实际轮数 +1（被锁串行化、被 30s 节流复用）。

---

## 部署 checklist（Phase 3 完成后）

升级时需要：

1. 设环境变量：
   - `FX_API_KEY=<生成的随机串>`
   - `FX_HOST=127.0.0.1`（默认；公网用 reverse proxy）
   - `DISCORD_ADMIN_IDS=user_id_1,user_id_2`（Discord setrule 鉴权）
2. 看板前端：`POST /api/rescan` 需在 fetch 中携带 `X-API-Key` header（编辑 dashboard.html）。
3. Reverse proxy（如 Caddy）：
   ```
   fx.example.com {
       reverse_proxy 127.0.0.1:8000
       # 不要 access log Telegram/webhook URL 路径
   }
   ```
4. 旧 `fx.db` 数据兼容：无字段变更，无需 migration。
5. 旧 `rules.json`：若包含 `score_agg` 非 `"mean"` 的值，启动时 pydantic 报错，需手动修正。

---

## 单点失败风险（修完上述后仍存在的）

记录给运维与未来维护者：

- **单一交易所故障**：multi-exchange 模式下单所失败已隔离，但单所部署仍受其影响。监控：扫描结果在 N 个周期内未刷新即告警。
- **存储是单文件 SQLite**：`fx.db` 损坏即丢历史快照与订阅。建议每日备份。
- **rules.json 没有审计日志**：谁改了什么、何时改回不到。中长期可考虑 git 化或加 audit table。

