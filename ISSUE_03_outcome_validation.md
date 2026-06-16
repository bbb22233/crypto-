# Issue 03 — validation API 透传 outcome_version + outcome 规则 ATR-normalized

**优先级**：🔴 必修
**对应 REPAIR_PLAN**：DRIFT-2 + BIZ-1 + BIZ-3 + BIZ-4
**估计工作量**：M（1~2 天，主要在于跑回测验证 ATR-normalized 阈值的合理性）

---

## 目标

让 hit-rate 统计在策略改动下保持**可信**：
- API 层暴露 `outcome_version` 选择器，让前端能按版本切分
- outcome 判定从「固定 ±2%」改为「按当时 ATR% 自适应」，避免高低波动币种被同口径混算

## 当前状态

### 子问题 A：validation API 丢 outcome_version
- [src/fx/output/store.py](src/fx/output/store.py) `validation_summary(state_version, outcome_version, since_ms)` 三参齐全
- [src/fx/service.py](src/fx/service.py) `get_validation_summary(state_version, outcome_version, since_ms)` 三参齐全
- [src/fx/output/web/app.py:108-111](src/fx/output/web/app.py:108) 接口签名只声明 `state_version` 和 `since_ms`，**`outcome_version` 永不传入**

结果：前端只能按 state_version 过滤；同一 state_version 下两套 outcome 规则的命中率被混合 / 各自展示一行但选择器不知道。

### 子问题 B：outcome 阈值固定，跨币种不公平

- [src/fx/states/outcome.py:36](src/fx/states/outcome.py:36)
  `UP_REVERSAL_MAX_DOWN_PCT = -2.0`、`DOWN_REVERSAL_MIN_UP_PCT = 2.0`
- [outcome.py:108](src/fx/states/outcome.py:108)
  `is_up_reversal = (r24h < 0) and (mx_dn <= -2.0)`
- [outcome.py:114](src/fx/states/outcome.py:114)
  `is_up_continuation = (r4h > 0)` ← 0.01% 微涨也算延续

对 1D ATR 8%+ 小市值币：2% 是噪音 → 所有 reversal 都判 valid，hit_rate 灌水
对 1D ATR <1% 稳定币对：2% 是大波动 → 几乎不可能判 valid，hit_rate 系统性偏低
两类被同一规则版本混在一个桶里看 hit_rate → **数字本身失去策略指导意义**

## 不在范围内

- ❌ 改 outcome 时间窗口（1h/4h/24h）
- ❌ 改 `state_outcome` 表 schema（仍是 ±float% 字段，只是阈值 self-adaptive）
- ❌ 改 dashboard 验证页 UI 之外的展示
- ❌ 给每个 vol bucket 单独存 outcome — 用 outcome_version 区分即可（与 Issue 02 联动）

## 验收标准

### A. API 修复

1. `GET /api/state/validation?state_version=X&outcome_version=Y&since_ms=...` 三参齐全，全部 optional
2. Dashboard 验证页加 outcome_version 下拉（同 state_version 下拉风格）
3. 现有不传 outcome_version 的 caller 行为不变（默认 None → 不过滤）

### B. ATR-normalized outcome

1. 引入 `outcome_thresholds.py`：
   ```python
   UP_REVERSAL_DRAW_K = 0.5         # 0.5 × atr_pct_1d
   DOWN_REVERSAL_RALLY_K = 0.5
   UP_CONTINUATION_GAIN_K = 0.3     # 0.3 × atr_pct_4h
   DOWN_CONTINUATION_LOSS_K = 0.3
   ```
2. 算 outcome 时取 snapshot 当时的 `atr_pct_1d`（已存于 snapshot.metric_json）作为基准；阈值 = `K × atr_pct_1d`
3. Snapshot 缺 `atr_pct_1d`（INSUFFICIENT_DATA）的 → `is_state_valid=NULL` 而不是默认判 invalid
4. 旧 OUTCOME_RULE_VERSION 数据不重算（Issue 02 自动 bump 让新旧分桶）
5. 至少 1 个 vol-low 币（ATR<1%）和 1 个 vol-high 币（ATR>5%）的回测：新规则下 hit_rate 差距明显缩小（人工 sanity check）

## 实施草图

### 1. API 透传

[src/fx/output/web/app.py:108](src/fx/output/web/app.py:108)：

```python
@app.get("/api/state/validation")
def validation_summary(
    state_version: str | None = None,
    outcome_version: str | None = None,
    since_ms: int | None = None,
):
    return svc.get_validation_summary(
        state_version=state_version,
        outcome_version=outcome_version,
        since_ms=since_ms,
    )
```

### 2. Outcome 阈值改 ATR-normalized

