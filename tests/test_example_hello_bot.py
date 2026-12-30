"""Keep the tutorial bot in examples/hello_bot.py working."""

from __future__ import annotations

import asyncio
import importlib.util
import time
from pathlib import Path

from meshcore_bot import ChannelMessage, ChannelSpec, FakeRadio
from meshcore_bot.testing import make_config, send_command


def _load_example():
    path = Path(__file__).resolve().parents[1] / "examples" / "hello_bot.py"
    spec = importlib.util.spec_from_file_location("hello_bot_example", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hello_bot_handles_channel_and_dm(tmp_path):
    hello = _load_example()
    config = make_config(tmp_path, prefix="HELLO")
    store = hello.open_store(tmp_path / "hello.sqlite3")
    radio = FakeRadio(config)
    bot = hello.build_bot(config, store, radio=radio)
    sender = "abc123def456"

    async def scenario():
        await bot.handle_channel(
            ChannelMessage(
                channel=ChannelSpec(1, "#test"),
                text="Alice: hello everyone",
                received_ts=int(time.time()) - 60,
            )
        )
        await send_command(bot, sender, "hello mesh")
        assert radio.sent_direct[-1] == (sender, "hello abc123 mesh")

        await send_command(bot, sender, "recent 1h")
        assert radio.sent_direct[-1][0] == sender
        assert "hello everyone" in radio.sent_direct[-1][1]

        await send_command(bot, sender, "stats")
        assert "1 message(s) stored (#test=1)" in radio.sent_direct[-1][1]

    try:
        asyncio.run(scenario())
    finally:
        store.close()
