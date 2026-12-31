# Guided tour: `hello_bot.py`

`examples/hello_bot.py` is a small bot you can read from top to bottom. It
listens to one channel, stores messages in SQLite, answers three DM commands,
and deletes old rows on a schedule.

Start by running the offline demo:

```bash
python examples/hello_bot.py --demo
```

It uses `FakeRadio` and a temporary database, so nothing is transmitted.

## What the demo shows

1. **Channel input**: two `ChannelMessage`s arrive and `@bot.on_channel` stores
   them.
2. **DM command**: `recent 1h` reads them back and replies through `Replier`.
3. **DM command with a limit**: `stats` counts rows.
4. **Built-in commands**: `hello mesh` uses the handler you wrote, and `commands`
   is provided by the framework.

## The pieces, in order

### 1. Config

```python
config = BotConfig.from_env("HELLO")
```

For real runs, `HELLO_*` environment variables configure the bot:

```dotenv
HELLO_CHANNELS=1:#general
HELLO_DATA_DIR=./data

# Option A: talk to the shared broker (recommended for multiple bots)
HELLO_BROKER_URL=127.0.0.1:41337

# Option B: own the serial radio directly (needs both live gates)
HELLO_TRANSPORT=serial
HELLO_SERIAL_PORT=/dev/ttyUSB0
HELLO_LIVE=1

# Option C: print outbound messages to the console, no radio required
HELLO_TRANSPORT=stdout
```

The prefix is per bot, so `HELLO_*`, `NEWSBOT_*`, and `GAME_*` can all live on
one server without colliding.

### 2. Store

```python
store = SqliteStore(path)
store.migrate(SCHEMA)
```

The framework does not impose a schema. `SCHEMA` and the queries are yours.
`SqliteStore` gives you one connection, migrations, queries, and commits.

### 3. Constructing the bot

```python
bot = Bot(config, store=store, radio=radio)
```

`radio` is optional. In production it comes from config: `BrokerRadio` when
`HELLO_BROKER_URL` is set, otherwise `MeshCoreRadio` for serial or TCP. In tests
and the demo you pass a `FakeRadio` instead.

### 4. Channel hook

```python
@bot.on_channel
def remember(message: ChannelMessage) -> None:
    save_message(store, message)
```

The bot only receives channels listed in `config.channels`. Hooks can be sync or
async. The bot queues messages and processes them one at a time, so a slow hook
does not block the radio's event dispatcher.

### 5. A DM command

```python
@bot.command("hello", help="say hello")
async def hello(ctx) -> None:
    name = ctx.message.sender_name or ctx.sender[:6]
    extra = f" {ctx.args}" if ctx.args else ""
    await ctx.reply(f"hello {name}{extra}")
```

- `@bot.command` registers the command and its help text.
- `ctx.args` is everything after the command word.
- `ctx.sender` is the lowercased public-key prefix.
- `ctx.reply(...)` sends a DM through `Replier`, which trims to the byte
  budget, chunks safely, paces chunks, and enforces the hourly airtime budget.

Commands accept `aliases=`, `cooldown=` (seconds per sender), and `per_hour=`
per sender, as `recent` shows.

### 6. Reading durations from arguments

```python
window = ctx.duration(default_hours=6, max_hours=48)
```

`ctx.duration()` parses `90m`, `6h`, `2d`, or `all`. Empty or invalid input
falls back to the default. The result is clamped to the maximum so a user
cannot ask for an unbounded query.

### 7. Scheduled work

```python
@bot.every(3600)
async def prune() -> None:
    cutoff = int(time.time()) - 7 * 86400
    store.execute("DELETE FROM seen WHERE received_ts < ?", (cutoff,))
    store.commit()
```

`@bot.every(seconds)` runs while the bot is running. `bot.daily("05:30", func,
tz="UTC")` (or `@bot.daily("05:30", tz="UTC")`) runs at a wall-clock time.
Exceptions are logged and reported through the framework's error bus, and the
schedule keeps running.

### 8. Entry point

```python
config = BotConfig.from_env("HELLO")
store = open_store(config.data_dir / "hello.sqlite3")
bot = build_bot(config, store)
bot.run(live="--live" in args)
```

`bot.run()` starts the event loop, connects the radio or broker, starts the
queue workers and schedules, and waits until stopped.

## Making it your bot

Copy `hello_bot.py`, then:

1. **Change the env prefix** from `HELLO` to your bot's name (for example
   `MYBOT`), and set your channel list and broker URL.
2. **Replace the schema and hooks** with your own data model.
3. **Add commands** with `@bot.command(...)`. Keep replies short; `Replier`
   handles the rest.
4. **Point it at the broker** with `<PREFIX>_BROKER_URL=127.0.0.1:41337` so it
   can run alongside other bots on the same companion node.
5. **Test offline first** with a `FakeRadio`:

```python
import asyncio

from meshcore_bot import FakeRadio
from meshcore_bot.testing import make_config, send_command

config = make_config(tmp_path, prefix="MYBOT")
radio = FakeRadio(config)
bot = build_bot(config, store, radio=radio)
asyncio.run(send_command(bot, "abc123def456", "hello"))
assert radio.sent_direct[-1][1].startswith("hello")
```

For the framework internals behind these pieces, see
[`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md).
