# How MeshCore Bot Framework Works

This is a guided tour of the code, from a radio packet arriving to a reply going
back out. Read it alongside the modules in `src/meshcore_bot/`.

## The big picture

```
MeshCore radio / serial / TCP
        |
        v
   Radio (MeshCoreRadio, BrokerRadio, FakeRadio)
        |  on_channel / on_direct
        v
      Bot queues (one worker each, sequential)
        |
        +-- channel hooks (@bot.on_channel)
        +-- public channel commands (@bot.public_command)
        +-- DM command router (@bot.command / fallback)
                    |
                    v
                 Context.reply()
                    |
                    v
                 Replier
       chunk -> trim -> budget -> pace -> send
                    |
                    v
                 SendReceipt
```

When several bots share one companion node:

```
serial device --> RadioBroker (one process, one MeshCoreRadio)
                      |  TCP newline-delimited JSON on 127.0.0.1:41337
        +-------------+-------------+
   BrokerRadio    BrokerRadio   BrokerRadio
     Bot A          Bot B          Bot C
```

## Core modules

| Module | Job |
| --- | --- |
| `models.py` | Plain data types (`ChannelMessage`, `DirectMessage`, `Chunk`, `SendReceipt`, ...) |
| `config.py` | `BotConfig`: env variables, channels, live gate, allowlist |
| `text.py` | Byte-safe chunking and trimming for MeshCore's 160-byte limit |
| `limits.py` | `RateLimiter` (per-sender cooldown/hourly) and `ChunkBudget` (global airtime) |
| `radio.py` | `Radio` protocol, `MeshCoreRadio` hardware adapter, `FakeRadio` / `StdoutRadio` offline radios |
| `broker.py` | `RadioBroker` server and `BrokerRadio` client |
| `reply.py` | `Replier`: the only safe path for outbound text |
| `router.py` | `CommandRouter`, `Context`, `ChannelContext`, parsing helpers |
| `bot.py` | `Bot`: lifecycle, queues, built-in commands, scheduling |
| `listing.py` | Shared `commands` / `bots` / `about` across stacked bots |
| `relay.py` | Optional repeater telemetry watcher + SQLite history |
| `store.py` | Thin SQLite helper |
| `schedule.py` | `DailySchedule` using `zoneinfo` |
| `duration.py` | `90m` / `6h` / `2d` parsing and formatting |
| `testing.py` | Helpers for hardware-free bot tests |
| `cli.py` | Shared CLI flags for bot entrypoints |

## 1. Configuration

`BotConfig.from_env(prefix="MYBOT")` reads `MYBOT_*` environment variables and
validates them. The prefix is per bot so several bots can share one environment.

Key safety rule: `require_live(requested)` demands **both** the `--live` CLI flag
and `<PREFIX>_LIVE=1` before a direct serial/TCP radio may transmit. A broker
client skips this check because the broker owns the live gate.

## 2. Radio abstraction

`Radio` is a `Protocol`. `MeshCoreRadio` wraps the `meshcore` package (imported
lazily so tests do not need it). `FakeRadio` records sends and lets tests call
`emit_channel()` / `emit_direct()`.

`MeshCoreRadio.connect()` subscribes to channel and DM events, preloads contacts,
starts the message fetcher, and wraps the underlying command sender in an
`asyncio.Lock` because MeshCore's command/response protocol cannot handle two
concurrent commands on one connection.

`build_radio(config)` picks `BrokerRadio` when `BROKER_URL` is set,
`StdoutRadio` for `TRANSPORT=stdout` (prints outbound messages, send-only),
`FakeRadio` for `TRANSPORT=mock`, and otherwise `MeshCoreRadio`.

## 3. The radio broker (multiple bots, one node)

`RadioBroker` owns the single `MeshCoreRadio`:

- listens on TCP (default `127.0.0.1:41337`);
- broadcasts every `ChannelMessage` / `DirectMessage` as JSON to all clients;
- serializes all sends with `_send_lock`;
- tracks each bot's announced commands (`announce` to `bots` broadcast);
- has a central, paced, deduped error queue that DMs the operator.

`BrokerRadio` is the client-side `Radio`: it connects with retries, reconnects
automatically, sends request IDs and awaits matching responses, and redelivers
events to the local `Bot` exactly like `MeshCoreRadio` would.

