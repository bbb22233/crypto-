"""State Outcome Validator —— 状态机的硬验证层。

为已有足够未来 K 线的 snapshot 计算后续行为，写入 state_outcome 表：
- future_return_{1h, 4h, 12h, 24h}：相对 snapshot 时刻价的收益率（%）
- future_max_up_24h / future_max_down_24h：24h 内 high/low 极值的收益率（%）
- future_amp_24h：24h 内 (max_high - min_low) / price ×100
- is_*_24h / is_*_4h：按 final_state 各自规则计算的 boolean 验证标志
- is_state_valid：根据 final_state 选择对应 flag 的总观点

设计要点：
- 纯计算与 IO 隔离：``compute_outcome_from_bars`` / ``apply_valid_flags`` 都是纯函数
- 幂等：snapshot_id UNIQUE，重复跑不会重复写
- 数据不足跳过：< 24h 未来 K 线时不写入（下轮再来）
- 单币失败不阻塞整批
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ..data.base import DataProvider
from .types import FinalState

log = logging.getLogger(__name__)

# 验证规则的阈值（百分比 / %）—— 旧版固定阈值，仅在 snapshot 缺
# current_4h_atr_pct 时作为 fallback 使用。新 outcome 默认走 ATR-normalized
# 自适应阈值（见下方 K 常量）。
UP_REVERSAL_MAX_DOWN_PCT = -2.0
DOWN_REVERSAL_MAX_UP_PCT = 2.0
VOL_EXPANSION_AMP_PCT = 3.0

# ATR-normalized 自适应阈值（百分比意义上的乘数）。
# 当 snapshot 带有 ``current_4h_atr_pct`` 时，对应 boolean 判定改用
# ``K × atr_pct_4h``，避免低波动币 + 高波动币用同一固定阈值导致 hit_rate
# 失策略意义。改任一 K 都会触发 OUTCOME_RULE_VERSION 自动 bump。
UP_REVERSAL_DRAW_K = 0.5            # 24h max_down 须 <= -0.5 × atr_pct_4h
DOWN_REVERSAL_RALLY_K = 0.5         # 24h max_up   须 >=  0.5 × atr_pct_4h
UP_CONTINUATION_GAIN_K = 0.3        # 4h return    须 >  0.3 × atr_pct_4h
DOWN_CONTINUATION_LOSS_K = 0.3      # 4h return    须 < -0.3 × atr_pct_4h
VOL_EXPANSION_AMP_K = 1.5           # 24h amp      须 >=  1.5 × atr_pct_4h

# BIZ-3：「冲高回落但收正」的替代反转判定。
# 默认关闭，回测验证不会过度宽松后再默认开。开启时 is_up_reversal 与
# is_down_reversal 在主条件之外额外接受「峰值显著且收盘回撤显著」场景。
ENABLE_REVERSAL_ALT = False

# 计算 outcome 时取的未来 1h K 线根数（24 = 一日 24 根）
LOOKAHEAD_HOURS = 24
# Backfill cutoff buffer：snapshot_ts 必须 <= now - (LOOKAHEAD + BUFFER) 才处理。
# 2h buffer 抗：交易所 K 线落库延迟 / 服务器时钟偏 / 边界 bar 半成熟。
LOOKAHEAD_BUFFER_HOURS = 2
DEFAULT_CUTOFF_HOURS = LOOKAHEAD_HOURS + LOOKAHEAD_BUFFER_HOURS  # = 26
# 单次 backfill 最大处理多少 snapshot（避免一轮跑爆）
DEFAULT_BATCH_LIMIT = 5000

# 各 future_return 取的根数（1h K 线第 N 根的 close ≈ 距 snapshot N 小时后）
RETURN_OFFSETS = {"1h": 1, "4h": 4, "12h": 12, "24h": 24}


def _compute_outcome_version() -> str:
    """从影响 outcome 判定的常量自动派生版本字符串。

    包含的常量必须显式列出（而非扫描整个模块），这样新增的常量（如分页大小、
    日志阈值）不会意外触发 version bump。改下列任一常量 → 版本自动变化 →
    validation_summary 自动分桶，新旧 outcome 规则不再混算。
    """
    affecting = {
        "UP_REVERSAL_MAX_DOWN_PCT": UP_REVERSAL_MAX_DOWN_PCT,
        "DOWN_REVERSAL_MAX_UP_PCT": DOWN_REVERSAL_MAX_UP_PCT,
        "VOL_EXPANSION_AMP_PCT": VOL_EXPANSION_AMP_PCT,
        "UP_REVERSAL_DRAW_K": UP_REVERSAL_DRAW_K,
        "DOWN_REVERSAL_RALLY_K": DOWN_REVERSAL_RALLY_K,
        "UP_CONTINUATION_GAIN_K": UP_CONTINUATION_GAIN_K,
        "DOWN_CONTINUATION_LOSS_K": DOWN_CONTINUATION_LOSS_K,
        "VOL_EXPANSION_AMP_K": VOL_EXPANSION_AMP_K,
        "ENABLE_REVERSAL_ALT": ENABLE_REVERSAL_ALT,
        "LOOKAHEAD_HOURS": LOOKAHEAD_HOURS,
        "RETURN_OFFSETS": RETURN_OFFSETS,
    }
    blob = json.dumps(affecting, sort_keys=True, default=str).encode()
    return "outcome_v" + hashlib.sha1(blob).hexdigest()[:8]


# Outcome 规则版本号。自动派生自上方阈值常量，改阈值不必手动 bump。
# 配合 state_outcome.outcome_version 实现版本隔离统计 — hit_rate 永远只在同
# (state_version, outcome_version) 组内可比。
OUTCOME_RULE_VERSION = _compute_outcome_version()


# ============================================================================
# 纯计算
# ============================================================================
def compute_outcome_from_bars(price_anchor: float,
                               future_bars: pd.DataFrame,
                               hours: int = LOOKAHEAD_HOURS) -> Optional[Dict]:
    """从 snapshot 时价 + 未来 1h K 线序列算 outcome 指标。

    ``future_bars`` 必须按时间升序排列，包含 ``high/low/close`` 列。
    需要至少 ``hours`` 根才返回 dict；不足返回 None（让上层跳过这次）。
    """
    if price_anchor is None or price_anchor <= 0:
        return None
    if future_bars is None or len(future_bars) < hours:
        return None
    bars = future_bars.head(hours)

    def _ret(offset: int) -> Optional[float]:
        if offset <= 0 or offset > len(bars):
            return None
        c = float(bars["close"].iloc[offset - 1])
        return (c - price_anchor) / price_anchor * 100.0

    high_max = float(bars["high"].max())
    low_min = float(bars["low"].min())
    return {
        "future_return_1h": _ret(RETURN_OFFSETS["1h"]),
        "future_return_4h": _ret(RETURN_OFFSETS["4h"]),
        "future_return_12h": _ret(RETURN_OFFSETS["12h"]),
        "future_return_24h": _ret(RETURN_OFFSETS["24h"]),
        "future_max_up_24h": (high_max - price_anchor) / price_anchor * 100.0,
        "future_max_down_24h": (low_min - price_anchor) / price_anchor * 100.0,
        "future_amp_24h": (high_max - low_min) / price_anchor * 100.0,
    }


def _is_usable_atr(atr_pct: Optional[float]) -> bool:
    """ATR 必须存在、为正、非 NaN 才可用于自适应阈值。"""
    if atr_pct is None:
        return False
    try:
        if atr_pct != atr_pct:        # NaN
            return False
    except TypeError:
        return False
    return atr_pct > 0


def apply_valid_flags(final_state: str, metrics: Dict,
                       atr_pct_4h: Optional[float] = None) -> Dict:
    """按 final_state 计算对应的 boolean 验证标志。

    每个 state 有自己的「有效」定义；不在规则内的 state 全部 None。
    ``is_state_valid`` 是该 state 对应 flag 的快捷视图（用于看板）。

    ``atr_pct_4h`` 为 snapshot 当时的 4h ATR%。提供且 > 0 时阈值改用 ATR-
    normalized（``K × atr_pct_4h``），消除高/低波动币种被同一固定阈值混算
    的偏差；缺失时 fallback 到旧版固定阈值，保持向后兼容（旧 snapshot 与
    单元测试无 atr_pct 入参时仍可用）。
    """
    r1h = metrics.get("future_return_1h")
    r4h = metrics.get("future_return_4h")
    r24h = metrics.get("future_return_24h")
    mx_up = metrics.get("future_max_up_24h")
    mx_dn = metrics.get("future_max_down_24h")
    amp = metrics.get("future_amp_24h")

    use_atr = _is_usable_atr(atr_pct_4h)
    # 自适应阈值（百分比 / %）：使用 K × atr_pct_4h；否则用旧固定值。
    if use_atr:
        up_rev_thr = -UP_REVERSAL_DRAW_K * atr_pct_4h        # 负数
        down_rev_thr = DOWN_REVERSAL_RALLY_K * atr_pct_4h
        up_cont_thr = UP_CONTINUATION_GAIN_K * atr_pct_4h
        down_cont_thr = -DOWN_CONTINUATION_LOSS_K * atr_pct_4h
        amp_thr = VOL_EXPANSION_AMP_K * atr_pct_4h
    else:
        up_rev_thr = UP_REVERSAL_MAX_DOWN_PCT
        down_rev_thr = DOWN_REVERSAL_MAX_UP_PCT
        up_cont_thr = 0.0                                    # 向后兼容：> 0
        down_cont_thr = 0.0                                  # < 0
        amp_thr = VOL_EXPANSION_AMP_PCT

    is_up_reversal = None
    is_down_reversal = None
    is_vol_expansion = None
    is_up_cont = None
    is_down_cont = None

    if r24h is not None and mx_dn is not None:
        primary = (r24h < 0 and mx_dn <= up_rev_thr)
        alt = False
        if ENABLE_REVERSAL_ALT and mx_up is not None:
            # 冲高回落但收正/微涨：峰值与从峰回撤都达到 2 × 阈值绝对值
            give_back = mx_up - r24h
            alt = (mx_up >= abs(up_rev_thr) * 2 and give_back >= abs(up_rev_thr) * 2)
        is_up_reversal = int(primary or alt)
    if r24h is not None and mx_up is not None:
        primary = (r24h > 0 and mx_up >= down_rev_thr)
        alt = False
        if ENABLE_REVERSAL_ALT and mx_dn is not None:
            # 砸坑回升但收负/微跌：低谷绝对幅与从谷回升都达到 2 × 阈值
            recovery = r24h - mx_dn
            alt = (-mx_dn >= down_rev_thr * 2 and recovery >= down_rev_thr * 2)
        is_down_reversal = int(primary or alt)
    if amp is not None:
        is_vol_expansion = int(amp >= amp_thr)
    if r4h is not None:
        is_up_cont = int(r4h > up_cont_thr)
        is_down_cont = int(r4h < down_cont_thr)

    # 选择 state 对应的总观点
    is_state_valid: Optional[int]
    if final_state == FinalState.UP_EXHAUSTION:
        is_state_valid = is_up_reversal
    elif final_state == FinalState.DOWN_EXHAUSTION:
        is_state_valid = is_down_reversal
    elif final_state == FinalState.LOW_VOL_COMPRESSION:
        is_state_valid = is_vol_expansion
    elif final_state == FinalState.UP_IMPULSE_EXPANSION:
        is_state_valid = is_up_cont
    elif final_state == FinalState.DOWN_IMPULSE_EXPANSION:
        is_state_valid = is_down_cont
    else:
        # NORMAL_ROTATION / PANIC_DOWN / BLOWOFF_UP / CHAOS_NO_TRADE / INSUFFICIENT_DATA
        # v1 不定义验证规则，保留 NULL 待后续标签层接入
        is_state_valid = None

    return {
        "is_up_reversal_24h": is_up_reversal,
        "is_down_reversal_24h": is_down_reversal,
        "is_vol_expansion_24h": is_vol_expansion,
        "is_up_continuation_4h": is_up_cont,
        "is_down_continuation_4h": is_down_cont,
        "is_state_valid": is_state_valid,
    }


def build_outcome_record(snapshot: Dict, metrics: Dict, flags: Dict,
                          outcome_version: str = OUTCOME_RULE_VERSION) -> Dict:
    """把 snapshot + 指标 + flag 合并成给 Store.save_outcome 用的 dict。"""
    return {
        "snapshot_id": snapshot["id"],
        "symbol": snapshot["symbol"],
        "snapshot_ts": snapshot["timestamp"],
        "final_state": snapshot["final_state"],
        "state_version": snapshot["state_version"],
        "outcome_version": outcome_version,
        **metrics,
        **flags,
    }


# ============================================================================
# IO：从 provider 拉未来 K 线
# ============================================================================
def split_symbol_key(key: str, known_exchanges: Tuple[str, ...]) -> Tuple[Optional[str], str]:
    """把 'okx:BTC/USDT:USDT' 拆成 ('okx', 'BTC/USDT:USDT')。

    没有 exchange 前缀（单所）→ (None, key)。
    """
    if ":" not in key:
        return None, key
    head, rest = key.split(":", 1)
    if head in known_exchanges:
        return head, rest
    return None, key


async def fetch_future_bars(provider: DataProvider, symbol: str,
                             snapshot_ts_ms: int,
                             hours: int = LOOKAHEAD_HOURS) -> pd.DataFrame:
    """从 snapshot 时刻向后取 1h K 线。

    用 since=snapshot_ts_ms 起点，limit=hours+2 拉一些余量过滤。返回严格在
    snapshot_ts 之后的 K 线（升序）。
    """
    df = await provider.fetch_ohlcv(symbol, "1h", limit=hours + 2,
                                     since=snapshot_ts_ms)
    if df is None or df.empty:
        return df
    cutoff = pd.Timestamp(snapshot_ts_ms, unit="ms", tz="UTC")
    return df[df.index >= cutoff]


# ============================================================================
# 编排：批量验证 pending snapshot
# ============================================================================
async def validate_pending(providers: Dict[str, DataProvider],
                           store,
                           now_ts_ms: int,
                           lookahead_hours: int = LOOKAHEAD_HOURS,
                           cutoff_hours: int = DEFAULT_CUTOFF_HOURS,
                           max_batch: int = DEFAULT_BATCH_LIMIT,
                           outcome_version: str = OUTCOME_RULE_VERSION) -> Dict[str, int]:
    """主入口：取 pending snapshot → 拉未来 K → 算 outcome → 写表。

    ``cutoff_hours`` 默认 26：snapshot_ts ≤ now - 26h 才进入处理，给交易所
    K 线落库 + 时钟偏差 + 边界 bar 半成熟 留 2h buffer。``lookahead_hours``
    控制需要拉的未来 K 数量（独立于 cutoff，因为「成熟时机」≠「需要的数据量」）。

    返回统计 dict：{"pending", "written", "skipped_no_provider",
                    "skipped_insufficient_future", "errors"}。
    """
    cutoff_ts = now_ts_ms - cutoff_hours * 3600 * 1000
    pending = store.fetch_pending_snapshots(before_ts_ms=cutoff_ts,
                                            outcome_version=outcome_version,
                                            limit=max_batch)
    stats = {"pending": len(pending), "written": 0, "skipped_no_provider": 0,
             "skipped_insufficient_future": 0, "errors": 0}
    if not pending:
        return stats

    known = tuple(providers.keys())

    async def _one(s):
        exch, sym = split_symbol_key(s["symbol"], known)
        provider = providers.get(exch) if exch else next(iter(providers.values()), None)
        if provider is None:
            stats["skipped_no_provider"] += 1
            return None
        try:
            bars = await fetch_future_bars(provider, sym, s["timestamp"], lookahead_hours)
        except Exception as exc:                       # 单币失败不阻塞
            log.warning("outcome fetch 失败 %s: %s", s["symbol"], exc)
            stats["errors"] += 1
            return None
        metrics = compute_outcome_from_bars(s.get("price"), bars, lookahead_hours)
        if metrics is None:
            stats["skipped_insufficient_future"] += 1
            return None
        # 把 snapshot 当时的 4h ATR% 透传给 apply_valid_flags 走 ATR-normalized
        # 阈值。缺失时 apply_valid_flags 自动 fallback 到固定阈值。
        flags = apply_valid_flags(s["final_state"], metrics,
                                    atr_pct_4h=s.get("current_4h_atr_pct"))
        return build_outcome_record(s, metrics, flags, outcome_version=outcome_version)

    results = await asyncio.gather(*[_one(s) for s in pending])
    records = [r for r in results if r is not None]
    if not records:
        return stats

    try:
        stats["written"] += store.save_outcomes(records)
    except Exception as exc:                           # 单批失败时降级单笔隔离坏记录
        log.warning("outcome 批量写入失败，降级单笔写入: %s", exc)
        for rec in records:
            try:
                inserted = store.save_outcome(rec)
                if inserted:
                    stats["written"] += 1
            except Exception as rec_exc:
                log.warning("outcome 写入失败 snapshot_id=%s: %s",
                            rec.get("snapshot_id"), rec_exc)
                stats["errors"] += 1
    return stats
