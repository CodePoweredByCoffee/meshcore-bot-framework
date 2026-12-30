"""Run a bot without a radio. No meshcore install required.

    python examples/offline_demo.py
"""

import asyncio

from meshcore_bot import Bot, BotConfig, DirectMessage, FakeRadio


async def main() -> None:
    config = BotConfig.from_env("DEMO", channels="1:#test").with_overrides(
        transport="stdout", chunk_delay_seconds=0.0
    )
    radio = FakeRadio(config, on_send=lambda target, text: print(f"-> {target}: {text}"))
    bot = Bot(config, radio=radio)

    @bot.command("echo", help="repeat your text")
    async def echo(ctx):
        await ctx.reply(ctx.args or "(nothing to echo)")

    await bot.handle_direct(DirectMessage(sender="abc123def456", text="echo hello mesh"))
    await bot.handle_direct(DirectMessage(sender="abc123def456", text="help"))


if __name__ == "__main__":
    asyncio.run(main())
