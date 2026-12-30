# MeshCore Bot Framework

**Status:** v0.1.0 — core framework built, tested, and validated in production bots,
with a complete tutorial bot in `examples/hello_bot.py`.
**Repo:** `meshcore-bot-framework`
**Distribution:** `meshcore-bot-framework`
**Import:** `meshcore_bot`

## One-liner

A small, async-first framework for building polite MeshCore bots: one radio
connection shared by many bot processes, byte-budgeted replies, DM and channel
transports, a command router, rate limiting, scheduling, SQLite helpers, and a
fake radio for hardware-free tests.

## Why a framework

Every serious MeshCore bot re-solves the same plumbing:

1. MeshCore's 160-byte text limit and UTF-8 boundaries.
2. Channel vs. direct-message sends.
3. One shared radio connection for listening and replying.
4. Pacing, hourly budgets, and per-user cooldowns.
5. Env-driven config with safe live guards.
6. Test doubles that do not need a radio.
7. Scheduling a daily or interval job.
8. Command parsing and help text.
9. Sharing a single companion node between independent bots.

This project packages those primitives into one tested surface so bot authors
can focus on their own domain logic.

## Design principles

1. **Transport-agnostic.** A `Radio` protocol with `MeshCoreRadio` for hardware,
   `BrokerRadio` for a shared radio, and `FakeRadio` for tests/simulation.
2. **Async-first.** No nested `asyncio.run`; one event loop owns the radio.
3. **Batteries included, framework optional.** Use the `Bot` class for a quick
   start, or just `chunk_text`, `Replier`, and `MeshCoreRadio` directly.
4. **Byte budget is a type.** Every outbound message goes through `chunk_text` and
   `fit_to_budget`; `Replier` enforces chunk count, pacing, and hourly airtime.
5. **Safe by default.** DM-only unless channel replies are explicitly enabled; live
   RF is double-gated; unknown commands get help, not silence.
6. **Testable by construction.** `FakeRadio.emit_direct()` and `emit_channel()`
   drive the exact same handlers as hardware.
7. **No hidden globals.** Config is passed in; no module-level singleton.
8. **Small modules.** A reader can understand one file at a time.

## Public API sketch

```python
from meshcore_bot import Bot, BotConfig

config = BotConfig.from_env(prefix="MYBOT", channels="1:#chat")
bot = Bot(config)

@bot.command("ping", help="health check")
async def ping(ctx):
    await ctx.reply("pong")

@bot.on_channel
def remember(message):
    ...  # message.channel, message.text, message.sent_ts

@bot.every(60)
async def poll():
    ...

if __name__ == "__main__":
    bot.run()
```

## Module map

| Module | Responsibility |
| --- | --- |
| `models.py` | `ChannelSpec`, `ChannelMessage`, `DirectMessage`, `Contact`, `Chunk`, `SendReceipt` |
| `text.py` | `one_line`, `chunk_text`, `fit_to_budget`, `ascii_safe` |
| `duration.py` | `parse_duration`, `format_duration` |
| `config.py` | `BotConfig`, channel parsing, env prefixing, live guard, logging |
| `limits.py` | `RateLimiter`, `ChunkBudget` |
| `radio.py` | `Radio` protocol, `MeshCoreRadio`, `FakeRadio`, `RadioError`, `build_radio` |
| `broker.py` | `RadioBroker` server and `BrokerRadio` client for one-owner/many-bots |
| `reply.py` | `Replier`: chunk, pace, cap, budget, fail-closed |
| `router.py` | `CommandRouter`, `Context`, `ChannelContext`, `CommandSpec` |
| `bot.py` | `Bot`: lifecycle, queues, built-in help/ping, scheduling |
| `listing.py` | Shared `commands`/`bots`/`about` discovery across stacked bots |
| `relay.py` | Optional repeater telemetry watcher and SQLite history |
| `store.py` | `SqliteStore`: connect, migrate, query, transaction |
| `schedule.py` | `next_daily_run`, `DailySchedule` |
| `testing.py` | Config and message builders for test suites |
| `cli.py` | Shared `--live`, `--transport`, `--data-dir` handling |

