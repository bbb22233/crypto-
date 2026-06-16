"""贯穿全程的数据结构。

指标层产出 ``SymbolMetrics``，规则层消费它。``SymbolMetrics.get`` 提供
统一的 ``metric@timeframe`` 命名空间寻址，让规则配置与指标实现解耦。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional


@dataclass
class PeriodMetrics:
    """单个币种在单个周期上的指标快照。"""

    timeframe: str
    open: float
    high: float
    low: float
    close: float
    amplitude_pct: float            # (High-Low)/上一周期收盘 ×100
    atr_pct: float                  # ATR(14)/当前收盘 ×100
    remaining_energy_pct: float     # ATR%×已过时间比例 − 振幅%
    amp_pct_rank: float             # 振幅% 在过去 N 根的百分位
    atr_pct_rank: float             # ATR% 在过去 N 根的百分位
    pctB: float                     # 布林带 %B
    bandwidth_pct: float            # 布林带带宽%
    bandwidth_pct_rank: Optional[float] = None  # 带宽% 的百分位
    prev_close: Optional[float] = None  # 上一根已收线 close（realtime watch 锚点用）
    change_pct: Optional[float] = None       # 涨跌幅%（带符号，含跳空）
    change_pct_rank: Optional[float] = None  # 涨跌幅在过去 N 根的百分位（已收线 rank）


@dataclass
class SymbolMetrics:
    """一个币种的全部 16 项指标（4 周期 + 单值）。"""

    symbol: str
    exchange: Optional[str] = None           # 来源交易所（多所扫描时区分）
    periods: Dict[str, PeriodMetrics] = field(default_factory=dict)
    # 单值指标（不分周期）
    mad21_pct: Optional[float] = None        # 现价 vs 日线 MA21
    mad72_pct: Optional[float] = None         # 现价 vs 日线 MA72
    mad21_pct_rank: Optional[float] = None    # MAD21% 在过去 180 根 1D 的百分位
    funding_rate: Optional[float] = None      # 最新一期资金费率（原始值，如 0.0001）
    funding_rate_pct_rank: Optional[float] = None  # 资金费率在过去 33 天的百分位
    as_of: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def key(self) -> str:
        """结果字典/清单里的唯一键：有交易所则 'exchange:symbol'，否则 symbol。"""
        return f"{self.exchange}:{self.symbol}" if self.exchange else self.symbol

    # ---- 指标寻址 ----
    def get(self, ref: str) -> Optional[float]:
        """按 ``key`` 或 ``key@timeframe`` 取指标值，找不到返回 None。

        例：``pctB@1d``、``atr_pct_rank@4h``、``mad21_pct_rank``、``funding_rate``。
        """
        if "@" in ref:
            key, tf = ref.split("@", 1)
            period = self.periods.get(tf)
            if period is None:
                return None
            return getattr(period, key, None)
        return getattr(self, ref, None)


@dataclass
class ScanResult:
    """某一轮扫描的产物。

    metrics 是原始指标快照；composites 是上层状态识别结果（CompositeState）。
    ``composites`` 类型用 dict[str, Any] 避免循环引用，调用方按需 cast。
    """

    as_of: datetime
    # symbol -> 指标快照
    metrics: Dict[str, SymbolMetrics] = field(default_factory=dict)
    # symbol -> CompositeState（避免与 states 模块循环引用，用 Any）
    composites: Dict[str, object] = field(default_factory=dict)
