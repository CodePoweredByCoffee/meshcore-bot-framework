"""Repeater telemetry watcher: login, sample hourly, store history.

The watcher is transport-agnostic. It uses the `Radio` protocol, so it works
against direct serial/TCP or the shared broker, and against `FakeRadio` in tests.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .models import Contact
from .radio import Radio
from .store import SqliteStore

logger = logging.getLogger(__name__)


class RelayError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RelayConfig:
    node: str
    password: str
    db_path: Path
    interval_seconds: int = 3600
    sample_on_start: bool = True
    hour_offset_seconds: int = 30
    sample_attempts: int = 2
    retry_delay_seconds: float = 5.0


@dataclass(frozen=True, slots=True)
class RelaySample:
    node: str
    hour_ts: int
    battery_pct: float | None
    battery_v: float | None
    temp_c: float | None
    raw: str = ""


SCHEMA = """
CREATE TABLE IF NOT EXISTS relay_samples (
    id          INTEGER PRIMARY KEY,
    node        TEXT    NOT NULL,
    hour_ts     INTEGER NOT NULL,
    battery_pct REAL,
    battery_v   REAL,
    temp_c      REAL,
    raw         TEXT NOT NULL DEFAULT '',
    UNIQUE(node, hour_ts)
);
CREATE INDEX IF NOT EXISTS idx_relay_samples_node
    ON relay_samples(node, hour_ts);
