"""DM command routing with aliases, per-command rate limits, and help text."""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .config import BotConfig
from .duration import format_duration, parse_duration
from .limits import RateLimiter
from .models import ChannelMessage, DirectMessage, SendReceipt
from .text import fit_to_budget

if TYPE_CHECKING:
    from .bot import Bot

logger = logging.getLogger(__name__)

Handler = Callable[[Any], Awaitable[None] | None]


@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    handler: Handler
    help: str = ""
    aliases: tuple[str, ...] = ()
    cooldown: int = 0
    per_hour: int = 0


@dataclass(slots=True)
class Context:
    """Everything a command handler needs, and a safe way to reply."""

    bot: Bot
    config: BotConfig
    message: DirectMessage
    command: CommandSpec
    args: str

    @property
    def sender(self) -> str:
        return self.message.sender.lower()

    @property
    def command_name(self) -> str:
        return self.command.name

    async def reply(self, text: str) -> SendReceipt:
        return await self.bot.replier.direct(self.message.sender, text)

    async def reply_channel(self, index: int, text: str) -> SendReceipt:
        return await self.bot.replier.channel(index, text)

    def duration(self, *, default_hours: float = 6, max_hours: float | None = None) -> int:
        """Parse `ctx.args` as a duration, with app-friendly defaults."""

        maximum = int((max_hours if max_hours is not None else default_hours * 8) * 3600)
        token = self.args.split()[0] if self.args.split() else ""
        return parse_duration(
            token,
            default_seconds=int(default_hours * 3600),
            max_seconds=max(60, maximum),
        )

    def duration_label(self, *, default_hours: float = 6, max_hours: float | None = None) -> str:
        return format_duration(self.duration(default_hours=default_hours, max_hours=max_hours))


@dataclass(slots=True)
class ChannelContext:
    """A public channel command, with a reply that goes back to the channel."""

    bot: Bot
    config: BotConfig
    message: ChannelMessage
    command: CommandSpec
    args: str
    sender: str

    @property
    def command_name(self) -> str:
        return self.command.name

    async def reply(self, text: str) -> SendReceipt:
        """Reply on the channel through Replier (budgeted and byte-safe)."""

        return await self.bot.replier.channel(self.message.channel.index, text)


_SENDER_PREFIX = re.compile(r"^([^:\n]{1,40}):\s+(.+)$")


def split_channel_text(text: str) -> tuple[str, str]:
    """Return ``(sender_name, body)`` from MeshCore's ``Name: body`` format."""

    value = (text or "").strip()
    match = _SENDER_PREFIX.match(value)
    if not match:
        return "", value
    name, body = match.group(1).strip(), match.group(2).strip()
    if not body or not re.search(r"[A-Za-z0-9]", name):
        return "", value
    return name.lower(), body


class CommandRouter:
    def __init__(self, config: BotConfig):
        self.config = config
        self._commands: dict[str, CommandSpec] = {}
        self._names: dict[str, str] = {}
        self._limiters: dict[str, RateLimiter] = {}

    def command(
        self,
        name: str,
        *,
        aliases: tuple[str, ...] = (),
        help: str = "",
        cooldown: int = 0,
        per_hour: int = 0,
    ):
        """Decorator that registers a DM command."""

        name = name.lower().strip()
        aliases = tuple(alias.lower().strip() for alias in aliases)

        def decorate(func: Handler) -> Handler:
            self.register(
                CommandSpec(
                    name=name,
                    handler=func,
                    help=help,
                    aliases=aliases,
                    cooldown=max(0, cooldown),
                    per_hour=max(0, per_hour),
                )
            )
            return func

        return decorate

    def register(self, spec: CommandSpec) -> None:
        if spec.name in self._commands:
            raise ValueError(f"command {spec.name!r} is already registered")
        self._commands[spec.name] = spec
        for alias in (spec.name, *spec.aliases):
            if alias in self._names:
                raise ValueError(f"command name or alias {alias!r} is already registered")
            self._names[alias] = spec.name

    @property
    def commands(self) -> dict[str, CommandSpec]:
        return dict(self._commands)

    def resolve(self, text: str) -> tuple[CommandSpec | None, str]:
        """Return the matching command and its raw argument string."""

        cleaned = (text or "").strip().lstrip("!./").strip()
        if not cleaned:
            return None, ""
        head, _, argument = cleaned.partition(" ")
        name = self._names.get(head.lower())
        if name is None:
            return None, argument.strip()
        return self._commands[name], argument.strip()

    async def dispatch(self, ctx: Context | ChannelContext, *, now: float) -> str:
        """Run the handler. Returns ``ok``, ``rate-limited``, or ``error``."""

        spec = ctx.command
        limiter = self._limiter_for(spec)
        if limiter is not None:
            allowed, reason = limiter.check(ctx.sender, now)
            if not allowed:
                logger.info("rate limited %s for %s: %s", ctx.sender, spec.name, reason)
                return "rate-limited"
            limiter.record(ctx.sender, now)
        try:
            result = spec.handler(ctx)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("command %s failed for %s", spec.name, ctx.sender)
            return "error"
        return "ok"

    def help_text(self, *, max_chars: int = 320) -> str:
        rows = []
        for name in sorted(self._commands):
            spec = self._commands[name]
            label = name
            if spec.aliases:
                label = f"{name}/{','.join(spec.aliases)}"
            rows.append(f"{label}: {spec.help}" if spec.help else label)
        return fit_to_budget(" | ".join(rows), max_chars)

    def _limiter_for(self, spec: CommandSpec) -> RateLimiter | None:
        if spec.cooldown <= 0 and spec.per_hour <= 0:
            return None
        limiter = self._limiters.get(spec.name)
        if limiter is None:
            limiter = RateLimiter(spec.cooldown, spec.per_hour)
            self._limiters[spec.name] = limiter
        return limiter


def looks_like_command(text: str) -> bool:
    """True when the first token could plausibly be a command."""

    cleaned = (text or "").strip().lstrip("!./")
    return bool(re.match(r"^[a-z?][a-z0-9_-]*(\s|$)", cleaned, re.IGNORECASE))
