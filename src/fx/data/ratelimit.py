"""并发/限频控制。

用信号量限制同时在飞的请求数；配合 tenacity（若已安装）对网络/限频类瞬时错误
做指数退避。**重要**：只重试白名单类型的异常（NetworkError / RateLimitExceeded /
ExchangeNotAvailable / RequestTimeout / asyncio.TimeoutError）。`ccxt.BadSymbol`、
`AuthenticationError`、`BadRequest` 等永久错误**不**重试，避免反复打无效端点
导致 IP ban 或拉长整轮扫描。
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Tuple, Type, TypeVar

T = TypeVar("T")

try:  # 可选依赖
    from tenacity import (retry, retry_if_exception_type, stop_after_attempt,
                          wait_exponential)
    _HAS_TENACITY = True
except Exception:  # pragma: no cover
    _HAS_TENACITY = False


def _retry_exception_types() -> Tuple[Type[BaseException], ...]:
    """构造 retry 白名单：ccxt 的瞬时错误 + asyncio.TimeoutError。

    ccxt 未安装时只重试 asyncio.TimeoutError（基本无害的最小集合）。
    """
    types: list = [asyncio.TimeoutError]
    try:
        import ccxt
        for name in ("NetworkError", "RateLimitExceeded", "ExchangeNotAvailable",
                     "RequestTimeout", "DDoSProtection"):
            cls = getattr(ccxt, name, None)
            if cls is not None:
                types.append(cls)
    except Exception:  # pragma: no cover
        pass
    return tuple(types)


_RETRY_TYPES = _retry_exception_types()


class RateLimiter:
    """限制并发的轻量包装。"""

    def __init__(self, max_concurrency: int = 10):
        self._sem = asyncio.Semaphore(max_concurrency)

    async def run(self, coro_fn: Callable[[], Awaitable[T]]) -> T:
        async with self._sem:
            if _HAS_TENACITY:
                return await self._with_retry(coro_fn)
            return await coro_fn()

    @staticmethod
    async def _with_retry(coro_fn: Callable[[], Awaitable[T]]) -> T:  # pragma: no cover
        @retry(stop=stop_after_attempt(3),
               wait=wait_exponential(multiplier=1, min=2, max=8),
               retry=retry_if_exception_type(_RETRY_TYPES),
               reraise=True)
        async def _call():
            return await coro_fn()
        return await _call()