"""


class RelayStore(SqliteStore):
    def __init__(self, path: Path | str, *, create: bool = True):
        if not create and not Path(path).exists():
            raise FileNotFoundError(str(path))
        super().__init__(path)
        if create:
            self.migrate(SCHEMA)

    def add(self, sample: RelaySample) -> None:
        self.execute(
            "INSERT OR REPLACE INTO relay_samples "
            "(node, hour_ts, battery_pct, battery_v, temp_c, raw) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                sample.node,
                sample.hour_ts,
                sample.battery_pct,
                sample.battery_v,
                sample.temp_c,
                sample.raw,
            ),
        )
        self.commit()

    def samples_between(
        self, node: str, start_ts: int, end_ts: int
    ) -> list[RelaySample]:
        rows = self.query(
            "SELECT * FROM relay_samples "
            "WHERE lower(node) = lower(?) AND hour_ts >= ? AND hour_ts < ? "
            "ORDER BY hour_ts",
            (node, start_ts, end_ts),
        )
        return [_row_to_sample(row) for row in rows]

    def latest(self, node: str) -> RelaySample | None:
        row = self.query_one(
            "SELECT * FROM relay_samples WHERE lower(node) = lower(?) "
            "ORDER BY hour_ts DESC LIMIT 1",
            (node,),
        )
        return _row_to_sample(row) if row is not None else None


def _row_to_sample(row) -> RelaySample:
    return RelaySample(
        node=row["node"],
        hour_ts=row["hour_ts"],
        battery_pct=row["battery_pct"],
        battery_v=row["battery_v"],
        temp_c=row["temp_c"],
        raw=row["raw"],
    )


def parse_lpp(items: object) -> dict[str, float | None]:
    """Extract battery percentage, voltage, and temperature from LPP readings."""

    result: dict[str, float | None] = {
        "battery_pct": None,
        "battery_v": None,
        "temp_c": None,
    }
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type", "")).lower()
        value = item.get("value")
        if not isinstance(value, (int, float)):
            continue
        if kind in {"temperature", "temp"} and result["temp_c"] is None:
            result["temp_c"] = float(value)
        elif kind in {"voltage", "battery voltage"} and result["battery_v"] is None:
            result["battery_v"] = float(value)
        elif kind in {"percentage", "battery", "battery percentage"} and result[
            "battery_pct"
        ] is None:
            result["battery_pct"] = float(value)
    return result


def find_contact(contacts: Sequence[Contact], target: str) -> Contact | None:
    wanted = target.strip().lower()
    for contact in contacts:
        if (contact.name or "").lower() == wanted:
            return contact
        prefix = contact.prefix.lower()
        if prefix and (prefix.startswith(wanted) or wanted.startswith(prefix)):
            return contact
    return None


def seconds_until_next_hour(now: float, offset_seconds: int = 30) -> float:
    offset = max(0, min(3599, offset_seconds))
    current = int(now)
    hour_start = current - current % 3600
    next_run = hour_start + offset
    if next_run <= current:
        next_run += 3600
    return float(max(30, next_run - current))


class RelayWatcher:
    def __init__(
        self,
        config: RelayConfig,
        radio: Radio,
        store: RelayStore,
        *,
        clock=time.time,
        sleep=asyncio.sleep,
    ):
        self.config = config
        self.radio = radio
        self.store = store
        self._clock = clock
        self._sleep = sleep
        self._stop = asyncio.Event()

    async def sample_once(self) -> RelaySample:
        contacts = await self.radio.contacts()
        contact = find_contact(contacts, self.config.node)
        if contact is None:
            raise RelayError(f"repeater {self.config.node!r} not found")
        key = contact.public_key or contact.prefix
        if not key:
            raise RelayError("repeater has no public key")
        if not contact.public_key:
            raise RelayError("repeater contact has no full public key")

        await self.radio.login(contact.public_key, self.config.password)
        lpp = await self.radio.telemetry(contact.public_key)
        parsed = parse_lpp(lpp)
        if all(value is None for value in parsed.values()):
            raise RelayError("telemetry had no battery/temperature fields")

        sample = RelaySample(
            node=contact.name or self.config.node,
            hour_ts=int(self._clock()) // 3600 * 3600,
            battery_pct=parsed["battery_pct"],
            battery_v=parsed["battery_v"],
            temp_c=parsed["temp_c"],
            raw=json.dumps(lpp, separators=(",", ":")),
        )
        self.store.add(sample)
        return sample

    async def safe_sample(self) -> RelaySample | None:
        attempts = max(1, self.config.sample_attempts)
        for attempt in range(1, attempts + 1):
            try:
                sample = await self.sample_once()
            except Exception:
                logger.exception("relay sample failed (attempt %d/%d)", attempt, attempts)
                if attempt < attempts and not self._stop.is_set():
                    await self._reset_contact_path()
                    await self._sleep(max(0.0, self.config.retry_delay_seconds))
                    continue
                reporter = getattr(self.radio, "report_error", None)
                if callable(reporter):
                    try:
                        await reporter("relay-watcher", "telemetry sample failed")
                    except Exception:
                        logger.debug("could not report relay error", exc_info=True)
                return None
            logger.info(
                "relay sample %s temp=%sC battery=%s%% voltage=%sV",
                sample.node,
                sample.temp_c,
                sample.battery_pct,
                sample.battery_v,
            )
            return sample
        return None

    async def _reset_contact_path(self) -> None:
        reset = getattr(self.radio, "reset_path", None)
        if not callable(reset):
            return
        try:
            contacts = await self.radio.contacts()
            contact = find_contact(contacts, self.config.node)
            if contact is not None and contact.public_key:
                await reset(contact.public_key)
                logger.info("reset routing path for %s before retry", self.config.node)
        except Exception:
            logger.debug("could not reset repeater path", exc_info=True)

    async def run(self) -> None:
        logger.info(
            "relay watcher for %s every %ss; db=%s",
            self.config.node,
            self.config.interval_seconds,
            self.config.db_path,
        )
        if self.config.sample_on_start:
            await self.safe_sample()
        while not self._stop.is_set():
            if self.config.interval_seconds == 3600:
                delay = seconds_until_next_hour(
                    self._clock(), self.config.hour_offset_seconds
                )
            else:
                delay = float(max(60, self.config.interval_seconds))
            await self._sleep(delay)
            if self._stop.is_set():
                break
            await self.safe_sample()

    def stop(self) -> None:
        self._stop.set()
