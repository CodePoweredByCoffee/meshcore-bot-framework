"""Minimal daily scheduling helpers used by `Bot.daily()`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo


def parse_hhmm(value: str) -> time:
    """Parse `05:30` (or `5:30`) into a `datetime.time`."""

    text = (value or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise ValueError(f"time must be HH:MM, got {value!r}")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"time out of range: {value!r}")
    return time(hour=hour, minute=minute)


@dataclass(frozen=True, slots=True)
class DailySchedule:
    """A wall-clock time in a named time zone."""

    hhmm: str
    tz: str | None = None

    def __post_init__(self) -> None:
        parse_hhmm(self.hhmm)

    def _zone(self):
        return ZoneInfo(self.tz) if self.tz else None

    def next_after(self, now: datetime | None = None) -> datetime:
        zone = self._zone()
        if now is None:
            now = datetime.now(zone) if zone else datetime.now().astimezone()
        elif now.tzinfo is None:
            now = now.replace(tzinfo=zone) if zone else now.astimezone()
        elif zone is not None:
            now = now.astimezone(zone)

        target = parse_hhmm(self.hhmm)
        candidate = now.replace(
            hour=target.hour, minute=target.minute, second=0, microsecond=0
        )
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate

    def seconds_until_next(self, now: datetime | None = None) -> float:
        current = now or (
            datetime.now(self._zone()) if self._zone() else datetime.now().astimezone()
        )
        if current.tzinfo is None:
            current = current.replace(tzinfo=self._zone())
        return max(0.0, (self.next_after(current) - current).total_seconds())