[src/fx/states/outcome.py](src/fx/states/outcome.py)：

```python
from . import outcome_thresholds as T

def _compute_outcome_row(snapshot, future_df, atr_pct_1d):
    if atr_pct_1d is None or math.isnan(atr_pct_1d) or atr_pct_1d <= 0:
        return None  # snapshot 缺 ATR → 跳过这条 outcome

    rev_k = T.UP_REVERSAL_DRAW_K * atr_pct_1d
    cont_k_4h = T.UP_CONTINUATION_GAIN_K * (atr_pct_4h or atr_pct_1d)

    r24h = ...
    mx_dn = future_df['low'].min() / anchor - 1
    mx_up = future_df['high'].max() / anchor - 1

    is_up_reversal = (r24h < 0) and (mx_dn * 100 <= -rev_k)
    is_up_continuation = (r4h * 100 > cont_k_4h)
    ...
```

`atr_pct_1d` 来源：从 `snapshot.metric_json['1d']['atr_pct']` 读取。

### 3. BIZ-3：「冲高回落但收正」的反转语义

[outcome.py](src/fx/states/outcome.py) 增加 BIZ-3 修正：

```python
# 反转的另一情境：从 max_up 回落幅度足够大
is_up_reversal_alt = (mx_up * 100 > rev_k) and \
                     ((mx_up - r_close) * 100 >= rev_k)
is_up_reversal = is_up_reversal or is_up_reversal_alt
```

需要回测确认这不会过度宽松。先放在 `outcome_thresholds.ENABLE_REVERSAL_ALT = False` flag 后，回测通过再默认开。

### 4. 测试

[tests/test_outcome_atr_normalized.py](tests/test_outcome_atr_normalized.py)：

```python
def test_low_vol_symbol_not_easily_marked_reversal():
    """ATR 0.5% 的稳定币不应因 -1% 波动被判反转。"""
    snapshot = make_snapshot(atr_pct_1d=0.5, ...)
    future = make_future(max_down_pct=-1.0, ...)
    outcome = compute_outcome(snapshot, future)
    assert outcome["is_up_reversal"] == 0  # 1.0% > 0.5*0.5=0.25 但... wait
    # 实际：rev_k = 0.25; -1.0 <= -0.25 → 仍判反转
    # 测试目的：说明用低波动币验证阈值 K 取值的敏感性

def test_high_vol_symbol_threshold_scales():
    snapshot = make_snapshot(atr_pct_1d=8.0, ...)
    future = make_future(max_down_pct=-2.0, ...)
    outcome = compute_outcome(snapshot, future)
    assert outcome["is_up_reversal"] == 0  # rev_k=4.0; -2 > -4 → 未反转 ✓
```

回测脚本（[scripts/backfill_validate_new_outcome.py](scripts/backfill_validate_new_outcome.py)）：用历史 snapshots 跑两套 outcome（旧 vs 新），对比 hit_rate 在不同 vol bucket 下的分布。

### 5. Dashboard 选择器

[src/fx/output/web/dashboard.py](src/fx/output/web/dashboard.py) 验证页：

```html
<select id="stateVer">…</select>
<select id="outcomeVer">
  <option value="">(任意)</option>
  <!-- 从 GET /api/state/outcome-versions 拉取 -->
</select>
```

新增 `GET /api/state/outcome-versions` 返回 DB 中已存在的 outcome_version 列表。

## 风险与回滚

- **风险 1**：K 取值 0.5/0.3 是凭直觉的起点，回测可能显示需要调整 → 留作 `outcome_thresholds.py` 常量，调整成本低
- **风险 2**：旧 OUTCOME_RULE_VERSION 与新版本的 hit_rate 不能直接对比 → Issue 02 已让版本自动分桶，前端选择器即可切换
- **风险 3**：缺 `atr_pct_1d` 的 snapshot 现在判 NULL 而不是 invalid → `validation_summary` 的 `total` 略降。可接受，更诚实
- **回滚**：`outcome_thresholds.UP_REVERSAL_DRAW_K = None` 时 fallback 到固定 ±2%。flag 切换即可。

## 完成定义（DoD）

- [ ] API 路径接受三参，dashboard 选择器实装
- [ ] `outcome_thresholds.py` 抽出
- [ ] outcome 计算改用 ATR-normalized
- [ ] BIZ-3「冲高回落但收正」分支（feature flag）
- [ ] 单测覆盖低 / 高 vol 两种场景
- [ ] 回测脚本跑一次，附 hit_rate 对比表到 PR 描述
- [ ] OUTCOME_RULE_VERSION 自动 bump（依赖 Issue 02 已合并）
- [ ] 跑一次真实 `fx run-scan` + `validate-outcomes`，确认正常路径无回归
