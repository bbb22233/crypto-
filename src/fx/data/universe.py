"""Top N 成交额选币（纯函数，便于离线测试）。"""

from __future__ import annotations

import re
import time
from typing import Dict, List, Optional

from ..config import UniverseCfg

# 杠杆代币基币名特征，如 BTCUP / ETHDOWN / ADABULL。
# 要求后缀前至少有 2 个字符，避免 JUP 这类合法 base 被误伤。
_LEVERAGED = re.compile(r"^[A-Z0-9]{2,}(UP|DOWN|BULL|BEAR)$")

# ticker 时间戳新鲜度阈值：超过此时长无更新视为暂停交易，剔除
_TICKER_STALE_MS = 10 * 60 * 1000  # 10 分钟


def _base_of(symbol: str) -> str:
    """从 ccxt symbol 取基币：'BTC/USDT:USDT' -> 'BTC'。"""
    return symbol.split("/", 1)[0]


def _matches_market(symbol: str, quote: str, market_type: str) -> bool:
    if market_type == "swap":
        # 线性永续：BASE/QUOTE:QUOTE
        return symbol.endswith(f"/{quote}:{quote}")
    # 现货：BASE/QUOTE（无结算后缀）
    return symbol.endswith(f"/{quote}") and ":" not in symbol


def select_top_volume(tickers: Dict[str, dict], cfg: UniverseCfg,
                      now_ms: Optional[int] = None) -> List[str]:
    """从 ccxt ``fetch_tickers`` 结果挑出 24h 成交额 Top N。

    ``tickers`` 形如 ``{symbol: {"quoteVolume": float, "timestamp": ms, ...}}``。
    带有 ``timestamp`` 且距 ``now_ms`` 超过 ``_TICKER_STALE_MS`` 的 ticker 视为暂停
    交易，被剔除（避免把已下架/暂停的币种纳入 universe，导致后续接口反复打废）。
    ``now_ms`` 缺省取系统当前时间，便于单测注入。
    """
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    candidates = []
    for symbol, t in tickers.items():
        if not _matches_market(symbol, cfg.quote, cfg.market_type):
            continue
        if cfg.exclude_leveraged and _LEVERAGED.search(_base_of(symbol)):
            continue
        ts = t.get("timestamp")
        if ts is not None and now_ms - ts > _TICKER_STALE_MS:
            continue
        qv = t.get("quoteVolume")
        if qv is None:
            # OKX swap 等所不填 quoteVolume，用 baseVolume × last 估算成交额
            bv, last = t.get("baseVolume"), t.get("last")
            if bv is not None and last is not None:
                qv = float(bv) * float(last)
            else:
                continue
        candidates.append((symbol, float(qv)))

    candidates.sort(key=lambda x: x[1], reverse=True)
    return [s for s, _ in candidates[: cfg.top_n]]
