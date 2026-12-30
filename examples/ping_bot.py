"""Minimal live bot: DM 'ping' and get 'pong'.

Configuration comes from the environment (see README):

    PINGBOT_TRANSPORT=serial
    PINGBOT_SERIAL_PORT=COM5
    PINGBOT_LIVE=1

    python examples/ping_bot.py --live

Nothing is transmitted until both the flag and the environment variable are set.
"""

import sys

from meshcore_bot import Bot, BotConfig

config = BotConfig.from_env("PINGBOT", channels="")
bot = Bot(config)


@bot.command("hello", help="say hello")
async def hello(ctx):
    await ctx.reply(f"hello {ctx.sender[:6]}")


if __name__ == "__main__":
    bot.run(live="--live" in sys.argv)
