"""Radio abstraction: one connection for listening and sending.

`MeshCoreRadio` is the hardware adapter. `FakeRadio` is a full in-memory stand-in
used by simulations and tests; it drives the same handlers as the real radio.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol, runtime_checkable

from .config import BotConfig
from .models import ChannelMessage, ChannelSpec, Contact, DirectMessage
from .text import fit_to_budget

logger = logging.getLogger(__name__)

ChannelHandler = Callable[[ChannelMessage], Awaitable[None] | None]
DirectHandler = Callable[[DirectMessage], Awaitable[None] | None]


def _matches_prefix(sender: str, prefix: str, min_hex: int = 8) -> bool:
    """True when one hex key prefix is a prefix of the other (case-insensitive)."""
    sender = sender.lower()
    prefix = prefix.lower()
    common = min(len(sender), len(prefix))
    return common >= min_hex and sender[:common] == prefix[:common]


class RadioError(RuntimeError):
    """A radio operation failed; callers should stop rather than retry tightly."""


@runtime_checkable
class Radio(Protocol):
    name: str

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    def on_channel(self, handler: ChannelHandler) -> ChannelHandler: ...
    def on_direct(self, handler: DirectHandler) -> DirectHandler: ...
    async def send_channel(
        self, index: int, text: str, timestamp: int | None = None
    ) -> None: ...
    async def send_direct(self, recipient: str, text: str) -> None: ...
    async def send_cli(
        self, recipient: str, command: str, timeout: float = 20.0
    ) -> str: ...
    async def provision_contact(
        self, public_key: str, name: str, contact_type: int = 1
    ) -> None: ...
    async def report_error(
        self, source: str, message: str, severity: str = "error"
    ) -> None: ...
    async def login(self, recipient: str, password: str) -> None: ...
    async def telemetry(self, recipient: str) -> list[dict]: ...
    async def reset_path(self, recipient: str) -> None: ...
    async def advert(self, flood: bool = True) -> None: ...
    async def path_hash_mode(self) -> int: ...
    async def set_path_hash_mode(self, mode: int) -> None: ...
    async def contacts(self) -> list[Contact]: ...
    def contact_name(self, prefix: str) -> str | None: ...
    @property
    def identity(self) -> str | None: ...


class MeshCoreRadio:
    """Live adapter around the `meshcore` package.

    The underlying library is imported lazily so the rest of this package, the
    simulator, and the test suite work without meshcore installed.
    """

    name = "meshcore"

    def __init__(
        self,
        config: BotConfig,
        *,
        max_send_attempts: int = 2,
        listening: bool = True,
    ):
        self.config = config
        self.max_send_attempts = max_send_attempts
        self.listening = listening
        self._core = None
        self._channel_handlers: list[ChannelHandler] = []
        self._direct_handlers: list[DirectHandler] = []

    # -- registration ------------------------------------------------------

    def on_channel(self, handler: ChannelHandler) -> ChannelHandler:
        self._channel_handlers.append(handler)
        return handler

    def on_direct(self, handler: DirectHandler) -> DirectHandler:
        self._direct_handlers.append(handler)
        return handler

    # -- lifecycle ---------------------------------------------------------

    async def connect(self) -> None:
        try:
            from meshcore import EventType, MeshCore
        except ImportError as exc:
            raise RadioError(
                "meshcore is not installed; install the 'mesh' extra or use FakeRadio"
            ) from exc

        if self.config.transport == "serial":
            if not serial_port_present(self.config.serial_port):
                raise RadioError(f"serial device not found: {self.config.serial_port}")
            self._core = await MeshCore.create_serial(
                self.config.serial_port,
                self.config.serial_baud,
                auto_reconnect=True,
                default_timeout=15.0,
            )
        elif self.config.transport == "tcp":
            self._core = await MeshCore.create_tcp(
                self.config.tcp_host,
                self.config.tcp_port,
                auto_reconnect=True,
                default_timeout=15.0,
            )
        else:
            raise RadioError("MeshCoreRadio requires transport 'serial' or 'tcp'")

        if self._core is None:
            raise RadioError("MeshCore did not answer; check the device and port")

        # The auto message fetcher issues get_msg commands while a channel or
        # direct send may be waiting for its local OK event. MeshCore dispatch
        # is command-response by event, so two concurrent commands can lose or
        # mis-associate a response. Serialize every command on the connection.
        self._command_lock = asyncio.Lock()
        original_send = self._core.commands.send

        async def locked_send(*args, **kwargs):
            async with self._command_lock:
                return await original_send(*args, **kwargs)

        self._core.commands.send = locked_send

        if self.listening:
            self._core.subscribe(EventType.CHANNEL_MSG_RECV, self._on_channel_event)
            self._core.subscribe(EventType.CONTACT_MSG_RECV, self._on_direct_event)
            try:
                await self._core.commands.get_contacts()
            except Exception:
                logger.warning("could not preload contacts; continuing", exc_info=True)
            await self._core.start_auto_message_fetching()
            logger.info("radio connected as %s", self.identity or "companion")
        else:
            logger.info("radio connected (send-only)")

    async def disconnect(self) -> None:
        if self._core is None:
            return
        if self.listening:
            try:
                await self._core.stop_auto_message_fetching()
            except Exception:
                logger.debug("stop_auto_message_fetching failed", exc_info=True)
        try:
            await self._core.disconnect()
        except Exception:
            logger.debug("disconnect failed", exc_info=True)
        self._core = None

    # -- inbound -----------------------------------------------------------

    def _on_channel_event(self, event) -> None:
        payload = event.payload or {}
        index = payload.get("channel_idx")
        if not isinstance(index, int):
            return
        spec = self.config.channel(index) or ChannelSpec(index=index, name=f"#{index}")
        message = ChannelMessage(
            channel=spec,
            text=str(payload.get("text", "")),
            sent_ts=int(payload.get("sender_timestamp") or 0),
            received_ts=int(payload.get("recv_time") or time.time()),
            snr=payload.get("SNR"),
        )
        self._dispatch(self._channel_handlers, message)

    def _on_direct_event(self, event) -> None:
        payload = event.payload or {}
        sender = str(payload.get("pubkey_prefix", "")).lower()
        text = str(payload.get("text", ""))
        if not sender or not text:
            return
        message = DirectMessage(
            sender=sender,
            text=text,
            sender_name=self.contact_name(sender),
            sent_ts=int(payload.get("sender_timestamp") or 0),
            received_ts=int(payload.get("recv_time") or time.time()),
            snr=payload.get("SNR"),
        )
        self._dispatch(self._direct_handlers, message)

    def _dispatch(self, handlers, message) -> None:
        for handler in list(handlers):
            try:
                result = handler(message)
                if inspect.isawaitable(result):
                    _schedule_awaitable(result)
            except Exception:
                logger.exception("radio handler failed for %s", type(message).__name__)

    # -- outbound ----------------------------------------------------------

    async def send_direct(self, recipient: str, text: str) -> None:
        if self._core is None:
            raise RadioError("radio is not connected")
        from meshcore import EventType

        event = await self._core.commands.send_msg_with_retry(
            recipient,
            text,
            max_attempts=self.max_send_attempts,
            flood_after=self.max_send_attempts,
        )
        if event is None:
            raise RadioError("no acknowledgement from the mesh")
        if getattr(event, "type", None) == EventType.ERROR:
            raise RadioError(str(getattr(event, "payload", "MeshCore error")))

    async def send_cli(self, recipient: str, command: str, timeout: float = 20.0) -> str:
        """Send a CLI command to a repeater/room server and wait for its reply."""
        if self._core is None:
            raise RadioError("radio is not connected")
        from meshcore import EventType

        loop = asyncio.get_running_loop()
        reply: asyncio.Future = loop.create_future()

        def capture(message: DirectMessage) -> None:
            if not reply.done() and _matches_prefix(message.sender, recipient):
                reply.set_result(message.text)

        self._direct_handlers.append(capture)
        try:
            event = await self._core.commands.send_cmd(recipient, command)
            if event is None:
                raise RadioError("no acknowledgement from the mesh")
            if getattr(event, "type", None) == EventType.ERROR:
                raise RadioError(str(getattr(event, "payload", "MeshCore error")))
            try:
                return await asyncio.wait_for(reply, timeout=timeout)
            except TimeoutError as exc:
                raise RadioError("no CLI reply from the node") from exc
        finally:
            if capture in self._direct_handlers:
                self._direct_handlers.remove(capture)

    async def send_channel(
        self, index: int, text: str, timestamp: int | None = None
    ) -> None:
        if self._core is None:
            raise RadioError("radio is not connected")
        from meshcore import EventType

        event = await self._core.commands.send_chan_msg(
            index, text, timestamp=timestamp
        )
        if getattr(event, "type", None) == EventType.ERROR:
            raise RadioError(str(getattr(event, "payload", "MeshCore error")))

    async def advert(self, flood: bool = True) -> None:
        if self._core is None:
            raise RadioError("radio is not connected")
        from meshcore import EventType

        event = await self._core.commands.send_advert(flood=flood)
        if getattr(event, "type", None) == EventType.ERROR:
            raise RadioError(str(getattr(event, "payload", "advert failed")))

    async def path_hash_mode(self) -> int:
        if self._core is None:
            raise RadioError("radio is not connected")
        return int(await self._core.commands.get_path_hash_mode())

    async def set_path_hash_mode(self, mode: int) -> None:
        if self._core is None:
            raise RadioError("radio is not connected")
        if mode not in {0, 1, 2}:
            raise RadioError("path hash mode must be 0 (1-byte), 1 (2-byte), or 2 (3-byte)")
        from meshcore import EventType

        event = await self._core.commands.set_path_hash_mode(mode)
        if getattr(event, "type", None) == EventType.ERROR:
            raise RadioError(str(getattr(event, "payload", "set path hash mode failed")))

    async def login(self, recipient: str, password: str) -> None:
        if self._core is None:
            raise RadioError("radio is not connected")
        # Let the firmware compute a route-aware timeout from MSG_SENT; keep a
        # 15s floor so short routes do not get shorter than before.
        event = await self._core.commands.send_login_sync(
            recipient, password, timeout=0, min_timeout=15.0
        )
        if event is None:
            raise RadioError("repeater login failed or timed out")

    async def provision_contact(
        self, public_key: str, name: str, contact_type: int = 1
    ) -> None:
        if self._core is None:
            raise RadioError("radio is not connected")
        from meshcore import EventType

        contact = {
            "public_key": public_key.lower(),
            "type": int(contact_type),
            "flags": 0,
            "out_path": "",
            "out_path_len": 0,
            "out_path_hash_mode": 0,
            "adv_name": name,
            "last_advert": 0,
            "adv_lat": 0.0,
            "adv_lon": 0.0,
        }
        event = await self._core.commands.add_contact(contact)
        if getattr(event, "type", None) == EventType.ERROR:
            raise RadioError(str(getattr(event, "payload", "add contact failed")))

    async def report_error(
        self, source: str, message: str, severity: str = "error"
    ) -> None:
        target = (self.config.operator or "").strip().lower()
        if not target:
            logger.warning("error (no operator): %s: %s", source, message)
            return
        text = fit_to_budget(f"{source.upper()}: {message}", 148)
        try:
            await self.send_direct(target, text)
        except Exception:
            logger.debug("could not deliver error notice", exc_info=True)

    async def telemetry(self, recipient: str) -> list[dict]:
        if self._core is None:
            raise RadioError("radio is not connected")
        # Same route-aware timeout as login: a fixed 15s cut off multi-hop
        # telemetry replies even though the request itself was accepted.
        lpp = await self._core.commands.req_telemetry_sync(
            recipient, timeout=0, min_timeout=15.0
        )
        if lpp is None:
            raise RadioError("telemetry request failed or timed out")
        return lpp

    async def reset_path(self, recipient: str) -> None:
        if self._core is None:
            raise RadioError("radio is not connected")
        from meshcore import EventType

        event = await self._core.commands.reset_path(recipient)
        if getattr(event, "type", None) == EventType.ERROR:
            raise RadioError(str(getattr(event, "payload", "reset path failed")))

    # -- metadata ----------------------------------------------------------

    async def probe(self) -> dict[str, object]:
        """Read device health without sending RF. Direct transports only."""

        if self._core is None:
            raise RadioError("radio is not connected")
        info: dict[str, object] = {
            "identity": self.identity,
            "self_info": dict(self._core.self_info or {}),
        }
        for name, call in (
            ("battery", self._core.commands.get_bat),
            ("radio", self._core.commands.get_stats_radio),
        ):
            try:
                info[name] = _event_payload(await call())
            except Exception as exc:
                info[name] = {"error": f"{exc.__class__.__name__}: {exc}"}

        channels: dict[str, object] = {}
        for index in range(8):
            try:
                channels[str(index)] = _event_payload(
                    await self._core.commands.get_channel(index)
                )
            except Exception as exc:
                channels[str(index)] = {"error": f"{exc.__class__.__name__}: {exc}"}
        info["channels"] = channels
        return info

    async def contacts(self) -> list[Contact]:
        if self._core is None:
            return []
        try:
            await self._core.commands.get_contacts()
        except Exception:
            logger.warning("contact refresh failed", exc_info=True)
        raw = self._core.contacts or {}
        return [_parse_contact(key, value) for key, value in raw.items()]

    def contact_name(self, prefix: str) -> str | None:
        if self._core is None:
            return None
        try:
            contact = self._core.get_contact_by_key_prefix(prefix)
        except Exception:
            return None
        return (contact or {}).get("adv_name") or None

    @property
    def identity(self) -> str | None:
        if self._core is None:
            return None
        info = self._core.self_info or {}
        return info.get("name") if isinstance(info, dict) else None


class FakeRadio:
    """In-memory radio for simulation and tests. Records every send."""

    name = "fake"

    def __init__(self, config: BotConfig, *, on_send: Callable[[str, str], None] | None = None):
        self.config = config
        self.connected = False
        self.sent_direct: list[tuple[str, str]] = []
        self.sent_channel: list[tuple[int, str]] = []
        self.sent_channel_calls: list[tuple[int, str, int | None]] = []
        self.sent_cli: list[tuple[str, str]] = []
        self.cli_reply = ""
        self.contacts_added: list[tuple[str, str, int]] = []
        self.reported_errors: list[tuple[str, str]] = []
        self.bots: dict[str, tuple[str, ...]] = {}
        self.logins: list[tuple[str, str]] = []
        self.telemetry_requests: list[str] = []
        self.reset_paths: list[str] = []
        self.telemetry_payload: list[dict] = []
        self.adverts: list[bool] = []
        self.path_mode = 0
        self.on_send = on_send
        self._contacts: list[Contact] = []
        self._channel_handlers: list[ChannelHandler] = []
        self._direct_handlers: list[DirectHandler] = []

    def on_channel(self, handler: ChannelHandler) -> ChannelHandler:
        self._channel_handlers.append(handler)
        return handler

    def on_direct(self, handler: DirectHandler) -> DirectHandler:
        self._direct_handlers.append(handler)
        return handler

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    def add_contact(self, contact: Contact) -> None:
        self._contacts.append(contact)

    async def contacts(self) -> list[Contact]:
        return list(self._contacts)

    def contact_name(self, prefix: str) -> str | None:
        for contact in self._contacts:
            if contact.prefix.startswith(prefix) or prefix.startswith(contact.prefix):
                return contact.name
        return None

    async def send_channel(
        self, index: int, text: str, timestamp: int | None = None
    ) -> None:
        self.sent_channel.append((index, text))
        self.sent_channel_calls.append((index, text, timestamp))
        if self.on_send:
            self.on_send(f"channel {index}", text)

    async def send_direct(self, recipient: str, text: str) -> None:
        self.sent_direct.append((recipient, text))
        if self.on_send:
            self.on_send(recipient, text)

    async def send_cli(self, recipient: str, command: str, timeout: float = 20.0) -> str:
        self.sent_cli.append((recipient, command))
        return self.cli_reply

    def installed_bots(self) -> dict[str, tuple[str, ...]]:
        return dict(self.bots)

    async def advert(self, flood: bool = True) -> None:
        self.adverts.append(flood)

    async def path_hash_mode(self) -> int:
        return self.path_mode

    async def set_path_hash_mode(self, mode: int) -> None:
        self.path_mode = mode

    async def login(self, recipient: str, password: str) -> None:
        self.logins.append((recipient, password))

    async def provision_contact(
        self, public_key: str, name: str, contact_type: int = 1
    ) -> None:
        self.contacts_added.append((public_key.lower(), name, contact_type))

    async def report_error(
        self, source: str, message: str, severity: str = "error"
    ) -> None:
        self.reported_errors.append((source, message))

    async def telemetry(self, recipient: str) -> list[dict]:
        self.telemetry_requests.append(recipient)
        return list(self.telemetry_payload)

    async def reset_path(self, recipient: str) -> None:
        self.reset_paths.append(recipient)

    async def emit_channel(
        self,
        index: int,
        text: str,
        *,
        sent_ts: int = 0,
        received_ts: int = 0,
        sender: str = "",
        sender_name: str | None = None,
    ) -> None:
        spec = self.config.channel(index) or ChannelSpec(index=index, name=f"#{index}")
        message = ChannelMessage(
            channel=spec,
            text=text,
            sender=sender,
            sender_name=sender_name,
            sent_ts=sent_ts,
            received_ts=received_ts,
        )
        await self._emit(self._channel_handlers, message)

    async def emit_direct(
        self,
        sender: str,
        text: str,
        *,
        sender_name: str | None = None,
        sent_ts: int = 0,
        received_ts: int = 0,
    ) -> None:
        message = DirectMessage(
            sender=sender,
            text=text,
            sender_name=sender_name or self.contact_name(sender),
            sent_ts=sent_ts,
            received_ts=received_ts,
        )
        await self._emit(self._direct_handlers, message)

    @staticmethod
    async def _emit(handlers, message) -> None:
        for handler in list(handlers):
            result = handler(message)
            if inspect.isawaitable(result):
                await result

    @property
    def identity(self) -> str | None:
        return "fake"


class StdoutRadio(FakeRadio):
    """Send-only development radio that prints outbound messages to stdout.

    Useful for smoke-testing a bot without hardware or a meshcore install. It
    does not receive real messages; use ``FakeRadio.emit_*`` in tests or a
    broker/serial/TCP radio to interact with a live mesh.
    """

    name = "stdout"

    def __init__(self, config: BotConfig):
        super().__init__(
            config,
            on_send=lambda target, text: print(f"{target}: {text}", flush=True),
        )

    @property
    def identity(self) -> str | None:
        return "stdout"


def build_radio(config: BotConfig) -> Radio:
    """Pick the transport the config asks for: broker client or direct radio."""

    if config.uses_broker:
        from .broker import BrokerRadio

        return BrokerRadio(config)
    if config.transport == "stdout":
        return StdoutRadio(config)
    if config.transport == "mock":
        return FakeRadio(config)
    return MeshCoreRadio(config)


def serial_port_present(port: str) -> bool:
    """True when the configured serial device exists.

    Windows COM ports are not filesystem paths, so prefer pyserial enumeration and
    fall back to the POSIX device-node check.
    """

    if os.name == "nt" or port.upper().startswith("COM"):
        try:
            from serial.tools import list_ports

            return any(item.device.upper() == port.upper() for item in list_ports.comports())
        except ImportError:
            return port.upper().startswith("COM")
    return Path(port).exists()


def _event_payload(event) -> dict[str, object]:
    return {
        "type": getattr(
            getattr(event, "type", None), "value", str(getattr(event, "type", ""))
        ),
        "payload": getattr(event, "payload", None),
    }


def _parse_contact(key: str, value: object) -> Contact:
    data = value if isinstance(value, dict) else {}
    public_key = data.get("public_key") or key
    prefix = str(public_key)[:12]
    return Contact(
        prefix=prefix,
        name=data.get("adv_name") or None,
        public_key=str(public_key) if public_key else None,
        kind=data.get("adv_type") or data.get("type") or None,
    )


def _schedule_awaitable(awaitable: Awaitable[object]) -> None:
    async def runner() -> None:
        await awaitable

    task = asyncio.create_task(runner())
    task.add_done_callback(_log_task_error)


def _log_task_error(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("async radio handler failed: %s", exc, exc_info=exc)
