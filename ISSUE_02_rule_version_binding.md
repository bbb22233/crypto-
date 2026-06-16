# Issue 02 — state/outcome 版本与 thresholds 自动绑定

**优先级**：🔴 必修
**对应 REPAIR_PLAN**：DRIFT-1
**估计工作量**：S（半天）

---

## 目标

让 `STATE_RULE_VERSION` 与 `OUTCOME_RULE_VERSION` 由 `thresholds.py` 内容**自动派生**，开发改任一阈值都强制 bump，避免新旧规则下的 hit-rate 被混算。

## 当前状态

- [src/fx/states/types.py:13](src/fx/states/types.py:13) `STATE_RULE_VERSION = "state_v1.0.0"` 是字面常量
- [src/fx/states/outcome.py](src/fx/states/outcome.py) 中 `OUTCOME_RULE_VERSION` 同理
- 改 `thresholds.AMP_RANK_PANIC=85→90`、改 `UP_REVERSAL_MAX_DOWN_PCT=-2→-1.5`，注释要求「同时手动 bump version」，靠 PR review 防漏 — 现实中迟早会漏
- `state_outcome.validation_summary` 按 `(state_version, outcome_version)` 分桶，**只要版本不变就算同一规则的命中率**；漏 bump 直接污染统计

## 不在范围内

- ❌ 改变 `validation_summary` 的统计逻辑：分桶机制是对的
- ❌ 把 thresholds 从代码移到配置文件：会引入 hot reload 风险，本 issue 不动
- ❌ 调整任何阈值数值本身：只改版本派生方式

## 验收标准

1. **正确派生**：`STATE_RULE_VERSION` 在 import 时由 `thresholds.py` 所有大写常量的内容 hash 派生（前 8 字符）
2. **行为冻结**：当前部署的 `thresholds.py` 内容派生出的版本字符串记为 `STATE_RULE_VERSION_BASELINE`，确认与历史 DB 中已存的 `state_v1.0.0` 不冲突
3. **强制 bump**：单测验证「改任一 threshold 常量后，`_compute_state_version()` 返回值改变」
4. **CI 守门**：加一个轻量 lint 测试 — 如果 `thresholds.py` 有改动但 `STATE_RULE_VERSION` 字符串不变（应该自动变），CI 失败
5. **向后兼容**：DB 中旧 `state_v1.0.0` 的 outcome 仍可查；`validation_summary` 接受任意版本字符串

## 实施草图

### 1. 自动派生

[src/fx/states/types.py](src/fx/states/types.py)：

```python
import hashlib, json
from . import thresholds

def _compute_state_version() -> str:
    payload = {
        k: getattr(thresholds, k)
        for k in sorted(dir(thresholds))
        if k.isupper() and not k.startswith("_")
    }
    blob = json.dumps(payload, sort_keys=True, default=str).encode()
    return "state_v" + hashlib.sha1(blob).hexdigest()[:8]

STATE_RULE_VERSION = _compute_state_version()
```

[src/fx/states/outcome.py](src/fx/states/outcome.py) 同理对 outcome 相关常量做（建议先抽到 `outcome_thresholds.py` 模块，再 hash）：

```python
_OUTCOME_CONSTS = (
    "UP_REVERSAL_MAX_DOWN_PCT",
    "DOWN_REVERSAL_MIN_UP_PCT",
    "FUTURE_HORIZON_HOURS_1H",
    "FUTURE_HORIZON_HOURS_4H",
    "FUTURE_HORIZON_HOURS_24H",
)
def _compute_outcome_version() -> str:
    payload = {k: globals()[k] for k in _OUTCOME_CONSTS}
    blob = json.dumps(payload, sort_keys=True, default=str).encode()
    return "outcome_v" + hashlib.sha1(blob).hexdigest()[:8]

OUTCOME_RULE_VERSION = _compute_outcome_version()
```

### 2. 启动 log

[src/fx/main.py](src/fx/main.py) 每次启动 log 一行：

```python
log.info("rule versions: state=%s outcome=%s",
         STATE_RULE_VERSION, OUTCOME_RULE_VERSION)
```

便于运维确认部署后版本是否如预期变化。

### 3. CI 守门（可选但推荐）

[tests/test_rule_version_drift.py](tests/test_rule_version_drift.py)：

```python
def test_thresholds_hash_pinned():
    """如果改了 thresholds，请同步更新此 pin（强制开发者意识到版本变化）。"""
    from fx.states.types import STATE_RULE_VERSION
    EXPECTED = "state_v__________"  # 部署当下记录的值
    assert STATE_RULE_VERSION == EXPECTED, (
        f"thresholds 已变更 → STATE_RULE_VERSION 自动变为 {STATE_RULE_VERSION}。"
        f"请更新此测试中的 EXPECTED 值，并在 PR 描述中说明阈值变更。"
    )
```

变 thresholds 必须同步改这个 pin → 强制 PR 描述里说明业务变更。

### 4. Dashboard 显示

[src/fx/output/web/dashboard.py](src/fx/output/web/dashboard.py) 顶端 footer：

```html
规则版本: state=state_v3a8c1f2b · outcome=outcome_v7d11e9c4
```

让运维一眼看出部署的版本。

## 风险与回滚

- **风险 1**：派生算法对 dict 顺序敏感 → 用 `sorted(dir())` + `json.dumps(sort_keys=True)` 保证稳定。
- **风险 2**：从字面常量切到 hash 后，DB 里历史 `state_v1.0.0` 数据不会再被新代码产生。这是**预期行为**：旧版数据归一桶、新版数据归另一桶，validation_summary 自动分开统计，互不污染。
- **风险 3**：开发本地频繁改 thresholds 调试时，每次重启版本都变 → DB 累积许多 1-snapshot 的桶。可接受（dev 环境本就不该跑长统计），生产部署冻结后稳定。
- **回滚**：恢复字面常量。historical data 不受影响。

## 完成定义（DoD）

- [ ] `_compute_state_version()` + `_compute_outcome_version()` 实现
- [ ] 单测：改 mock thresholds，断言派生值变化
- [ ] 启动 log 一行版本信息
- [ ] Dashboard footer 显示版本
- [ ] Pin 测试（可选）
- [ ] 部署前后跑 `select distinct state_version from scan_snapshot` 确认能看到新旧版本共存
