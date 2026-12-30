"""The optional `Bot` shell: lifecycle, queues, built-ins, and scheduling.

Use it for a quick start. Every piece it wires (radio, replier, router) is also
public, so a bot with unusual needs can assemble them directly.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import overload

from .config import BotConfig
from .listing import register_command_list
from .models import ChannelMessage, DirectMessage
from .radio import Radio, build_radio
from .reply import Replier
from .router import (
    ChannelContext,
    CommandRouter,
    CommandSpec,
    Context,
    split_channel_text,
)
from .schedule import DailySchedule

logger = logging.getLogger(__name__)

ScheduledFunc = Callable[[], Awaitable[None] | None]
Authorizer = Callable[[str, str | None], bool]


@dataclass(frozen=True, slots=True)
class _Schedule:
    kind: str
    value: float | str
    func: ScheduledFunc
    tz: str | None = None


class Bot:
    def __init__(
        self,
        config: BotConfig,
        *,
        radio: Radio | None = None,
        replier: Replier | None = None,
        store=None,
        clock: Callable[[], float] = time.time,
        builtins: bool = True,
        authorizer: Authorizer | None = None,
    ):
        self.config = config
        self.store = store
        self.clock = clock
        self.authorizer = authorizer
        self.radio: Radio = radio or build_radio(config)
        self.replier = replier or Replier(config, self.radio, clock=clock)
        self.router = CommandRouter(config)
        self.public_router = CommandRouter(config)
        self._fallback = None
        self._channel_hooks: list = []
        self._channel_queue: asyncio.Queue[ChannelMessage] = asyncio.Queue(
            maxsize=config.inbox_size
        )
        self._direct_queue: asyncio.Queue[DirectMessage] = asyncio.Queue(
            maxsize=config.inbox_size
        )
        self._stop = asyncio.Event()
        self._schedules: list[_Schedule] = []
        self._tasks: list[asyncio.Task] = []
        if builtins:
            self._register_builtins()

    # -- registration ------------------------------------------------------

    def command(
        self,
        name: str,
        *,
        aliases: tuple[str, ...] = (),
        help: str = "",
        cooldown: int = 0,
        per_hour: int = 0,
    ):
        return self.router.command(
            name, aliases=aliases, help=help, cooldown=cooldown, per_hour=per_hour
        )

    def fallback(self, handler):
        """Handle DM text that is not a registered command (e.g. a game guess)."""

        self._fallback = handler
        return handler

    def public_command(
        self,
        name: str,
        *,
        aliases: tuple[str, ...] = (),
        help: str = "",
        cooldown: int = 0,
        per_hour: int = 0,
    ):
        """Register a command usable only on the configured public channels."""

        return self.public_router.command(
            name, aliases=aliases, help=help, cooldown=cooldown, per_hour=per_hour
        )

    def on_channel(self, handler):
        """Register a channel hook. Sync and async handlers are both accepted."""

        self._channel_hooks.append(handler)
        return handler

    @overload
    def every(
        self, seconds: float
    ) -> Callable[[ScheduledFunc], ScheduledFunc]: ...

    @overload
    def every(self, seconds: float, func: ScheduledFunc) -> ScheduledFunc: ...

    def every(
        self, seconds: float, func: ScheduledFunc | None = None
    ) -> ScheduledFunc | Callable[[ScheduledFunc], ScheduledFunc]:
        """Run a function every `seconds` while the bot is running.

        Works both as ``@bot.every(60)`` and as ``bot.every(60, func)``.
        """

        def register(target: ScheduledFunc) -> ScheduledFunc:
            self._schedules.append(_Schedule("every", float(seconds), target))
            return target

        if func is None:
            return register
        return register(func)

    @overload
    def daily(
        self, hhmm: str, *, tz: str | None = None
    ) -> Callable[[ScheduledFunc], ScheduledFunc]: ...

    @overload
    def daily(
        self, hhmm: str, func: ScheduledFunc, *, tz: str | None = None
    ) -> ScheduledFunc: ...

    def daily(
        self, hhmm: str, func: ScheduledFunc | None = None, *, tz: str | None = None
    ) -> ScheduledFunc | Callable[[ScheduledFunc], ScheduledFunc]:
        """Run a function every day at `hhmm` in `tz` (default: local time).

        Works both as ``@bot.daily("05:30", tz="UTC")`` and as
        ``bot.daily("05:30", func, tz="UTC")``.
        """

        DailySchedule(hhmm, tz)  # validate eagerly

        def register(target: ScheduledFunc) -> ScheduledFunc:
            self._schedules.append(_Schedule("daily", hhmm, target, tz))
            return target

        if func is None:
            return register
        return register(func)

    def _register_builtins(self) -> None:
        register_command_list(self)

        @self.command("ping", help="health check")
        async def _ping(ctx: Context) -> None:
            await ctx.reply("pong")

    # -- inbound -----------------------------------------------------------

    async def handle_channel(self, message: ChannelMessage) -> None:
        if (
            not self.config.observe_all_channels
            and message.channel.index not in self.config.channel_indices
            and message.channel.index not in self.config.channel_command_indices
        ):
            return
        for hook in list(self._channel_hooks):
            try:
                result = hook(message)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("channel hook failed")
                await self.report_error("channel handler failed")
        await self._handle_channel_commands(message)

    async def _handle_channel_commands(self, message: ChannelMessage) -> None:
        if message.channel.index not in self.config.channel_command_indices:
            return
        sender, body = split_channel_text(message.text)
        spec, arguments = self.public_router.resolve(body)
        if spec is None:
            return
        ctx = ChannelContext(
            bot=self,
            config=self.config,
            message=message,
            command=spec,
            args=arguments,
            sender=sender or "unknown",
        )
        await self.public_router.dispatch(ctx, now=float(self.clock()))

    async def handle_direct(self, message: DirectMessage) -> Context | None:
        if not self._authorized(message.sender, message.sender_name):
            logger.info("ignoring DM from non-allowlisted sender %s", message.sender)
            return None

        spec, arguments = self.router.resolve(message.text)
        if spec is None:
            if self._fallback is None:
                if self.config.silent_unknown:
                    logger.debug("ignoring unknown DM from %s", message.sender)
                    return None
                await self.replier.direct(
                    message.sender, f"Unknown command. {self.router.help_text()}"
                )
                return None
            ctx = Context(
                bot=self,
                config=self.config,
                message=message,
                command=CommandSpec(name="", handler=self._fallback),
                args=message.text.strip(),
            )
            try:
                result = self._fallback(ctx)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("fallback handler failed for %s", message.sender)
                return None
            return ctx

        ctx = Context(
            bot=self,
            config=self.config,
            message=message,
            command=spec,
            args=arguments,
        )
        dispatched = await self.router.dispatch(ctx, now=float(self.clock()))
        if dispatched == "rate-limited":
            await self.replier.direct(
                message.sender,
                f"{self.config.name.upper()}: rate limited; try again shortly",
            )
        elif dispatched == "error":
            await self.report_error(f"command {spec.name} failed")
        return ctx if dispatched == "ok" else None

    def _enqueue_channel(self, message: ChannelMessage) -> None:
        try:
            self._channel_queue.put_nowait(message)
        except asyncio.QueueFull:
            logger.warning("channel queue full; dropping a message")

    def _enqueue_direct(self, message: DirectMessage) -> None:
        try:
            self._direct_queue.put_nowait(message)
        except asyncio.QueueFull:
            logger.warning("direct queue full; dropping a message from %s", message.sender)

    async def _channel_worker(self) -> None:
        while True:
            message = await self._channel_queue.get()
            try:
                await self.handle_channel(message)
            finally:
                self._channel_queue.task_done()

    async def _direct_worker(self) -> None:
        while True:
            message = await self._direct_queue.get()
            try:
                await self.handle_direct(message)
            except Exception:
                logger.exception("failed to handle DM from %s", message.sender)
                await self.report_error("DM handler failed")
            finally:
                self._direct_queue.task_done()

    def _authorized(self, sender: str, name: str | None) -> bool:
        if self.authorizer is not None:
            return self.authorizer(sender, name)
        return self.config.allows(sender, name)

    # -- outbound ----------------------------------------------------------

    async def send_direct(self, recipient: str, text: str):
        return await self.replier.direct(recipient, text)

    async def send_channel(self, index: int, text: str):
        return await self.replier.channel(index, text)

    async def report_error(self, message: str) -> None:
        """Send an operational error through the shared bus (or direct radio)."""

        await self.radio.report_error(self.config.name, message)

    @property
    def identity(self) -> str | None:
        return self.radio.identity

    # -- lifecycle ---------------------------------------------------------

    async def run_async(self, *, live: bool = False) -> None:
        if self.config.transport in {"serial", "tcp"}:
            self.config.require_live(live)

        self.radio.on_channel(self._enqueue_channel)
        self.radio.on_direct(self._enqueue_direct)
        await self.radio.connect()

        announce = getattr(self.radio, "announce", None)
        if callable(announce):
            try:
                await announce(self.config.name, sorted(self.router.commands))
            except Exception:
                logger.warning("bot registry announce failed", exc_info=True)

        self._tasks = [
            asyncio.create_task(self._channel_worker(), name="meshcore-channel"),
            asyncio.create_task(self._direct_worker(), name="meshcore-direct"),
        ]
        self._tasks.extend(self._schedule_tasks())
        logger.info(
            "bot %s ready; channels=%s; DM-only replies=%s",
            self.config.name,
            ",".join(str(index) for index in self.config.channel_indices) or "none",
            not self.config.allow_channel_replies,
        )
        try:
            await self._stop.wait()
        finally:
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks = []
            await self.radio.disconnect()

    def run(self, *, live: bool = False) -> None:
        try:
            asyncio.run(self.run_async(live=live))
        except KeyboardInterrupt:
            logger.info("stopped")

    def stop(self) -> None:
        self._stop.set()

    # -- scheduling --------------------------------------------------------

    def _schedule_tasks(self) -> list[asyncio.Task]:
        tasks = []
        for schedule in self._schedules:
            if schedule.kind == "every":
                tasks.append(
                    asyncio.create_task(
                        self._loop_every(float(schedule.value), schedule.func),
                        name=f"every-{schedule.value}",
                    )
                )
            else:
                tasks.append(
                    asyncio.create_task(
                        self._loop_daily(str(schedule.value), schedule.func, schedule.tz),
                        name=f"daily-{schedule.value}",
                    )
                )
        return tasks

    async def _loop_every(self, seconds: float, func: ScheduledFunc) -> None:
        while True:
            await asyncio.sleep(seconds)
            await self._invoke(func, label=f"every {seconds:g}s")

    async def _loop_daily(
        self, hhmm: str, func: ScheduledFunc, tz: str | None
    ) -> None:
        schedule = DailySchedule(hhmm, tz)
        while True:
            await asyncio.sleep(max(1.0, schedule.seconds_until_next()))
            await self._invoke(func, label=f"daily {hhmm}")

    async def _invoke(self, func: ScheduledFunc, *, label: str = "scheduled task") -> None:
        try:
            result = func()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("%s failed", label)
            await self.report_error(f"{label} failed")
