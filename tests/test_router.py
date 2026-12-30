import asyncio

from meshcore_bot.models import DirectMessage, SendReceipt
from meshcore_bot.router import CommandRouter, Context
from meshcore_bot.testing import make_config


class StubReplier:
    def __init__(self):
        self.sent = []

    async def direct(self, recipient, text):
        self.sent.append((recipient, text))
        return SendReceipt(ok=True, target=recipient, sent=1)

    async def channel(self, index, text):
        return SendReceipt(ok=True, target=f"channel {index}", sent=1)


class StubBot:
    def __init__(self):
        self.replier = StubReplier()


def make_context(router, config, spec, text="", sender="abc"):
    return Context(
        bot=StubBot(),
        config=config,
        message=DirectMessage(sender=sender, text=text),
        command=spec,
        args=text.partition(" ")[2],
    )


def test_register_resolve_aliases_and_args(tmp_path):
    config = make_config(tmp_path)
    router = CommandRouter(config)

    @router.command("digest", aliases=("demo",), help="summary")
    async def digest(ctx):
        await ctx.reply("ok")

    spec, args = router.resolve("!demo 12h")
    assert spec is not None and spec.name == "digest"
    assert args == "12h"

    spec, args = router.resolve("nope 1")
    assert spec is None


def test_duplicate_names_are_rejected(tmp_path):
    router = CommandRouter(make_config(tmp_path))

    @router.command("a", aliases=("b",))
    async def a(ctx):
        pass

    try:
        @router.command("b")
        async def b(ctx):
            pass
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate alias should raise")


def test_dispatch_and_cooldown(tmp_path):
    config = make_config(tmp_path)
    router = CommandRouter(config)

    @router.command("slow", cooldown=30)
    async def slow(ctx):
        await ctx.reply("ok")

    spec, _ = router.resolve("slow")
    ctx = make_context(router, config, spec)
    assert asyncio.run(router.dispatch(ctx, now=100)) == "ok"
    assert asyncio.run(router.dispatch(ctx, now=110)) == "rate-limited"
    assert asyncio.run(router.dispatch(ctx, now=131)) == "ok"


def test_help_text(tmp_path):
    router = CommandRouter(make_config(tmp_path))

    @router.command("digest", aliases=("demo",), help="summary")
    async def digest(ctx):
        pass

    text = router.help_text()
    assert "digest/demo: summary" in text
