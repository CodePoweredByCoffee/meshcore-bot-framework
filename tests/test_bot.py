import asyncio

from meshcore_bot.bot import Bot
from meshcore_bot.models import ChannelMessage, ChannelSpec
from meshcore_bot.radio import FakeRadio
from meshcore_bot.testing import make_config, send_command


def make_bot(tmp_path, **overrides):
    config = make_config(tmp_path, **overrides)
    radio = FakeRadio(config)
    return Bot(config, radio=radio), radio


def test_ping_and_help(tmp_path):
    bot, radio = make_bot(tmp_path)

    assert asyncio.run(send_command(bot, "abc", "ping")) is not None
    assert radio.sent_direct[-1] == ("abc", "pong")

    asyncio.run(send_command(bot, "abc", "help"))
    assert "ping" in radio.sent_direct[-1][1]


def test_bots_lists_running_bots(tmp_path):
    bot, radio = make_bot(tmp_path)
    asyncio.run(send_command(bot, "abc", "bots"))
    reply = radio.sent_direct[-1][1]
    assert "TESTBOT" in reply
    assert "commands" in reply


def test_observe_all_channels(tmp_path):
    seen: list[int] = []
    config = make_config(tmp_path)
    bot = Bot(config, radio=FakeRadio(config), builtins=False)
    bot.on_channel(lambda message: seen.append(message.channel.index))
    message = ChannelMessage(channel=ChannelSpec(5, "#five"), text="x")
    asyncio.run(bot.handle_channel(message))
    assert seen == []

    wide = config.with_overrides(observe_all_channels=True)
    bot = Bot(wide, radio=FakeRadio(wide), builtins=False)
    bot.on_channel(lambda message: seen.append(message.channel.index))
    asyncio.run(bot.handle_channel(message))
    assert seen == [5]


def test_public_channel_commands_are_scoped(tmp_path):
    config = make_config(tmp_path).with_overrides(
        channel_command_indices=(3,), allow_channel_replies=True
    )
    radio = FakeRadio(config)
    bot = Bot(config, radio=radio, builtins=False)

    @bot.public_command("ping", help="pong")
    async def ping(ctx):
        await ctx.reply("pong")

    asyncio.run(
        bot.handle_channel(
            ChannelMessage(channel=ChannelSpec(3, "#news"), text="Ana: ping")
        )
    )
    assert radio.sent_channel[-1] == (3, "pong")

    asyncio.run(
        bot.handle_channel(
            ChannelMessage(channel=ChannelSpec(3, "#news"), text="Ana: help")
        )
    )
    assert len(radio.sent_channel) == 1

    asyncio.run(
        bot.handle_channel(
            ChannelMessage(channel=ChannelSpec(2, "#other"), text="Ana: ping")
        )
    )
    assert len(radio.sent_channel) == 1


def test_public_channel_commands_respect_channel_reply_gate(tmp_path):
    config = make_config(tmp_path).with_overrides(channel_command_indices=(3,))
    radio = FakeRadio(config)
    bot = Bot(config, radio=radio, builtins=False)

    @bot.public_command("ping", help="pong")
    async def ping(ctx):
        await ctx.reply("pong")

    asyncio.run(
        bot.handle_channel(
            ChannelMessage(channel=ChannelSpec(3, "#news"), text="Ana: ping")
        )
    )
    assert radio.sent_channel == []


def test_bots_elects_one_responder(tmp_path):
    bot, radio = make_bot(tmp_path)

    radio.bots = {"alpha": ("commands",), "testbot": ("commands", "ping")}
    before = len(radio.sent_direct)
    asyncio.run(send_command(bot, "abc", "bots"))
    assert len(radio.sent_direct) == before

    radio.bots = {"testbot": ("commands", "ping")}
    asyncio.run(send_command(bot, "abc", "bots"))
    reply = radio.sent_direct[-1][1]
    assert reply.startswith("BOTS: TESTBOT")
    assert "ping" in reply


def test_commands_aliases_and_details(tmp_path):
    bot, radio = make_bot(tmp_path)
    for alias in ("commands", "command", "help", "?", "cmds", "!commands"):
        asyncio.run(send_command(bot, "abc", alias))
        reply = radio.sent_direct[-1][1]
        assert "ping" in reply
        assert "commands" in reply

    asyncio.run(send_command(bot, "abc", "commands full"))
    assert "health check" in radio.sent_direct[-1][1]


def test_command_failure_reports_to_bus(tmp_path):
    bot, radio = make_bot(tmp_path)

    @bot.command("boom")
    async def boom(ctx):
        raise RuntimeError("nope")

    asyncio.run(send_command(bot, "abc", "boom"))
    assert radio.reported_errors[-1] == ("testbot", "command boom failed")