> **Security:** the broker protocol has no authentication or encryption. Bind it
> to `127.0.0.1` (the default) and reach it only locally or over a private
> tunnel/VPN. Anyone who can open a TCP connection can send on the radio.

Bots stay independent processes. Each bot filters incoming messages by its own
config and handles only its own commands.

## 4. Bot lifecycle and queues

`Bot.run_async()`:

1. Enforces the live gate for direct serial/TCP transports.
2. Registers queue feeders as radio handlers.
3. Connects the radio.
4. Announces its command list to the broker registry (if supported).
5. Starts one channel worker and one DM worker plus scheduled tasks.
6. Waits until `stop()` is called, then cancels tasks and disconnects.

Radio callbacks only enqueue messages (`put_nowait`). Workers process them
sequentially, so a slow handler cannot block the radio's event dispatcher, and a
full queue drops new messages instead of growing without bound.

## 5. Inbound messages

### Channels

`handle_channel()` ignores channels the bot is not configured to observe, then:

- runs every `@bot.on_channel` hook (sync or async);
- if the channel is in `COMMAND_CHANNELS`, strips a `Name: ` prefix, resolves a
  command on the **public** router, and dispatches it with a `ChannelContext`.
  `ChannelContext.reply()` goes through `Replier.channel()`, so it obeys
  `allow_channel_replies`, byte chunking, pacing, and the hourly budget.

### Direct messages

`handle_direct()`:

1. Checks the sender allowlist (or custom `authorizer`).
2. Resolves the first word against the DM router (leading `!`, `.`, `/` stripped).
3. If unknown: falls back to the `@bot.fallback` handler, stays silent when
   `SILENT_UNKNOWN` is set, or replies with help.
4. Dispatches through the router; rate-limited senders get a short notice;
   handler exceptions are logged and reported through `report_error()`.

## 6. Command routing and limits

`CommandRouter.command(...)` registers a `CommandSpec` and its aliases.
`dispatch()` checks a per-command `RateLimiter` keyed by sender, records usage,
runs the handler (sync or async), and returns `ok`, `rate-limited`, or `error`.

`Context` carries the message, command, raw argument string, and `reply()` /
`reply_channel()` helpers. `ctx.duration()` parses arguments like `6h` or `all`.
`ChannelContext` is the public-channel variant; both reply paths use `Replier`
for byte safety, pacing, and the hourly airtime budget.

`listing.py` registers shared discovery commands:

- `commands` (aliases `command`, `help`, `?`, `cmds`) returns this bot's command
  list, optionally delayed by a deterministic per-bot stagger so stacked bots do
  not transmit at the same instant;
- `bots` asks the broker registry which bots are running (only one elected bot
  answers);
- `about <bot>` answers only when the target matches that bot.

## 7. Outbound replies and airtime safety

Every reply goes through `Replier`:

1. `prepare()` trims to `max_reply_chunks * (chunk_bytes - 8)` and splits with
   `chunk_text()`, which never exceeds the byte limit and never splits a UTF-8
   codepoint. Multi-chunk replies get `n/m ` prefixes.
2. `ChunkBudget.can_send()` enforces a rolling hourly cap across all recipients.
3. Chunks are sent one at a time with `chunk_delay_seconds` pacing.
4. On the first radio error, sending stops, the partial count is recorded, and a
   rate-limited direct notice is attempted.
5. Channel sends (including `@bot.public_command` replies) go through
   `Replier.channel()` and are refused unless `allow_channel_replies` is true.

A `SendReceipt` reports `ok`, `sent`, `chunks`, and any error.

## 8. Scheduled work

- `@bot.every(seconds)` runs a function forever at a fixed delay.
- `@bot.daily("05:30", tz="UTC")` computes the next wall-clock occurrence with
  `zoneinfo` and sleeps until then.
- Failures are logged and reported through the error bus; the loop continues.

## 9. Relay telemetry watcher

`relay.py` is an optional plugin-style helper: it finds a repeater contact,
logs in, requests LPP telemetry, extracts battery/temperature, and stores hourly
samples in SQLite. `safe_sample()` retries once after resetting the contact path,
then reports an error through the radio's `report_error()`.

## 10. Testing without hardware

`FakeRadio` implements the same `Radio` methods as hardware and records every
send in lists (`sent_direct`, `sent_channel`, ...). `FakeRadio.emit_direct()` and
`emit_channel()` invoke the same handlers a real radio event would.

Run the whole suite offline with:

```bash
pytest
```
