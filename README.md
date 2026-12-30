# MeshCore Bot Framework

[![CI](https://github.com/CodePoweredByCoffee/meshcore-bot-framework/actions/workflows/ci.yml/badge.svg)](https://github.com/CodePoweredByCoffee/meshcore-bot-framework/actions/workflows/ci.yml)

A small, async-first framework for building polite MeshCore bots: one shared
radio connection, byte-budgeted replies, command routing, rate limiting,
scheduling, SQLite helpers, and a fake radio for hardware-free tests.

**Requirements:** Python 3.11+.

> The distribution and repository are `meshcore-bot-framework`; the Python import
> package is `meshcore_bot`.

## Quickstart

Get the example bot running offline first — no radio or `meshcore` install needed:

```bash
git clone https://github.com/CodePoweredByCoffee/meshcore-bot-framework.git
cd meshcore-bot-framework
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[mesh]"
python examples/hello_bot.py --demo
```

### Run it on your server with one shared companion node

The **broker** owns the serial radio once; any number of independent bot
processes connect to it over localhost. This is the recommended setup if you
want more than one bot on the same MeshCore node.

**Terminal 1 — radio broker** (the only process that touches the radio):

```bash
export MESHCORE_BROKER_LIVE=1
export MESHCORE_BROKER_CHANNELS=1:#general
meshcore-broker --transport serial --serial-port /dev/ttyUSB0 --port 41337 --live
```

**Terminal 2 — the example bot:**

```bash
export HELLO_BROKER_URL=127.0.0.1:41337
export HELLO_CHANNELS=1:#general
python examples/hello_bot.py
```

Now send a direct message to your MeshCore node:

- `hello mesh` — your own command
- `recent 1h` — stored channel messages from the last hour
- `stats` — stored message counts
- `commands` — help from the framework

> Windows PowerShell equivalents:
> `$env:MESHCORE_BROKER_LIVE="1"; $env:HELLO_BROKER_URL="127.0.0.1:41337"`
> and use `COM3` instead of `/dev/ttyUSB0`.

To add a second bot, give it a new env prefix (for example `NEWSBOT_*`), the same
`*_BROKER_URL`, and its own process. Stop or restart one without touching the
others.

**Single bot without the broker** (it owns the serial port directly):

```bash
export HELLO_TRANSPORT=serial
export HELLO_SERIAL_PORT=/dev/ttyUSB0
export HELLO_LIVE=1
python examples/hello_bot.py --live
```

For a permanent server install, see the systemd units in
[`deploy/systemd/`](deploy/systemd/) and the
[systemd guide](deploy/systemd/README.md).

## Install in your own project

To use the framework from an existing project, install the package directly from
GitHub (use the pinned release tag for reproducible builds):

```bash
pip install "meshcore-bot-framework[mesh] @ git+https://github.com/CodePoweredByCoffee/meshcore-bot-framework@v0.1.0"
```

Or track `main`, or omit `[mesh]` if you only need offline/FakeRadio use:

```bash
pip install "meshcore-bot-framework @ git+https://github.com/CodePoweredByCoffee/meshcore-bot-framework"
```

Then import from `meshcore_bot`:

```python
from meshcore_bot import Bot, BotConfig
```

## Learn by example

[`examples/hello_bot.py`](examples/hello_bot.py) is a complete bot meant to be
read top to bottom. It:

- loads config from `HELLO_*` environment variables,
- stores channel messages in SQLite with its own schema,
- answers `hello`, `recent`, and `stats` DM commands,
- prunes old rows on an hourly schedule,
- runs offline with `--demo` using `FakeRadio`.

Follow the guided tour in [`examples/HELLO_BOT.md`](examples/HELLO_BOT.md) for a
line-by-line explanation and a checklist for turning it into your own bot.

For the internals behind the scenes — radio → bot queues → router → replier →
broker — read [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Your first bot

```python
import sys

from meshcore_bot import Bot, BotConfig

config = BotConfig.from_env("MYBOT")
bot = Bot(config)


@bot.command("ping", help="health check")
async def ping(ctx):
    await ctx.reply("pong")


@bot.on_channel
def remember(message):
    print(message.channel, message.text)


if __name__ == "__main__":
    bot.run(live="--live" in sys.argv)
```

Point it at your server's broker (recommended) and run it:

```bash
export MYBOT_BROKER_URL=127.0.0.1:41337
python mybot.py
```

Or let this single bot own a serial radio directly (both live gates required):

```bash
export MYBOT_TRANSPORT=serial
export MYBOT_SERIAL_PORT=/dev/ttyUSB0
export MYBOT_LIVE=1
python mybot.py --live
```

With no radio configured, the default `stdout` transport prints outbound
messages to the console; it is send-only and cannot receive messages. Use
`--demo`/`FakeRadio` for interactive offline testing.

## How to use the framework

### Concepts

| Concept | What it does |
| --- | --- |
| `BotConfig` | Env-driven plumbing: channels, transport, byte budget, allowlist |
| `Radio` | `MeshCoreRadio` (hardware), `BrokerRadio` (shared), `FakeRadio` / `StdoutRadio` (offline) |
| `Bot` | Optional lifecycle shell: queues, built-in `commands`/`ping`, scheduling |
| `Replier` | Chunk, trim, pace, budget, and send; returns a `SendReceipt` |
| `CommandRouter` | `@bot.command` decorators, aliases, help, per-command limits |
| `Context` | The DM being handled, plus `reply()` and `duration()` |
| `ChannelContext` | A public-channel command, with a budgeted channel `reply()` |
| `chunk_text` | Byte-safe wrapping with `n/m` prefixes |
| `SqliteStore` | Thin SQLite wrapper; you own the schema |
| `DailySchedule` | Next wall-clock run in a named time zone |

### Messages

```python
ChannelMessage(channel=ChannelSpec(1, "#chat"), text="hello", sent_ts=...)
DirectMessage(sender="abc123def456", text="ping", sender_name="Ana")
```

Channel messages are anonymous in MeshCore; `sender` is usually empty.

### Replies

```python
@bot.command("digest", help="recent summary", cooldown=30, per_hour=6)
async def digest(ctx):
    window = ctx.duration(default_hours=6, max_hours=48)
    await ctx.reply(f"last {format_duration(window)}: ...")
```

`ctx.reply()` goes only to the person who sent the DM. To send to a channel you
must opt in with `ALLOW_CHANNEL_REPLIES=1` and call `ctx.reply_channel(index, ...)`
(or use a `@bot.public_command`, whose `ctx.reply()` targets that channel). All
of these go through `Replier`, so replies are still byte-chunked, paced, and
counted against the hourly airtime budget.

### Commands

```python
@bot.command(
    "digest",
    aliases=("recent",),
    help="recent summary",
    cooldown=30,       # seconds per sender
    per_hour=6,        # calls per sender per hour
)
async def digest(ctx):
    await ctx.reply(ctx.args or "no arguments")
```

- Commands resolve from the first word, case-insensitively, after stripping
  leading `!`, `.`, or `/`.
- Unknown DMs reply with help unless `SILENT_UNKNOWN=1`.
- `@bot.public_command(...)` registers commands for `COMMAND_CHANNELS` only.
- `@bot.fallback` handles non-command DM text (useful for games).

### Listen to a channel

```python
@bot.on_channel
def remember(message):
    store.execute(
        "INSERT OR IGNORE INTO messages (ts, text) VALUES (?, ?)",
        (message.received_ts, message.text),
    )
```

The bot only receives channels listed in `BotConfig.channels` unless
`OBSERVE_ALL_CHANNELS=1`. See `examples/hello_bot.py` for a complete store.

### Schedule a job

```python
@bot.every(900)
async def poll():
    ...

@bot.daily("05:30", tz="UTC")
async def report():
    ...
```

`every` runs after each interval. `daily` uses `zoneinfo` and picks the next
occurrence. Both forms also accept a function directly:
`bot.every(900, poll)` / `bot.daily("05:30", report, tz="UTC")`.

### Test without hardware

```python
import asyncio

from meshcore_bot import Bot, FakeRadio
from meshcore_bot.testing import make_config, send_command

config = make_config(tmp_path)
radio = FakeRadio(config)
bot = Bot(config, radio=radio)

asyncio.run(send_command(bot, "abc123def456", "ping"))
assert radio.sent_direct == [("abc123def456", "pong")]
```

`FakeRadio.emit_channel()` and `emit_direct()` drive the same handlers as the real
radio. `on_send=` lets a REPL print what would go out, and `make_config` gives
you a fast offline config with no pacing and a generous budget.

## Sharing one radio between bots

A serial device has one owner. Run the broker once, then point every bot at it:

```bash
meshcore-broker --transport serial --serial-port /dev/ttyUSB0 --port 41337 --live
```

```dotenv
# each bot
MYBOT_BROKER_URL=127.0.0.1:41337
```

The broker:

- fans channel and DM events out to every connected bot;
- serializes all sends so bots cannot interleave radio commands;
- owns the RF live gate (`--live` plus `MESHCORE_BROKER_LIVE=1`);
- tracks announced bots/commands for the shared `bots` command;
- paces and deduplicates operator error notices.

Bots remain independent processes: stop one without touching the others. See
[`deploy/systemd/`](deploy/systemd/) for a broker + example-bot unit layout.

> **Security:** the broker protocol is unauthenticated newline-delimited JSON
> over TCP. Keep the default `--bind 127.0.0.1` and reach it only locally or over
> a private tunnel/VPN. Do not bind it to `0.0.0.0` or expose port `41337` to the
> internet: anyone who can connect to the broker can transmit on your radio.

## Configuration

`BotConfig.from_env(prefix="MYBOT")` reads `MYBOT_*` environment variables.

### Transport and radio

| Variable | Default | Meaning |
| --- | --- | --- |
| `MYBOT_BROKER_URL` | empty | `host:port` of `meshcore-broker`; overrides direct radio |
| `MYBOT_TRANSPORT` | `stdout` | `stdout` (print sends), `mock` (in-memory), `serial`, `tcp` |
| `MYBOT_SERIAL_PORT` | `COM3` / `/dev/ttyUSB0` | Companion serial port |
| `MYBOT_SERIAL_BAUD` | `115200` | Serial baud |
| `MYBOT_TCP_HOST` / `_PORT` | `127.0.0.1` / `4000` | TCP companion |
| `MYBOT_LIVE` | `0` | Second half of the live gate for direct serial/TCP |

### Channels and access

| Variable | Default | Meaning |
| --- | --- | --- |
| `MYBOT_CHANNELS` | `1:#general` | Comma-separated `index:name` channels to observe |
| `MYBOT_COMMAND_CHANNELS` | empty | Channel indices where `@bot.public_command` works |
| `MYBOT_OBSERVE_ALL_CHANNELS` | `0` | Receive hooks for every channel, even unlisted ones |
| `MYBOT_ALLOW_CHANNEL_REPLIES` | `0` | Allow channel sends through `Replier` |
| `MYBOT_ALLOWED_SENDERS` | anyone | Comma-separated prefixes or contact names |

### Replies and airtime

| Variable | Default | Meaning |
| --- | --- | --- |
| `MYBOT_CHUNK_BYTES` | `150` | Byte limit per chunk, including `n/m`; hard max 160 |
| `MYBOT_MAX_REPLY_CHUNKS` | `3` | Maximum chunks per logical reply |
| `MYBOT_CHUNK_DELAY_SECONDS` | `5` | Pacing between chunks |
| `MYBOT_CHUNKS_PER_HOUR` | `30` | Global rolling hourly chunk budget |
| `MYBOT_CHUNK_NUMBERING` | `1` | Add `n/m ` prefixes to multi-chunk replies |

### Identity, logging, and app behavior

| Variable | Default | Meaning |
| --- | --- | --- |
| `MYBOT_NAME` | lowercase prefix (`mybot`) | Bot name used in `bots`/`about` and errors |
| `MYBOT_OPERATOR` | empty | Recipient for error notices (`report_error`) |
| `MYBOT_SILENT_UNKNOWN` | `0` | Ignore unknown DMs instead of replying with help |
| `MYBOT_INBOX_SIZE` | `100` | Max queued channel/DM messages before dropping |
| `MYBOT_DATA_DIR` | `./data` | App data directory |
| `MYBOT_LOG_LEVEL` | `INFO` | Logging level |

App-specific variables (API keys, windows, word lists) stay in your app; use
`env_str`, `env_int`, `env_bool`, and `env_float` with the same prefix.

## Safety defaults

- **DM-only** by default: `Replier.channel()` refuses unless
  `ALLOW_CHANNEL_REPLIES=1`; public channel commands obey the same gate.
- **Live RF requires both** `--live` and `<PREFIX>_LIVE=1`; nothing transmits otherwise.
- **Fail closed**: replies stop at the first radio error; no tight retry loop.
- **Airtime budget**: a global hourly chunk cap applies to every reply.
- **Byte-safe**: all outbound text is trimmed and chunked to fit MeshCore limits.
- **No sends during connect**: `MeshCoreRadio` never transmits while loading contacts.

## API surface

```python
from meshcore_bot import (
    Bot, BotConfig, Context, ChannelContext, CommandRouter, CommandSpec,
    ChannelMessage, ChannelSpec, Chunk, Contact, DirectMessage, SendReceipt,
    Radio, MeshCoreRadio, BrokerRadio, FakeRadio, StdoutRadio, RadioBroker,
    RadioError, Replier, ChunkBudget, RateLimiter,
    SqliteStore, DailySchedule, parse_hhmm,
    chunk_text, fit_to_budget, one_line, ascii_safe, visible_len,
    parse_duration, format_duration,
    configure_logging, parse_channels, serial_port_present,
)
```

## Development

```bash
git clone https://github.com/CodePoweredByCoffee/meshcore-bot-framework.git
cd meshcore-bot-framework
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev,mesh]"

pytest
ruff check src tests examples
mypy src examples
```

The test suite is offline and does not require `meshcore`. CI runs the same
checks on Python 3.11, 3.12, and 3.13 and smoke-tests the quickstart demo.

## Why

MeshCore is a LoRa mesh with 160-byte messages and expensive airtime. A useful bot
has to get a lot of small things right:

- never split a UTF-8 character or exceed the firm limit;
- listen and reply on one connection;
- pace replies and cap chunks per hour;
- avoid blasting shared channels;
- run without a radio in tests;
- keep secrets and live transmission behind explicit gates;
- run multiple independent bots on one companion node.

This framework packages those lessons into one tested surface.

## Design notes

- One connection owns the radio; listening and sending share it.
- Radio callbacks are cheap: the bot queues messages and processes them
  sequentially, so a slow handler cannot block the dispatcher.
- The framework has no opinion about storage beyond a thin SQLite wrapper.
- The `Bot` shell is optional. `Replier`, `CommandRouter`, and `MeshCoreRadio`
  can be composed by hand.
- See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full guided tour.

## License

MIT. See [LICENSE](LICENSE).
