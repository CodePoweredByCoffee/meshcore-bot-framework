"""A local radio broker: one process owns the device, many bots share it.

Protocol: newline-delimited JSON over TCP on localhost. The protocol has no
authentication: keep the default loopback bind and never expose it publicly.

Server -> client on connect::

    {"type": "hello", "version": 1, "identity": "...", "channels": [[1, "#general"]]}

Server -> client events::

    {"type": "channel", "index": 1, "name": "#general", "text": "...", ...}
    {"type": "direct", "sender": "abc123def456", "text": "...", "sender_name": "Ana", ...}

Client -> server requests::

    {"id": 1, "op": "send_direct", "recipient": "abc123def456", "text": "pong"}
    {"id": 2, "op": "send_channel", "index": 1, "text": "hello", "timestamp": 1760000000}
    {"id": 3, "op": "cli", "recipient": "abc123def456", "command": "power"}
    {"id": 4, "op": "announce", "name": "demo", "commands": ["digest", "stats"]}
    {"id": 5, "op": "contacts"}

Server replies to a request with the same `id` and `ok` / `error`.
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import sys
import time
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any

from .config import BotConfig, ConfigError, configure_logging
from .models import ChannelMessage, ChannelSpec, Contact, DirectMessage
from .radio import MeshCoreRadio, Radio, RadioError, _matches_prefix
from .text import fit_to_budget

logger = logging.getLogger(__name__)

DEFAULT_PORT = 41337
DEFAULT_HOST = "127.0.0.1"
PROTOCOL_VERSION = 1


class BrokerRadio:
    """Client-side `Radio` that talks to a running `RadioBroker`."""

    name = "broker"

    def __init__(self, config: BotConfig, url: str | None = None, *, timeout: float = 30.0):
        self.config = config
        self.url = url or config.broker_url
        self.host, self.port = parse_broker_url(self.url)
        self.timeout = timeout
        self.identity: str | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._reader_task: asyncio.Task | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 1
        self._contacts: list[Contact] = []
        self.bots: dict[str, tuple[str, ...]] = {}
        self.channels: dict[int, str] = {}
        self._channel_handlers: list = []
        self._direct_handlers: list = []
        self._hello = asyncio.Event()
        self._connected = asyncio.Event()
        self._lost = asyncio.Event()
        self._want_connected = False
        self._supervisor: asyncio.Task | None = None
        self._announce: tuple[str, tuple[str, ...]] | None = None
        self._connect_lock = asyncio.Lock()

    # -- registration ------------------------------------------------------

    def on_channel(self, handler):
        self._channel_handlers.append(handler)
        return handler

    def on_direct(self, handler):
        self._direct_handlers.append(handler)
        return handler

    # -- lifecycle ---------------------------------------------------------

    async def connect(self) -> None:
        self._want_connected = True
        await self._connect_once()
        if self._supervisor is None or self._supervisor.done():
            self._supervisor = asyncio.create_task(
                self._supervise(), name="meshcore-broker-supervisor"
            )

    async def _connect_once(self) -> None:
        async with self._connect_lock:
            if self._connected.is_set():
                return
            last_error: Exception | None = None
            for attempt in range(3):
                try:
                    self._reader, self._writer = await asyncio.open_connection(
                        self.host, self.port
                    )
                    break
                except OSError as exc:
                    last_error = exc
                    if attempt < 2:
                        await asyncio.sleep(1.0)
            else:
                raise RadioError(
                    f"cannot reach radio broker at {self.host}:{self.port}: {last_error}"
                )

            self._hello.clear()
            self._lost.clear()
            self._reader_task = asyncio.create_task(
                self._read_loop(), name="meshcore-broker-client"
            )
            try:
                await asyncio.wait_for(self._hello.wait(), timeout=5.0)
            except TimeoutError as exc:
                await self._close_socket()
                raise RadioError("radio broker did not send a hello") from exc
            self._connected.set()
            logger.info("connected to radio broker at %s:%s", self.host, self.port)
            if self._announce is not None:
                name, commands = self._announce
                try:
                    await self._request("announce", name=name, commands=list(commands))
                except Exception:
                    logger.warning("could not re-announce after reconnect", exc_info=True)

    async def _supervise(self) -> None:
        delay = 1.0
        while self._want_connected:
            await self._lost.wait()
            self._lost.clear()
            if not self._want_connected:
                return
            while self._want_connected:
                try:
                    await self._connect_once()
                    logger.info("broker connection restored")
                    break
                except Exception as exc:
                    logger.warning(
                        "broker reconnect failed (%s); retrying in %.0fs", exc, delay
                    )
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30.0)

    async def _close_socket(self) -> None:
        if self._writer is not None:
            self._writer.close()
            try:
                await asyncio.wait_for(self._writer.wait_closed(), timeout=2.0)
            except Exception:
                pass
            self._writer = None

    async def disconnect(self) -> None:
        self._want_connected = False
        if self._supervisor is not None:
            self._supervisor.cancel()
            try:
                await self._supervisor
            except asyncio.CancelledError:
                pass
            self._supervisor = None
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None
        await self._close_socket()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(RadioError("broker disconnected"))
        self._pending.clear()
        self._connected.clear()

    # -- inbound -----------------------------------------------------------

    async def _read_loop(self) -> None:
        assert self._reader is not None
        try:
            while True:
                line = await self._reader.readline()
                if not line:
                    break
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("broker sent invalid JSON; ignoring")
                    continue
                message_id = message.get("id")
                if message_id is not None:
                    future = self._pending.pop(message_id, None)
                    if future is not None and not future.done():
                        future.set_result(message)
                    continue
                kind = message.get("type")
                if kind == "hello":
                    self.identity = message.get("identity")
                    self.channels = {
                        int(index): str(name)
                        for index, name in message.get("channels", [])
                    }
                    self._hello.set()
                elif kind == "channel":
                    self._dispatch(self._channel_handlers, self._channel_message(message))
                elif kind == "direct":
                    self._dispatch(self._direct_handlers, self._direct_message(message))
                elif kind == "bots":
                    self._bots_message(message)
        finally:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(RadioError("broker connection closed"))
            self._pending.clear()
            self._connected.clear()
            if self._want_connected:
                self._lost.set()

    def _channel_message(self, data: dict[str, Any]) -> ChannelMessage:
        index = int(data.get("index", 0))
        spec = self.config.channel(index) or ChannelSpec(
            index=index, name=str(data.get("name") or f"#{index}")
        )
        return ChannelMessage(
            channel=spec,
            text=str(data.get("text", "")),
            sender=str(data.get("sender", "")),
            sender_name=data.get("sender_name"),
            sent_ts=int(data.get("sent_ts") or 0),
            received_ts=int(data.get("received_ts") or 0),
            snr=data.get("snr"),
        )

    def _direct_message(self, data: dict[str, Any]) -> DirectMessage:
        return DirectMessage(
            sender=str(data.get("sender", "")),
            text=str(data.get("text", "")),
            sender_name=data.get("sender_name"),
            sent_ts=int(data.get("sent_ts") or 0),
            received_ts=int(data.get("received_ts") or 0),
            snr=data.get("snr"),
        )

    def _bots_message(self, data: dict[str, Any]) -> None:
        bots = {}
        for item in data.get("bots", []):
            if isinstance(item, dict) and item.get("name"):
                bots[str(item["name"]).lower()] = tuple(
                    str(command) for command in item.get("commands", [])
                )
        self.bots = bots

    def installed_bots(self) -> dict[str, tuple[str, ...]]:
        return dict(self.bots)

    async def announce(self, name: str, commands: list[str]) -> None:
        self._announce = (name, tuple(commands))
        await self._request("announce", name=name, commands=list(commands))

    async def self_info(self) -> dict[str, Any]:
        response = await self._request("self_info")
        info = response.get("info")
        return dict(info) if isinstance(info, dict) else {}

    @staticmethod
    def _dispatch(handlers, message) -> None:
        for handler in list(handlers):
            try:
                result = handler(message)
                if inspect.isawaitable(result):
                    _schedule_awaitable(result)
            except Exception:
                logger.exception("broker handler failed")

    # -- outbound ----------------------------------------------------------

    async def send_direct(self, recipient: str, text: str) -> None:
        await self._request("send_direct", recipient=recipient, text=text)

    async def send_cli(self, recipient: str, command: str, timeout: float = 20.0) -> str:
        response = await self._request(
            "cli",
            recipient=recipient,
            command=command,
            reply_timeout=timeout,
            timeout=max(self.timeout, timeout + 10.0),
        )
        reply = response.get("reply")
        if not isinstance(reply, str):
            raise RadioError("broker returned no CLI reply")
        return reply

    async def provision_contact(
        self, public_key: str, name: str, contact_type: int = 1
    ) -> None:
        await self._request(
            "add_contact",
            public_key=public_key,
            name=name,
            contact_type=contact_type,
        )

    async def report_error(
        self, source: str, message: str, severity: str = "error"
    ) -> None:
        """Hand an operational error to the broker's central, paced queue."""

        try:
            await self._request(
                "error",
                source=source,
                message=message,
                severity=severity,
                timeout=5.0,
            )
        except Exception:
            logger.debug("could not report error to broker", exc_info=True)

    async def send_channel(
        self, index: int, text: str, timestamp: int | None = None
    ) -> None:
        fields: dict[str, Any] = {"index": index, "text": text}
        if timestamp is not None:
            fields["timestamp"] = int(timestamp)
        await self._request("send_channel", **fields)

    async def advert(self, flood: bool = True) -> None:
        await self._request("advert", flood=flood)

    async def path_hash_mode(self) -> int:
        response = await self._request("path_hash_mode")
        return int(response.get("mode", 0))

    async def set_path_hash_mode(self, mode: int) -> None:
        await self._request("set_path_hash_mode", mode=mode)

    async def login(self, recipient: str, password: str) -> None:
        await self._request("login", recipient=recipient, password=password)

    async def telemetry(self, recipient: str) -> list[dict]:
        response = await self._request("telemetry", recipient=recipient)
        lpp = response.get("lpp")
        if not isinstance(lpp, list):
            raise RadioError("broker returned no telemetry")
        return lpp

    async def reset_path(self, recipient: str) -> None:
        await self._request("reset_path", recipient=recipient)

    async def contacts(self) -> list[Contact]:
        response = await self._request("contacts")
        self._contacts = [
            Contact(
                prefix=str(item.get("prefix", "")),
                name=item.get("name"),
                public_key=item.get("public_key"),
                kind=item.get("kind"),
            )
            for item in response.get("contacts", [])
            if isinstance(item, dict)
        ]
        return list(self._contacts)

    def contact_name(self, prefix: str) -> str | None:
        for contact in self._contacts:
            if contact.prefix.startswith(prefix) or prefix.startswith(contact.prefix):
                return contact.name
        return None

    async def _request(
        self, op: str, *, timeout: float | None = None, **fields: Any
    ) -> dict[str, Any]:
        if not self._connected.is_set():
            try:
                await asyncio.wait_for(
                    self._connected.wait(),
                    timeout=self.timeout if timeout is None else timeout,
                )
            except TimeoutError:
                raise RadioError("radio broker is not connected") from None
        if self._writer is None:
            raise RadioError("radio broker is not connected")
        request_id = self._next_id
        self._next_id += 1
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        request = {"id": request_id, "op": op, **fields}
        try:
            self._writer.write(_encode(request))
            await self._writer.drain()
        except (ConnectionResetError, BrokenPipeError, OSError) as exc:
            self._pending.pop(request_id, None)
            if not future.done():
                future.cancel()
            self._connected.clear()
            if self._want_connected:
                self._lost.set()
            raise RadioError("radio broker connection lost") from exc
        try:
            response = await asyncio.wait_for(
                future, timeout=self.timeout if timeout is None else timeout
            )
        except TimeoutError as exc:
            self._pending.pop(request_id, None)
            raise RadioError(f"broker request {op} timed out") from exc
        if not response.get("ok"):
            raise RadioError(str(response.get("error", "broker error")))
        return response


