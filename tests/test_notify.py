"""推送：MultiNotifier 扇出 + DiscordBotNotifier 频道推送。

旧的「扫描后订阅告警自动推送」逻辑随规则引擎一起删了；本文件只测推送底层。
"""

import asyncio

from fx.output.notify.base import MultiNotifier, Notifier


class _FakeNotifier(Notifier):
    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(text)


class _BoomNotifier(Notifier):
    async def send(self, text):
        raise RuntimeError("down")


def test_multi_notifier_fans_out_and_isolates_failure():
    a, b = _FakeNotifier(), _FakeNotifier()
    multi = MultiNotifier([a, _BoomNotifier(), b, None])   # 含失败的 + None
    asyncio.run(multi.send("hi"))
    assert a.sent == ["hi"] and b.sent == ["hi"]           # 一路失败不影响其它


# ----------------------------- 频道内推送（bot notifier） -----------------------------
class _FakeChannel:
    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(text)


class _FakeClient:
    def __init__(self, cached=True):
        self.channel = _FakeChannel()
        self._cached = cached

    def get_channel(self, cid):
        return self.channel if self._cached else None

    async def fetch_channel(self, cid):
        return self.channel


def test_discord_bot_notifier_posts_to_channel():
    from fx.output.discord_bot.notify import DiscordBotNotifier
    c = _FakeClient(cached=True)
    asyncio.run(DiscordBotNotifier(c, "123").send("<@u1> hi"))
    assert c.channel.sent == ["<@u1> hi"]


def test_discord_bot_notifier_fetches_when_not_cached():
    from fx.output.discord_bot.notify import DiscordBotNotifier
    c = _FakeClient(cached=False)                    # get_channel→None → fetch 回退
    asyncio.run(DiscordBotNotifier(c, 123).send("yo"))
    assert c.channel.sent == ["yo"]
