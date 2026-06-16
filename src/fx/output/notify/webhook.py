"""基于 webhook 的推送实现（Telegram / 钉钉 / Discord）。

httpx 懒加载：未安装/未配置时构造即报错，但不影响其它模块导入。

设计要点：
- ``httpx.AsyncClient`` 在 notifier 内常驻，避免每条消息建新 TCP/TLS 连接；
  调用方退出时应 ``await notifier.close()``。
- ``_post`` 内置最多 3 次重试（指数退避），瞬时网络错误不直接丢失告警。
- Telegram token 仅作私有属性持有；URL 通过 property 即时拼，``__repr__``
  不暴露 token，避免落到日志/异常 traceback。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from .base import Notifier

log = logging.getLogger(__name__)

_MAX_ATTEMPTS = 3


async def _post_with_retry(client, url: str, payload: dict,
                           attempts: int = _MAX_ATTEMPTS) -> None:
    delay = 1.0
    for i in range(attempts):
        try:
            r = await client.post(url, json=payload)
            r.raise_for_status()
            return
        except Exception as exc:
            if i == attempts - 1:
                raise
            log.warning("webhook 推送失败 (尝试 %d/%d)，%.1fs 后重试: %s",
                        i + 1, attempts, delay, exc)
            await asyncio.sleep(delay)
            delay *= 3


class _WebhookNotifier(Notifier):
    def __init__(self, url: str):
        if not url:
            raise ValueError("webhook URL 不能为空")
        self.url = url
        self._client = None  # 懒构造 httpx.AsyncClient

    async def _ensure_client(self):
        if self._client is None:
            import httpx  # 懒加载
            self._client = httpx.AsyncClient(timeout=10)
        return self._client

    async def _post(self, payload: dict):
        client = await self._ensure_client()
        await _post_with_retry(client, self.url, payload)

    async def close(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class DiscordWebhookNotifier(_WebhookNotifier):
    async def send(self, text: str, components: Optional[list] = None) -> None:
        """``components`` 可选；带按钮的消息需 Discord application webhook 才能渲染。"""
        payload: dict = {"content": text}
        if components:
            payload["components"] = components
        await self._post(payload)


class DingTalkNotifier(_WebhookNotifier):
    async def send(self, text: str) -> None:
        await self._post({"msgtype": "text", "text": {"content": text}})


class TelegramNotifier(Notifier):
    """Telegram Bot API 通知。

    Token 通过私有 ``_token`` 持有；``url`` property 临时拼接，避免对象本身
    或其 repr 落到日志里时泄漏 token。运维侧应额外确保 httpx/uvicorn 的
    access log 不记录 Telegram API URL。
    """

    def __init__(self, bot_token: str, chat_id: str):
        if not bot_token:
            raise ValueError("bot_token 不能为空")
        self._token = bot_token
        self.chat_id = chat_id
        self._client = None

    @property
    def url(self) -> str:
        return f"https://api.telegram.org/bot{self._token}/sendMessage"

    def __repr__(self) -> str:
        return f"TelegramNotifier(chat_id={self.chat_id!r})"

    async def _ensure_client(self):
        if self._client is None:
            import httpx
            self._client = httpx.AsyncClient(timeout=10)
        return self._client

    async def send(self, text: str) -> None:
        client = await self._ensure_client()
        await _post_with_retry(client, self.url, {"chat_id": self.chat_id, "text": text})

    async def close(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None