## Contracts

### Text

- `chunk_text(text, limit=150)` returns `Chunk`s whose encoded size never exceeds
  `limit` (hard cap 160).
- A single chunk has no prefix; multiple chunks are `n/m ` prefixed.
- `fit_to_budget` trims on a word boundary and never splits a code point.

### Replier

- Trims to `max_reply_chunks * (chunk_bytes - 8)`.
- Enforces a rolling `chunks_per_hour` global budget.
- Paces chunks by `chunk_delay_seconds`.
- Stops on the first radio error; no retry loop beyond the radio's own.
- Refuses channel sends unless `allow_channel_replies` is true.

### Router

- Commands are resolved from the first word, case-insensitively, after stripping
  leading `!`, `.`, or `/`.
- Aliases are first-class.
- Per-command `cooldown` and `per_hour` are opt-in and keyed by sender.
- Unknown commands are routed to help by the `Bot`, not by the router.

### Radio

- One `connect()`, one `disconnect()`; listen and send share the connection.
- `on_channel` / `on_direct` register handlers before `connect()`.
- Handlers may be sync or async; async handlers are scheduled and exceptions logged.
- `send_direct` uses MeshCore's retry path but never floods beyond two attempts.

### Broker

- Newline-delimited JSON over TCP, default `127.0.0.1:41337`.
- The broker owns the single radio connection and serializes all sends.
- Events are fanned out to every connected bot; each bot filters what it handles.
- Clients reconnect automatically with backoff.

## Configuration

`BotConfig.from_env(prefix="MYBOT")` reads:

| Variable | Default |
| --- | --- |
| `MYBOT_CHANNELS` | `1:#general` |
| `MYBOT_TRANSPORT` | `stdout` |
| `MYBOT_SERIAL_PORT` | `COM3` / `/dev/ttyUSB0` |
| `MYBOT_SERIAL_BAUD` | `115200` |
| `MYBOT_TCP_HOST` / `_PORT` | `127.0.0.1` / `4000` |
| `MYBOT_LIVE` | `0` |
| `MYBOT_BROKER_URL` | empty (`host:port` of `meshcore-broker`) |
| `MYBOT_CHUNK_BYTES` | `150` |
| `MYBOT_MAX_REPLY_CHUNKS` | `3` |
| `MYBOT_CHUNK_DELAY_SECONDS` | `5` |
| `MYBOT_CHUNKS_PER_HOUR` | `30` |
| `MYBOT_ALLOWED_SENDERS` | anyone |
| `MYBOT_ALLOW_CHANNEL_REPLIES` | `0` |
| `MYBOT_DATA_DIR` | `./data` |
| `MYBOT_LOG_LEVEL` | `INFO` |

App-specific variables (API keys, windows, word lists) stay in the app.

## Testing strategy

- Chunker: bytes, UTF-8, long tokens, prefixes.
- Duration: units, clamping, labels.
- Config: env prefix, channel parsing, allowlist, live guard.
- Limits: cooldown, hourly cap, rolling budget.
- Router: resolve, aliases, dispatch, cooldown, help.
- Radio: fake emit -> handler, recording sends.
- Bot: ping/help, allowlist, channel hooks, DM end-to-end.
- Broker: fan-out, serialized sends, reconnect, central error bus.
- Relay: telemetry parsing, retries, path reset.
- Schedule: next run across midnight and time zones.
- All tests offline; no `meshcore` install required.

## Non-goals

- No LLM client, news ingestion, or word game logic.
- No web UI, database schema opinions, or plugin marketplace.
- No guarantee of message delivery beyond MeshCore's own semantics.
- No Meshtastic bridge.

## Risks and mitigations

| Risk | Mitigation |
| --- | --- |
| Over-abstraction | Every abstraction has real consumers before it lands |
| Radio callback reentrancy | Bot queues events and processes sequentially |
| Airtime abuse | Replier budget + opt-in per-command limits |
| Silent failures | Exceptions logged; send receipts returned |
| Version churn | Small public surface, semantic versioning, examples as contracts |