def test_scheduled_failure_reports_to_bus(tmp_path):
    bot, radio = make_bot(tmp_path, operator="deadbeef")

    async def fail() -> None:
        raise RuntimeError("nope")

    asyncio.run(bot._invoke(fail, label="daily test"))
    assert radio.reported_errors[-1] == ("testbot", "daily test failed")


def test_budget_exhaustion_sends_notice(tmp_path):
    config = make_config(tmp_path, chunks_per_hour=1)
    radio = FakeRadio(config)
    bot = Bot(config, radio=radio)
    asyncio.run(bot.replier.direct("abc123def456", "one"))
    asyncio.run(bot.replier.direct("abc123def456", "two"))
    assert radio.sent_direct[-1] == (
        "abc123def456",
        "airtime limit reached; try again shortly",
    )


def test_unknown_command_gets_help(tmp_path):
    bot, radio = make_bot(tmp_path)
    result = asyncio.run(send_command(bot, "abc", "weather"))
    assert result is None
    assert "Unknown command" in radio.sent_direct[-1][1]


def test_silent_unknown(tmp_path):
    bot, radio = make_bot(tmp_path, silent_unknown=True)
    result = asyncio.run(send_command(bot, "abc", "weather"))
    assert result is None
    assert radio.sent_direct == []


def test_custom_command_and_duration(tmp_path):
    bot, radio = make_bot(tmp_path)

    @bot.command("window", help="echo a window")
    async def window(ctx):
        await ctx.reply(ctx.duration_label(default_hours=6))

    asyncio.run(send_command(bot, "abc", "window 90m"))
    assert radio.sent_direct[-1][1] == "90m"


def test_channel_hook_and_filter(tmp_path):
    bot, _ = make_bot(tmp_path)
    seen = []
    bot.on_channel(lambda message: seen.append(message.text))

    channel = bot.config.channels[0]
    asyncio.run(bot.handle_channel(ChannelMessage(channel=channel, text="hello")))
    asyncio.run(bot.handle_channel(ChannelMessage(channel=ChannelSpec(7, "#other"), text="nope")))
    assert seen == ["hello"]


def test_custom_authorizer_overrides_config(tmp_path):
    bot, radio = make_bot(tmp_path)
    bot.authorizer = lambda sender, name: sender == "zzz"

    assert asyncio.run(send_command(bot, "abc", "ping")) is None
    assert asyncio.run(send_command(bot, "zzz", "ping")) is not None
    assert radio.sent_direct[-1][0] == "zzz"


def test_allowlist(tmp_path):
    bot, radio = make_bot(tmp_path, allowed_senders=("abc123",))
    assert asyncio.run(send_command(bot, "ffffff", "ping")) is None
    assert radio.sent_direct == []
    assert asyncio.run(send_command(bot, "abc123def", "ping")) is not None


def test_command_cooldown(tmp_path):
    bot, radio = make_bot(tmp_path)

    @bot.command("slow", cooldown=30)
    async def slow(ctx):
        await ctx.reply("ok")

    first = asyncio.run(send_command(bot, "abc", "slow"))
    second = asyncio.run(send_command(bot, "abc", "slow"))
    assert first is not None
    assert second is None
    assert radio.sent_direct[0] == ("abc", "ok")
    assert "rate limited" in radio.sent_direct[-1][1]


def test_builtins_can_be_disabled(tmp_path):
    config = make_config(tmp_path)
    bot = Bot(config, radio=FakeRadio(config), builtins=False)
    assert bot.router.commands == {}


def test_schedule_registration(tmp_path):
    bot, _ = make_bot(tmp_path)
    assert bot.every(60, lambda: None)
    assert bot.daily("05:30", lambda: None, tz="UTC")

    @bot.every(30)
    async def tick():
        pass

    @bot.daily("06:00", tz="UTC")
    async def daily():
        pass

    assert callable(tick)
    assert callable(daily)
    assert len(bot._schedules) == 4


def test_fallback_handles_non_command_text(tmp_path):
    bot, radio = make_bot(tmp_path)
    seen = []

    @bot.fallback
    async def guess(ctx):
        seen.append(ctx.args)
        await ctx.reply("got")

    assert asyncio.run(send_command(bot, "abc", "crane")) is not None
    assert seen == ["crane"]
    assert radio.sent_direct[-1] == ("abc", "got")


def test_run_async_accepts_integer_channel_indices(tmp_path):
    config = make_config(tmp_path, channels="0:#public")
    radio = FakeRadio(config)
    bot = Bot(config, radio=radio)

    async def go():
        task = asyncio.create_task(bot.run_async())
        await asyncio.sleep(0.05)
        bot.stop()
        await asyncio.wait_for(task, 2)

    asyncio.run(go())
    assert radio.connected is False