class RadioBroker:
    """Server that owns one `Radio` and fans events out to connected bots."""

    def __init__(
        self,
        config: BotConfig,
        *,
        radio: Radio | None = None,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        queue_size: int = 100,
    ):
        self.config = config
        self.radio = radio or MeshCoreRadio(config)
        self.host = host
        self.port = port
        self.queue_size = queue_size
        self.identity: str | None = None
        self._server: asyncio.AbstractServer | None = None
        self._clients: set[_Client] = set()
        self._send_lock = asyncio.Lock()
        self._cli_waiters: list[tuple[str, asyncio.Future]] = []
        self._bots: dict[str, tuple[str, ...]] = {}
        self._errors: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._error_task: asyncio.Task | None = None
        self._recent_errors: dict[str, float] = {}
        self.error_pace_seconds = 5.0
        self.error_dedup_seconds = 600.0
        self._stop = asyncio.Event()
        self._stopping = False

    async def start(self) -> int:
        self.radio.on_channel(self._on_channel)
        self.radio.on_direct(self._on_direct)
        await self.radio.connect()
        self.identity = self.radio.identity
        self._server = await asyncio.start_server(
            self._handle_client, self.host, self.port
        )
        self._error_task = asyncio.create_task(
            self._error_loop(), name="meshcore-error-bus"
        )
        if self._server.sockets:
            self.port = self._server.sockets[0].getsockname()[1]
        logger.info(
            "radio broker listening on %s:%s for %s",
            self.host,
            self.port,
            self.identity or "companion",
        )
        return self.port

    async def serve(self) -> None:
        await self.start()
        try:
            await self._stop.wait()
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self._stop.set()
        if self._server is not None:
            self._server.close()
        for client in list(self._clients):
            await self._drop_client(client)
        if self._error_task is not None:
            self._error_task.cancel()
            try:
                await self._error_task
            except asyncio.CancelledError:
                pass
            self._error_task = None
        if self._server is not None:
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            except Exception:
                pass
            self._server = None
        await self.radio.disconnect()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        client = _Client(writer=writer, queue=asyncio.Queue(maxsize=self.queue_size))
        client.writer_task = asyncio.create_task(self._writer_loop(client))
        self._clients.add(client)
        await self._send(
            client,
            {
                "type": "hello",
                "version": PROTOCOL_VERSION,
                "identity": self.identity,
                "channels": [[spec.index, spec.name] for spec in self.config.channels],
            },
        )
        await self._send(client, {"type": "bots", "bots": self._bots_payload()})
        logger.info("broker client connected (%d total)", len(self._clients))
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                try:
                    request = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("broker client sent invalid JSON; ignoring")
                    continue
                await self._handle_request(client, request)
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            await self._drop_client(client)

    async def _handle_request(self, client: _Client, request: dict[str, Any]) -> None:
        request_id = request.get("id")
        op = request.get("op")
        try:
            if op == "send_direct":
                async with self._send_lock:
                    await self.radio.send_direct(
                        str(request.get("recipient", "")), str(request.get("text", ""))
                    )
            elif op == "send_channel":
                timestamp = request.get("timestamp")
                if timestamp is not None:
                    try:
                        timestamp = int(timestamp)
                    except (TypeError, ValueError) as exc:
                        raise ValueError("timestamp must be integer epoch seconds") from exc
                    if not 0 <= timestamp <= 0xFFFFFFFF:
                        raise ValueError("timestamp out of 32-bit unsigned range")
                async with self._send_lock:
                    await self.radio.send_channel(
                        int(request.get("index", 0)),
                        str(request.get("text", "")),
                        timestamp=timestamp,
                    )
            elif op == "advert":
                async with self._send_lock:
                    await self.radio.advert(flood=bool(request.get("flood", True)))
            elif op == "path_hash_mode":
                async with self._send_lock:
                    mode = await self.radio.path_hash_mode()
                await self._send(client, {"id": request_id, "ok": True, "mode": mode})
                return
            elif op == "set_path_hash_mode":
                async with self._send_lock:
                    await self.radio.set_path_hash_mode(int(request.get("mode", 0)))
            elif op == "login":
                async with self._send_lock:
                    await self.radio.login(
                        str(request.get("recipient", "")),
                        str(request.get("password", "")),
                    )
            elif op == "add_contact":
                async with self._send_lock:
                    await self.radio.provision_contact(
                        str(request.get("public_key", "")),
                        str(request.get("name", "")),
                        int(request.get("contact_type", 1)),
                    )
            elif op == "error":
                source = (str(request.get("source", "bot")).strip() or "bot")[:32]
                message = str(request.get("message", "")).strip()[:200]
                if message:
                    key = f"{source}|{message}"
                    now = time.monotonic()
                    if (
                        now - self._recent_errors.get(key, 0.0)
                        >= self.error_dedup_seconds
                    ):
                        self._recent_errors[key] = now
                        try:
                            self._errors.put_nowait(
                                {"source": source, "message": message}
                            )
                        except asyncio.QueueFull:
                            logger.warning("error queue full; dropping %s", source)
            elif op == "cli":
                recipient = str(request.get("recipient", "")).lower()
                command = str(request.get("command", ""))
                reply_timeout = float(request.get("reply_timeout", 20.0))
                if not recipient or not command:
                    raise ValueError("cli requires recipient and command")
                future: asyncio.Future = asyncio.get_running_loop().create_future()
                waiter = (recipient, future)
                self._cli_waiters.append(waiter)
                try:
                    async with self._send_lock:
                        text = await self.radio.send_cli(
                            recipient, command, reply_timeout
                        )
                    if not text:
                        try:
                            text = await asyncio.wait_for(
                                future, timeout=reply_timeout
                            )
                        except TimeoutError as exc:
                            raise RadioError("no CLI reply from the node") from exc
                finally:
                    if waiter in self._cli_waiters:
                        self._cli_waiters.remove(waiter)
                await self._send(client, {"id": request_id, "ok": True, "reply": text})
                return
            elif op == "telemetry":
                async with self._send_lock:
                    lpp = await self.radio.telemetry(str(request.get("recipient", "")))
                await self._send(client, {"id": request_id, "ok": True, "lpp": lpp})
                return
            elif op == "reset_path":
                async with self._send_lock:
                    await self.radio.reset_path(str(request.get("recipient", "")))
            elif op == "contacts":
                contacts = await self.radio.contacts()
                await self._send(
                    client,
                    {
                        "id": request_id,
                        "ok": True,
                        "contacts": [
                            {
                                "prefix": contact.prefix,
                                "name": contact.name,
                                "public_key": contact.public_key,
                                "kind": contact.kind,
                            }
                            for contact in contacts
                        ],
                    },
                )
                return
            elif op == "identity":
                await self._send(
                    client, {"id": request_id, "ok": True, "identity": self.identity}
                )
                return
            elif op == "announce":
                name = str(request.get("name", "")).strip().lower()
                if not name:
                    raise ValueError("announce requires name")
                commands = tuple(
                    sorted(
                        {
                            str(command).strip().lower()
                            for command in request.get("commands", [])
                            if str(command).strip()
                        }
                    )
                )
                client.bot_name = name
                if self._bots.get(name) != commands:
                    self._bots[name] = commands
                    self._broadcast({"type": "bots", "bots": self._bots_payload()})
            elif op == "self_info":
                info: dict[str, Any] = {}
                probe = getattr(self.radio, "probe", None)
                if callable(probe):
                    try:
                        info = (await probe()).get("self_info") or {}
                    except Exception:
                        info = {}
                await self._send(
                    client, {"id": request_id, "ok": True, "info": info}
                )
                return
            else:
                raise ValueError(f"unknown op {op!r}")
            await self._send(client, {"id": request_id, "ok": True})
        except Exception as exc:
            logger.warning("broker request %s failed: %s", op, exc)
            await self._send(
                client,
                {
                    "id": request_id,
                    "ok": False,
                    "error": f"{exc.__class__.__name__}: {exc}",
                },
            )

    async def _writer_loop(self, client: _Client) -> None:
        while True:
            payload = await client.queue.get()
            try:
                client.writer.write(payload)
                await client.writer.drain()
            except (ConnectionResetError, BrokenPipeError):
                return

    async def _send(self, client: _Client, message: dict[str, Any]) -> None:
        try:
            client.queue.put_nowait(_encode(message))
        except asyncio.QueueFull:
            logger.warning("broker client queue full; dropping a message")

    def _broadcast(self, message: dict[str, Any]) -> None:
        payload = _encode(message)
        for client in list(self._clients):
            try:
                client.queue.put_nowait(payload)
            except asyncio.QueueFull:
                logger.warning("broker client queue full; dropping an event")

    def _on_channel(self, message: ChannelMessage) -> None:
        self._broadcast(
            {
                "type": "channel",
                "index": message.channel.index,
                "name": message.channel.name,
                "text": message.text,
                "sender": message.sender,
                "sender_name": message.sender_name,
                "sent_ts": message.sent_ts,
                "received_ts": message.received_ts,
                "snr": message.snr,
            }
        )

    def _on_direct(self, message: DirectMessage) -> None:
        for recipient, future in list(self._cli_waiters):
            if not future.done() and _matches_prefix(message.sender, recipient):
                future.set_result(message.text)
                break
        self._broadcast(
            {
                "type": "direct",
                "sender": message.sender,
                "sender_name": message.sender_name,
                "text": message.text,
                "sent_ts": message.sent_ts,
                "received_ts": message.received_ts,
                "snr": message.snr,
            }
        )

    def _bots_payload(self) -> list[dict[str, Any]]:
        return [
            {"name": name, "commands": list(commands)}
            for name, commands in sorted(self._bots.items())
        ]

    async def _error_loop(self) -> None:
        """One central error queue: first in, first sent, paced and deduped."""

        while True:
            item = await self._errors.get()
            operator = (self.config.operator or "").strip().lower()
            if not operator:
                logger.warning(
                    "error notice has no operator: %s: %s",
                    item["source"],
                    item["message"],
                )
                continue
            text = fit_to_budget(
                f"{item['source'].upper()}: {item['message']}", 148
            )
            try:
                async with self._send_lock:
                    await self.radio.send_direct(operator, text)
                logger.info("error notice sent to %s: %s", operator, text)
            except Exception:
                logger.exception("could not deliver error notice")
            await asyncio.sleep(self.error_pace_seconds)

    async def _drop_client(self, client: _Client) -> None:
        if client not in self._clients:
            return
        self._clients.discard(client)
        name = client.bot_name
        if name and not any(c.bot_name == name for c in self._clients):
            if self._bots.pop(name, None) is not None:
                self._broadcast({"type": "bots", "bots": self._bots_payload()})
        if client.writer_task is not None:
            client.writer_task.cancel()
            try:
                await client.writer_task
            except asyncio.CancelledError:
                pass
        client.writer.close()
        try:
            await asyncio.wait_for(client.writer.wait_closed(), timeout=2.0)
        except Exception:
            pass
        logger.info("broker client disconnected (%d left)", len(self._clients))


