"""Environment-driven configuration shared by every bot.

The library owns the plumbing knobs (radio, budget, allowlist). An application
keeps its own domain settings and can hold a `BotConfig` alongside them.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .models import ChannelSpec

VALID_TRANSPORTS = {"stdout", "mock", "serial", "tcp"}
DEFAULT_CHANNELS = "1:#general"


class ConfigError(ValueError):
    """A configuration value that cannot be used safely."""


def _env_key(prefix: str, key: str) -> str:
    safe = re.sub(r"[^A-Z0-9]+", "_", prefix.upper()).strip("_")
    return f"{safe}_{key}" if safe else key


def _env(prefix: str, key: str, default: str) -> str:
    value = os.getenv(_env_key(prefix, key))
    return default if value is None or value == "" else value


def _env_int(prefix: str, key: str, default: int) -> int:
    raw = os.getenv(_env_key(prefix, key))
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{_env_key(prefix, key)} must be an integer, got {raw!r}") from exc


def _env_float(prefix: str, key: str, default: float) -> float:
    raw = os.getenv(_env_key(prefix, key))
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{_env_key(prefix, key)} must be a number, got {raw!r}") from exc


def _env_bool(prefix: str, key: str, default: bool) -> bool:
    raw = os.getenv(_env_key(prefix, key))
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_str(prefix: str, key: str, default: str = "") -> str:
    """Read `{PREFIX}_{KEY}` with a default. Public for app-specific settings."""

    return _env(prefix, key, default)


def env_int(prefix: str, key: str, default: int) -> int:
    return _env_int(prefix, key, default)


def env_float(prefix: str, key: str, default: float) -> float:
    return _env_float(prefix, key, default)


def env_bool(prefix: str, key: str, default: bool) -> bool:
    return _env_bool(prefix, key, default)


def _default_serial_port() -> str:
    return "COM3" if os.name == "nt" else "/dev/ttyUSB0"


def parse_channels(raw: str) -> tuple[ChannelSpec, ...]:
    """Parse `1:#general,3:#local` into unique `ChannelSpec`s.

    An empty string yields no channels, which is valid for a DM-only bot.
    """

    specs: dict[int, ChannelSpec] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        index_raw, _, name = item.partition(":")
        try:
            index = int(index_raw.strip())
        except ValueError as exc:
            raise ConfigError(f"channel entry {item!r} must start with an integer index") from exc
        if not 0 <= index <= 7:
            raise ConfigError(f"channel index {index} is outside the MeshCore range 0-7")
        specs.setdefault(index, ChannelSpec(index=index, name=(name.strip() or f"#{index}")))
    return tuple(specs[index] for index in sorted(specs))


@dataclass(frozen=True, slots=True)
class BotConfig:
    name: str
    env_prefix: str
    data_dir: Path

    channels: tuple[ChannelSpec, ...]
    allow_channel_replies: bool

    transport: str
    serial_port: str
    serial_baud: int
    tcp_host: str
    tcp_port: int
    live: bool
    broker_url: str

    chunk_bytes: int
    max_reply_chunks: int
    chunk_delay_seconds: float
    chunks_per_hour: int
    inbox_size: int

    allowed_senders: tuple[str, ...]
    log_level: str
    silent_unknown: bool = False
    chunk_numbering: bool = True
    operator: str = ""
    observe_all_channels: bool = False
    channel_command_indices: tuple[int, ...] = ()

    @classmethod
    def from_env(
        cls,
        prefix: str = "MESHBOT",
        *,
        name: str | None = None,
        channels: str | tuple[ChannelSpec, ...] | None = None,
        data_dir: Path | str | None = None,
    ) -> BotConfig:
        resolved_data = Path(
            data_dir if data_dir is not None else _env(prefix, "DATA_DIR", "./data")
        ).expanduser()

        if channels is None:
            parsed = parse_channels(_env(prefix, "CHANNELS", DEFAULT_CHANNELS))
        elif isinstance(channels, str):
            parsed = parse_channels(channels)
        else:
            parsed = tuple(channels)

        transport = _env(prefix, "TRANSPORT", "stdout").lower()
        if transport not in VALID_TRANSPORTS:
            raise ConfigError(f"transport must be one of {sorted(VALID_TRANSPORTS)}")

        chunk_bytes = _env_int(prefix, "CHUNK_BYTES", 150)
        if not 32 <= chunk_bytes <= 160:
            raise ConfigError("chunk_bytes must be between 32 and 160")

        allowed = tuple(
            item.strip().lower()
            for item in _env(prefix, "ALLOWED_SENDERS", "").split(",")
            if item.strip()
        )

        command_raw = _env(prefix, "COMMAND_CHANNELS", "")
        try:
            command_indices = tuple(
                sorted({int(part) for part in command_raw.split(",") if part.strip()})
            )
        except ValueError as exc:
            raise ConfigError("command_channels must be comma-separated indices") from exc
        if any(not 0 <= index <= 7 for index in command_indices):
            raise ConfigError("command_channels indices must be between 0 and 7")

        return cls(
            name=name or _env(prefix, "NAME", prefix.lower()),
            env_prefix=prefix,
            data_dir=resolved_data,
            channels=parsed,
            allow_channel_replies=_env_bool(prefix, "ALLOW_CHANNEL_REPLIES", False),
            transport=transport,
            serial_port=_env(prefix, "SERIAL_PORT", _default_serial_port()),
            serial_baud=_env_int(prefix, "SERIAL_BAUD", 115200),
            tcp_host=_env(prefix, "TCP_HOST", "127.0.0.1"),
            tcp_port=_env_int(prefix, "TCP_PORT", 4000),
            live=_env_bool(prefix, "LIVE", False),
            broker_url=_env(prefix, "BROKER_URL", ""),
            chunk_bytes=chunk_bytes,
            max_reply_chunks=max(1, _env_int(prefix, "MAX_REPLY_CHUNKS", 3)),
            chunk_delay_seconds=max(0.0, _env_float(prefix, "CHUNK_DELAY_SECONDS", 5.0)),
            chunks_per_hour=max(0, _env_int(prefix, "CHUNKS_PER_HOUR", 30)),
            inbox_size=max(1, _env_int(prefix, "INBOX_SIZE", 100)),
            allowed_senders=allowed,
            log_level=_env(prefix, "LOG_LEVEL", "INFO").upper(),
            silent_unknown=_env_bool(prefix, "SILENT_UNKNOWN", False),
            chunk_numbering=_env_bool(prefix, "CHUNK_NUMBERING", True),
            operator=_env(prefix, "OPERATOR", "").strip().lower(),
            observe_all_channels=_env_bool(prefix, "OBSERVE_ALL_CHANNELS", False),
            channel_command_indices=command_indices,
        )

    def with_overrides(self, **changes: Any) -> BotConfig:
        return replace(self, **changes)

    def with_data_dir(self, path: Path | str) -> BotConfig:
        return replace(self, data_dir=Path(path).expanduser())

    @property
    def channel_indices(self) -> tuple[int, ...]:
        return tuple(spec.index for spec in self.channels)

    def channel(self, index: int) -> ChannelSpec | None:
        for spec in self.channels:
            if spec.index == index:
                return spec
        return None

    def channel_name(self, index: int) -> str:
        spec = self.channel(index)
        return spec.name if spec else f"#{index}"

    def allows(self, sender: str, name: str | None = None) -> bool:
        if not self.allowed_senders:
            return True
        sender = sender.lower()
        name = (name or "").lower()
        for entry in self.allowed_senders:
            if entry == sender or (name and entry == name):
                return True
            if len(entry) >= 4 and sender.startswith(entry):
                return True
        return False

    @property
    def uses_broker(self) -> bool:
        return bool(self.broker_url)

    def require_live(self, requested: bool) -> None:
        """Enforce the double gate: CLI flag + environment variable.

        A broker client does not own the radio, so its live gate belongs to the
        broker process, not the bot.
        """

        if self.uses_broker:
            return
        if self.transport not in {"serial", "tcp"}:
            raise ConfigError("live radio requires transport 'serial' or 'tcp'")
        live_var = _env_key(self.env_prefix, "LIVE")
        if not (requested and self.live):
            raise ConfigError(
                f"live RF requires the --live flag and {live_var}=1; nothing was sent"
            )

    def redacted(self) -> dict[str, object]:
        data: dict[str, object] = {
            "name": self.name,
            "data_dir": str(self.data_dir),
            "channels": [str(spec) for spec in self.channels] or "none",
            "allow_channel_replies": self.allow_channel_replies,
            "transport": self.transport,
            "broker_url": self.broker_url or None,
            "live": self.live,
            "chunk_bytes": self.chunk_bytes,
            "max_reply_chunks": self.max_reply_chunks,
            "chunk_delay_seconds": self.chunk_delay_seconds,
            "chunks_per_hour": self.chunks_per_hour,
            "allowed_senders": list(self.allowed_senders) or "anyone",
            "silent_unknown": self.silent_unknown,
            "log_level": self.log_level,
        }
        if self.transport == "serial":
            data["serial_port"] = self.serial_port
        if self.transport == "tcp":
            data["tcp"] = f"{self.tcp_host}:{self.tcp_port}"
        return data


def configure_logging(config: BotConfig, verbose: bool = False) -> None:
    import logging

    level = logging.DEBUG if verbose else getattr(logging, config.log_level, logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # The meshcore library logs every packet/event. Keep it quiet unless asked.
    logging.getLogger("meshcore").setLevel(logging.DEBUG if verbose else logging.WARNING)
