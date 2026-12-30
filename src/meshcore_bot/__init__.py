"""A small, async-first toolkit for building polite MeshCore bots."""

from .bot import Bot
from .broker import BrokerRadio, RadioBroker
from .config import (
    BotConfig,
    ConfigError,
    configure_logging,
    env_bool,
    env_float,
    env_int,
    env_str,
    parse_channels,
)
from .duration import format_duration, parse_duration
from .limits import ChunkBudget, RateLimiter
from .listing import (
    LIST_ALIASES,
    LIST_NAME,
    installed_bots,
    register_about,
    register_command_list,
    stagger_seconds,
)
from .models import (
    ChannelMessage,
    ChannelSpec,
    Chunk,
    Contact,
    DirectMessage,
    SendReceipt,
)
from .radio import (
    FakeRadio,
    MeshCoreRadio,
    Radio,
    RadioError,
    StdoutRadio,
    build_radio,
    serial_port_present,
)
from .relay import (
    RelayConfig,
    RelayError,
    RelaySample,
    RelayStore,
    RelayWatcher,
    find_contact,
    parse_lpp,
    seconds_until_next_hour,
)
from .reply import Replier
from .router import ChannelContext, CommandRouter, CommandSpec, Context, split_channel_text
from .schedule import DailySchedule, parse_hhmm
from .store import SqliteStore
from .text import (
    HARD_LIMIT_BYTES,
    PREFIX_RESERVE_BYTES,
    ChunkError,
    ascii_safe,
    chunk_text,
    fit_to_budget,
    is_ascii,
    one_line,
    visible_len,
)

__version__ = "0.1.0"

__all__ = [
    "Bot",
    "BotConfig",
    "BrokerRadio",
    "ChannelMessage",
    "ChannelSpec",
    "ChannelContext",
    "Chunk",
    "ChunkBudget",
    "ChunkError",
    "CommandRouter",
    "CommandSpec",
    "ConfigError",
    "Contact",
    "Context",
    "DailySchedule",
    "DirectMessage",
    "FakeRadio",
    "HARD_LIMIT_BYTES",
    "PREFIX_RESERVE_BYTES",
    "LIST_ALIASES",
    "LIST_NAME",
    "MeshCoreRadio",
    "Radio",
    "RadioError",
    "RadioBroker",
    "RateLimiter",
    "RelayConfig",
    "RelayError",
    "RelaySample",
    "RelayStore",
    "RelayWatcher",
    "Replier",
    "SendReceipt",
    "SqliteStore",
    "StdoutRadio",
    "ascii_safe",
    "build_radio",
    "chunk_text",
    "configure_logging",
    "env_bool",
    "find_contact",
    "parse_lpp",
    "seconds_until_next_hour",
    "env_float",
    "env_int",
    "env_str",
    "fit_to_budget",
    "format_duration",
    "is_ascii",
    "one_line",
    "parse_channels",
    "parse_duration",
    "parse_hhmm",
    "register_about",
    "register_command_list",
    "installed_bots",
    "serial_port_present",
    "split_channel_text",
    "stagger_seconds",
    "visible_len",
    "__version__",
]