@dataclass(eq=False)
class _Client:
    writer: asyncio.StreamWriter
    queue: asyncio.Queue
    writer_task: asyncio.Task | None = field(default=None)
    bot_name: str | None = field(default=None)


def parse_broker_url(url: str) -> tuple[str, int]:
    text = (url or "").strip()
    if text.startswith("tcp://"):
        text = text[6:]
    if not text:
        return DEFAULT_HOST, DEFAULT_PORT
    if ":" in text:
        host, _, port = text.rpartition(":")
        return host or DEFAULT_HOST, int(port)
    return text, DEFAULT_PORT


def _encode(message: dict[str, Any]) -> bytes:
    return (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")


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
        logger.error("async broker handler failed: %s", exc, exc_info=exc)


# -- CLI -------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="meshcore-broker",
        description="Own one MeshCore radio and share it with multiple bot processes.",
    )
    parser.add_argument("--transport", choices=["serial", "tcp"], default=None)
    parser.add_argument("--serial-port")
    parser.add_argument("--serial-baud", type=int)
    parser.add_argument("--tcp-host")
    parser.add_argument("--tcp-port", type=int)
    parser.add_argument("--channels", help="comma-separated index:name pairs")
    parser.add_argument("--bind", default=DEFAULT_HOST, help="listen address")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="listen port")
    parser.add_argument("--live", action="store_true", help="acknowledge RF transmission")
    parser.add_argument("--data-dir")
    parser.add_argument("-v", "--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = BotConfig.from_env(
            "MESHCORE_BROKER",
            name="broker",
            channels=args.channels if args.channels is not None else None,
            data_dir=args.data_dir,
        )
        changes: dict[str, object] = {}
        for key in ("transport", "serial_port", "serial_baud", "tcp_host", "tcp_port"):
            value = getattr(args, key)
            if value is not None:
                changes[key] = value
        if changes:
            config = config.with_overrides(**changes)
        config.require_live(args.live)
        configure_logging(config, args.verbose)
    except (ConfigError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    async def run() -> None:
        await RadioBroker(config, host=args.bind, port=args.port).serve()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        return 130
    except RadioError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
