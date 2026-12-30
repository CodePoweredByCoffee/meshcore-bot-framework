"""Shared, stack-friendly command discovery.

Every bot answers ``commands`` (and aliases) with its own list, ``bots`` with
the list of running bots (via the radio broker's registry), and ``about <bot>``
only when the target names that bot. That keeps stacked bots modular: one DM
gets one answer per bot, and nothing answers for a bot it does not own.
"""

from __future__ import annotations

import asyncio
import zlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .bot import Bot
    from .router import Context

LIST_NAME = "commands"
LIST_ALIASES = ("command", "help", "?", "cmds")
DETAIL_WORDS = frozenset({"full", "all", "long", "-v", "--verbose"})


def stagger_seconds(name: str, *, steps: int = 3, step: float = 0.3) -> float:
    """Deterministic per-bot delay so stacked bots do not transmit together."""

    return (zlib.crc32((name or "bot").encode("utf-8")) % steps) * step


def _normalize(value: str) -> str:
    return " ".join(value.lower().replace("-", " ").replace("_", " ").split())


def installed_bots(bot: Bot) -> dict[str, tuple[str, ...]]:
    """Bots currently registered on the shared broker (empty without one)."""

    getter = getattr(bot.radio, "installed_bots", None)
    if not callable(getter):
        return {}
    return {name: tuple(commands) for name, commands in getter().items()}


def _is_responder(bot: Bot, registry: dict[str, tuple[str, ...]]) -> bool:
    """Elect one bot to answer aggregate (``bots``/bare ``about``) queries."""

    names = sorted(registry)
    if len(names) <= 1:
        return True
    return bot.config.name == names[0] or bot.config.name not in registry


def register_command_list(
    bot: Bot,
    *,
    label: str | None = None,
    aliases: tuple[str, ...] = LIST_ALIASES,
    full_chars: int = 420,
    stagger: bool = True,
):
    """Register ``commands``/``command``/``help``/``?``/``cmds`` and ``bots``.

    The default list reply is a single short line of command names, so several
    bots can answer one DM without their chunks interleaving. ``commands full``
    returns the description form.
    """

    prefix = (label or bot.config.name or "bot").upper()

    @bot.command(LIST_NAME, aliases=aliases, help="list commands")
    async def _commands(ctx: Context) -> None:
        if stagger:
            delay = stagger_seconds(bot.config.name)
            if delay:
                await asyncio.sleep(delay)
        if ctx.args.strip().lower() in DETAIL_WORDS:
            body = bot.router.help_text(max_chars=full_chars)
        else:
            body = " ".join(sorted(bot.router.commands))
        await ctx.reply(f"{prefix}: {body}")

    @bot.command("bots", help="list running bots and their commands")
    async def _bots(ctx: Context) -> None:
        registry = installed_bots(bot)
        if not registry:
            registry = {bot.config.name: tuple(sorted(bot.router.commands))}
        if not _is_responder(bot, registry):
            return
        rows = [
            f"{name.upper()} [{' '.join(commands)}]"
            for name, commands in sorted(registry.items())
        ]
        await ctx.reply("BOTS: " + " | ".join(rows) if rows else "BOTS: none installed")

    return _commands


def register_about(bot: Bot, *, names: tuple[str, ...], text: str):
    """Register ``about <name>`` that answers only for the given bot names."""

    accepted = {_normalize(name) for name in names}

    @bot.command("about", help=f"about {names[0]}")
    async def _about(ctx: Context) -> None:
        target = _normalize(ctx.args)
        if target:
            if target in accepted:
                await ctx.reply(text)
            return
        registry = installed_bots(bot)
        if not registry:
            registry = {bot.config.name: tuple(sorted(bot.router.commands))}
        if _is_responder(bot, registry):
            await ctx.reply("usage: about <bot> (try: bots)")

    return _about
