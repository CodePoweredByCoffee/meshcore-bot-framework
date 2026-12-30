# MeshCore Bot Framework

A small, async-first framework for building polite MeshCore bots.

It gives you the parts every bot needs — one radio connection, byte-budgeted
replies, DM and channel transports, command routing, rate limiting, scheduling,
SQLite helpers, and a fake radio — so you can spend your time on the part that is
actually yours.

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

## Install

```bash
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .
```

For live hardware:

```bash
pip install -e '.[mesh]'
```

Python 3.11+.

> The distribution and repository are named `meshcore-bot-framework`; the Python
> import package is `meshcore_bot`.

## Your first bot

```python
from meshcore_bot import Bot, BotConfig

config = BotConfig.from_env(prefix="MYBOT", channels="1:#chat")
bot = Bot(config)

@bot.command("ping", help="health check")
async def ping(ctx):
    await ctx.reply("pong")

@bot.on_channel
def remember(message):
    print(message.channel, message.text)

if __name__ == "__main__":
    bot.run()
```

Set `MYBOT_TRANSPORT=serial` and `MYBOT_LIVE=1`, then run the module with
`--live` when you are ready to transmit.

## Run the offline demo

```bash
python examples/offline_demo.py
```

No radio and no `meshcore` install required.

## Learn from a complete example bot

[`examples/hello_bot.py`](examples/hello_bot.py) is a small bot you can read top
to bottom: it stores channel messages in SQLite, answers `hello` / `recent` /
`stats` DMs, and prunes old rows hourly. Run it with no hardware:

```bash
python examples/hello_bot.py --demo
```

Then follow the guided tour in [`examples/HELLO_BOT.md`](examples/HELLO_BOT.md)
to turn it into your own bot and point it at the shared broker.

## Concepts

| Concept | What it does |
| --- | --- |
| `BotConfig` | Env-driven plumbing: channels, transport, byte budget, allowlist |
| `Radio` | `MeshCoreRadio` for hardware, `FakeRadio` for tests and simulation |
| `Bot` | Optional lifecycle shell: queues, built-in `help`/`ping`, scheduling |
| `Replier` | Chunk, trim, pace, budget, and send; returns a `SendReceipt` |
| `CommandRouter` | `@bot.command` decorators, aliases, help, per-command limits |
| `Context` | The DM being handled, plus `reply()` and `duration()` |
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
must opt in with `allow_channel_replies=True` and call `ctx.reply_channel(index, ...)`.

## Recipes

### Listen to a channel

```python
@bot.on_channel
def store(message):
    db.execute(
        "INSERT OR IGNORE INTO messages (ts, text) VALUES (?, ?)",
        (message.received_ts, message.text),
    )
```

The bot only receives channels listed in `BotConfig.channels`.

### Schedule a job

```python
@bot.every(900)
async def poll():
    ...

@bot.daily("05:30", report, tz="UTC")
async def report():
    ...
```

`every` runs after each interval. `daily` uses `zoneinfo` and picks the next
occurrence.

### Test without hardware

```python
from meshcore_bot import Bot, FakeRadio
from meshcore_bot.testing import make_config, send_command

config = make_config(tmp_path)
radio = FakeRadio(config)
bot = Bot(config, radio=radio)

await send_command(bot, "abc123", "ping")
assert radio.sent_direct == [("abc123", "pong")]
```

`FakeRadio.emit_channel()` and `emit_direct()` drive the same handlers as the real
radio. `on_send=` lets a REPL print what would go out.

## Sharing one radio between bots

A serial device has one owner. Run the broker once, then point every bot at it:

```bash
meshcore-broker --transport serial --serial-port /dev/ttyUSB0 --port 41337 --live
```

```dotenv
# each bot
MYBOT_BROKER_URL=127.0.0.1:41337
```

The broker fans channel and DM events out to all clients, serializes sends, and
owns the RF live gate. Bots remain independent processes: stop one without
touching the others. See [`deploy/systemd/`](deploy/systemd/) for a two-unit
layout (broker plus an example bot).

## Configuration

`BotConfig.from_env(prefix="MYBOT")` reads, in order:

| Variable | Default | Meaning |
| --- | --- | --- |
| `MYBOT_CHANNELS` | `1:#general` | Comma-separated `index:name` |
| `MYBOT_TRANSPORT` | `stdout` | `stdout`, `mock`, `serial`, `tcp` |
| `MYBOT_SERIAL_PORT` | `COM3` / `/dev/ttyUSB0` | Companion port |
| `MYBOT_SERIAL_BAUD` | `115200` | Serial baud |
| `MYBOT_TCP_HOST` / `_PORT` | `127.0.0.1` / `4000` | TCP companion |
| `MYBOT_LIVE` | `0` | Second half of the live gate |
| `MYBOT_BROKER_URL` | empty | `host:port` of `meshcore-broker`; overrides direct radio |
| `MYBOT_CHUNK_BYTES` | `150` | Includes `n/m`; hard max 160 |
| `MYBOT_MAX_REPLY_CHUNKS` | `3` | Airtime cap per reply |
| `MYBOT_CHUNK_DELAY_SECONDS` | `5` | Pacing between chunks |
| `MYBOT_CHUNKS_PER_HOUR` | `30` | Global rolling budget |
| `MYBOT_ALLOWED_SENDERS` | anyone | Prefixes or contact names |
| `MYBOT_ALLOW_CHANNEL_REPLIES` | `0` | Channel sends are off by default |
| `MYBOT_DATA_DIR` | `./data` | App data |
| `MYBOT_LOG_LEVEL` | `INFO` | Logging |

## Safety defaults

- DM-only: `Replier.channel()` refuses unless `allow_channel_replies` is set.
- Live RF requires both `--live` and `<PREFIX>_LIVE=1`.
- Replies stop at the first radio error; no tight retry loop.
- A global hourly chunk budget caps every bot built on `Replier`.
- `MeshCoreRadio` never sends during `connect()` or contact loading.

## API surface

```python
from meshcore_bot import (
    Bot, BotConfig, Context, CommandRouter, CommandSpec,
    ChannelMessage, ChannelSpec, Chunk, Contact, DirectMessage, SendReceipt,
    Radio, MeshCoreRadio, FakeRadio, RadioError, BrokerRadio, RadioBroker,
    Replier, ChunkBudget, RateLimiter,
    SqliteStore, DailySchedule, parse_hhmm,
    chunk_text, fit_to_budget, one_line, ascii_safe, visible_len,
    parse_duration, format_duration,
    configure_logging, parse_channels, serial_port_present,
)
```

## Development

```bash
pytest
ruff check src tests
```

The test suite is offline and does not require `meshcore`.

## Design notes

- See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for a guided tour of how the
  pieces fit together.
- One connection owns the radio; listening and sending share it.
- Radio callbacks are cheap: the bot queues messages and processes them
  sequentially, so a slow handler cannot block the dispatcher.
- The framework has no opinion about storage beyond a thin SQLite wrapper.
- The `Bot` shell is optional. `Replier`, `CommandRouter`, and `MeshCoreRadio`
  can be composed by hand.

## License

MIT. See [LICENSE](LICENSE).
