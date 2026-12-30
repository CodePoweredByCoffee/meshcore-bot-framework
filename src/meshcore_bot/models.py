"""Value types shared across the library. No I/O and no internal imports."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    """A MeshCore channel slot and its human label."""

    index: int
    name: str

    def __str__(self) -> str:
        return f"{self.index}:{self.name}"


@dataclass(frozen=True, slots=True)
class ChannelMessage:
    """A message heard on a shared channel."""

    channel: ChannelSpec
    text: str
    sender: str = ""
    sender_name: str | None = None
    sent_ts: int = 0
    received_ts: int = 0
    snr: float | None = None
    message_id: int | None = None


@dataclass(frozen=True, slots=True)
class DirectMessage:
    """A direct message addressed to this radio."""

    sender: str
    text: str
    sender_name: str | None = None
    sent_ts: int = 0
    received_ts: int = 0
    snr: float | None = None


@dataclass(frozen=True, slots=True)
class Contact:
    """A node known to the radio."""

    prefix: str
    name: str | None = None
    public_key: str | None = None
    kind: str | None = None


@dataclass(frozen=True, slots=True)
class Chunk:
    """One ready-to-send piece of text."""

    index: int
    count: int
    text: str

    @property
    def byte_size(self) -> int:
        return len(self.text.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class SendReceipt:
    """The outcome of one logical reply (one or more chunks)."""

    ok: bool
    target: str = ""
    sent: int = 0
    chunks: tuple[Chunk, ...] = field(default_factory=tuple)
    error: str | None = None
