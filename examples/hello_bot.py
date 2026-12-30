"""A small, complete example bot you can read top to bottom.

Run it offline, with a fake radio::

    python examples/hello_bot.py --demo

Run it against a real radio (the double live gate needs both):

    HELLO_TRANSPORT=serial HELLO_SERIAL_PORT=/dev/ttyUSB0 HELLO_LIVE=1 \
        python examples/hello_bot.py --live

Or point it at the shared broker, which owns the radio for one or many bots::

    HELLO_BROKER_URL=127.0.0.1:41337 python examples/hello_bot.py

See ``examples/HELLO_BOT.md`` for a guided tour of each part.
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

from meshcore_bot import (
    Bot,
    BotConfig,
    ChannelMessage,
    ChannelSpec,
    FakeRadio,
    SqliteStore,
    format_duration,
)
from meshcore_bot.testing import send_command

# The bot owns its own schema; the framework only supplies SqliteStore.
SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    id            INTEGER PRIMARY KEY,
    channel_index INTEGER NOT NULL,
    channel_name  TEXT    NOT NULL,
    text          TEXT    NOT NULL,
    sender        TEXT    NOT NULL DEFAULT '',
    received_ts   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_seen_received ON seen(received_ts);
"""


def open_store(path: Path | str) -> SqliteStore:
    store = SqliteStore(path)
    store.migrate(SCHEMA)
    return store


def save_message(store: SqliteStore, message: ChannelMessage) -> None:
    store.execute(
        "INSERT INTO seen (channel_index, channel_name, text, sender, received_ts) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            message.channel.index,
            message.channel.name,
            message.text,
            message.sender,
            message.received_ts or int(time.time()),
        ),
    )
    store.commit()


def build_bot(config: BotConfig, store: SqliteStore, *, radio=None) -> Bot:
    """Create the bot and register its handlers.

    Keeping construction in one function lets tests build the same bot with a
    FakeRadio and temp database as production builds with a real radio.
    """

    bot = Bot(config, store=store, radio=radio)

    # -- inbound channel messages -----------------------------------------

    @bot.on_channel
    def remember(message: ChannelMessage) -> None:
        """Every channel listed in config.channels arrives here."""
        save_message(store, message)

    # -- DM commands -------------------------------------------------------

    @bot.command("hello", help="say hello")
    async def hello(ctx) -> None:
        name = ctx.message.sender_name or ctx.sender[:6]
        extra = f" {ctx.args}" if ctx.args else ""
        await ctx.reply(f"hello {name}{extra}")

    @bot.command(
        "recent",
        help="latest stored channel messages in a time window (e.g. 6h)",
        cooldown=10,
        per_hour=20,
    )
    async def recent(ctx) -> None:
        window = ctx.duration(default_hours=6, max_hours=48)
        since = int(time.time()) - window
        rows = store.query(
            "SELECT channel_name, text FROM seen "
            "WHERE received_ts >= ? ORDER BY received_ts DESC LIMIT 20",
            (since,),
        )
        label = format_duration(window)
        if not rows:
            await ctx.reply(f"no channel messages in the last {label}")
            return
        lines = [f"{row['channel_name']}: {row['text']}" for row in rows]
        await ctx.reply(
            f"latest {len(rows)} message(s) in the last {label}: {' | '.join(lines)}"
        )

    @bot.command("stats", help="count stored channel messages")
    async def stats(ctx) -> None:
        total_row = store.query_one("SELECT COUNT(*) AS total FROM seen")
        total = int(total_row["total"]) if total_row else 0
        channels = store.query(
            "SELECT channel_name, COUNT(*) AS n FROM seen "
            "GROUP BY channel_name ORDER BY channel_name"
        )
        detail = ", ".join(
            f"{row['channel_name']}={row['n']}" for row in channels
        ) or "none"
        await ctx.reply(f"{total} message(s) stored ({detail})")

    # -- scheduled maintenance --------------------------------------------

    @bot.every(3600)
    async def prune() -> None:
        cutoff = int(time.time()) - 7 * 86400
        store.execute("DELETE FROM seen WHERE received_ts < ?", (cutoff,))
        store.commit()

    return bot


async def run_demo() -> None:
    """Exercise the same handlers a real radio would drive, with no hardware."""

    with tempfile.TemporaryDirectory() as tmp:
        config = BotConfig.from_env(
            "HELLO", channels="1:#general", data_dir=tmp
        ).with_overrides(
            transport="stdout",
            chunk_delay_seconds=0.0,
            chunks_per_hour=100,
        )
        radio = FakeRadio(
            config,
            on_send=lambda target, text: print(f"   -> {target}: {text}"),
        )
        store = open_store(Path(tmp) / "hello.sqlite3")
        try:
            bot = build_bot(config, store, radio=radio)
            now = int(time.time())

            print("1. Channel messages arrive and are stored by @bot.on_channel")
            for text in ("Alice: hello everyone", "Bob: the repeater is up"):
                print(f"   channel <- {text}")
                await bot.handle_channel(
                    ChannelMessage(
                        channel=ChannelSpec(1, "#general"),
                        text=text,
                        received_ts=now - 60,
                    )
                )

            print("2. A DM asks for recent messages: 'recent 1h'")
            print("   DM <- recent 1h")
            await send_command(bot, "abc123def456", "recent 1h")

            print("3. A DM asks for counts: 'stats'")
            print("   DM <- stats")
            await send_command(bot, "abc123def456", "stats")

            print("4. A DM asks for help: 'hello mesh' and 'commands'")
            print("   DM <- hello mesh")
            await send_command(bot, "abc123def456", "hello mesh")
            print("   DM <- commands")
            await send_command(bot, "abc123def456", "commands")
        finally:
            store.close()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--demo" in args:
        asyncio.run(run_demo())
        return 0

    config = BotConfig.from_env("HELLO")
    store = open_store(config.data_dir / "hello.sqlite3")
    bot = build_bot(config, store)
    try:
        bot.run(live="--live" in args)
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
