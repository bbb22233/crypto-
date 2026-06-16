"""每币数据质量分类器（与 ``fx.ops.data_quality`` 的系统级检查互补）。

判断每个 symbol 当前的 data_status，正交于 final_state。规则如下（优先级高→低）：

  QUARANTINED        手工隔离（V1 不自动设置，预留人工/自动后续）
  STALE_DATA         K 线/snapshot 过旧（service 层判断，调用方传入）
  RANK_INCOMPLETE    任一周期 rank 字段为 None，且 symbol 已经存在 ≥ ``WARMING_UP_DAYS`` 天
  WARMING_UP         任一周期 rank 字段为 None，但 symbol 刚出现不久
  FUNDING_INCOMPLETE 只有 funding_rate / funding_rank 缺失
  DATA_OK            全部字段齐全

调用层（service）后续将 status 写入 ``symbol_data_quality`` 表，供 boards / Discord 过滤。
"""

from __future__ import annotations

from typing import Dict, List, Optional

from .numbers import is_missing_number

# 关键 rank 字段（与 composite._insufficient_reasons 的判断一致）
_REQUIRED_PERIOD_RANK_FIELDS = (
    "change_pct_rank", "amp_pct_rank", "atr_pct_rank", "bandwidth_pct_rank",
)
_REQUIRED_TIMEFRAMES = ("1h", "4h", "1d")
_REQUIRED_SYMBOL_RANK_FIELDS = ("mad21_pct_rank",)

# 新上市判定窗口：first_seen_at 在多少天内视为 WARMING_UP
WARMING_UP_DAYS = 7
WARMING_UP_MS = WARMING_UP_DAYS * 86_400_000


class SymbolDataStatus:
    DATA_OK = "DATA_OK"
    WARMING_UP = "WARMING_UP"
    RANK_INCOMPLETE = "RANK_INCOMPLETE"
    FUNDING_INCOMPLETE = "FUNDING_INCOMPLETE"
    STALE_DATA = "STALE_DATA"
    QUARANTINED = "QUARANTINED"


ALL_STATUSES = {
    SymbolDataStatus.DATA_OK, SymbolDataStatus.WARMING_UP,
    SymbolDataStatus.RANK_INCOMPLETE, SymbolDataStatus.FUNDING_INCOMPLETE,
    SymbolDataStatus.STALE_DATA, SymbolDataStatus.QUARANTINED,
}

# Boards 和 Discord 都拒绝这几种（rank 必备字段缺失，分数不可信）
BLOCKED_FROM_BOARDS = frozenset({
    SymbolDataStatus.STALE_DATA,
    SymbolDataStatus.QUARANTINED,
    SymbolDataStatus.RANK_INCOMPLETE,
})


def _missing_rank_fields(metric: dict) -> List[str]:
    """返回所有缺失的 rank 字段名（带前缀）。"""
    missing = []
    for tf in _REQUIRED_TIMEFRAMES:
        p = (metric.get("periods") or {}).get(tf) or {}
        for k in _REQUIRED_PERIOD_RANK_FIELDS:
            if is_missing_number(p.get(k)):
                missing.append(f"{tf}.{k}")
    for k in _REQUIRED_SYMBOL_RANK_FIELDS:
        if is_missing_number(metric.get(k)):
            missing.append(k)
    return missing


def _funding_missing(metric: dict) -> bool:
    """funding_rate 或 funding_rate_pct_rank 任一缺失。"""
    return (is_missing_number(metric.get("funding_rate"))
            or is_missing_number(metric.get("funding_rate_pct_rank")))


def classify_symbol_quality(symbol: str,
                             metric: dict,
                             first_seen_ms: Optional[int] = None,
                             now_ms: Optional[int] = None) -> dict:
    """把一个 SymbolMetrics 摘要分类成 ``{status, reason, missing_fields}``。

    ``first_seen_ms`` 该 symbol 在 quality 表的首次出现时戳；
    缺省时按「首次出现」处理（first_seen_ms = now_ms）。
    """
    import time as _t
    now_ms = now_ms if now_ms is not None else int(_t.time() * 1000)
    first_seen_ms = first_seen_ms if first_seen_ms is not None else now_ms

    missing = _missing_rank_fields(metric)
    funding_miss = _funding_missing(metric)

    if missing:
        age_ms = now_ms - first_seen_ms
        if age_ms < WARMING_UP_MS:
            status = SymbolDataStatus.WARMING_UP
            reason = f"新上市 / 历史不足（已存在 {round(age_ms / 86_400_000, 1)} 天）"
        else:
            status = SymbolDataStatus.RANK_INCOMPLETE
            reason = f"百分位字段缺失 ({len(missing)} 项)"
        if funding_miss:
            missing.append("funding_rate")
        return {"symbol": symbol, "status": status,
                "reason": reason, "missing_fields": missing}

    if funding_miss:
        return {
            "symbol": symbol,
            "status": SymbolDataStatus.FUNDING_INCOMPLETE,
            "reason": "资金费率不可用（不影响其它指标）",
            "missing_fields": ["funding_rate"],
        }

    return {"symbol": symbol, "status": SymbolDataStatus.DATA_OK,
            "reason": None, "missing_fields": []}


def classify_universe_quality(metrics_map: Dict[str, dict],
                                existing_quality_map: Optional[Dict[str, dict]] = None,
                                now_ms: Optional[int] = None) -> Dict[str, dict]:
    """对整个 universe 批量分类，返回 ``{symbol: classification}``。

    ``existing_quality_map`` 提供已存在的 first_seen_at，新 symbol 视为本次首见。
    QUARANTINED 状态如果已存在则保留（不会被自动清除，需人工解除）。
    """
    existing = existing_quality_map or {}
    out = {}
    for symbol, metric in metrics_map.items():
        existing_entry = existing.get(symbol) or {}
        if existing_entry.get("status") == SymbolDataStatus.QUARANTINED:
            # 隔离状态保留，不重新分类（人工干预解除）
            out[symbol] = {**existing_entry, "missing_fields": existing_entry.get("missing_fields", [])}
            continue
        first_seen = existing_entry.get("first_seen_at")
        out[symbol] = classify_symbol_quality(
            symbol, metric, first_seen_ms=first_seen, now_ms=now_ms)
    return out
