"""Human-friendly durations: `90m`, `6h`, `2d`, `all`."""

from __future__ import annotations

import re

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_PATTERN = re.compile(r"^(\d+)\s*([smhd]?)$")


def parse_duration(text: str, *, default_seconds: int, max_seconds: int) -> int:
    """Parse a duration into seconds, clamped to `[60, max_seconds]`.

    Empty, invalid, or missing input falls back to the default rather than
    raising: a chat bot should answer, not fail.
    """

    value = (text or "").strip().lower()
    if not value:
        return min(default_seconds, max_seconds)
    if value in {"all", "max", "everything"}:
        return max_seconds
    match = _PATTERN.match(value)
    if not match:
        return min(default_seconds, max_seconds)
    amount = int(match.group(1))
    unit = match.group(2) or "h"
    return max(60, min(amount * _UNITS[unit], max_seconds))


def format_duration(seconds: int) -> str:
    """Compact label: `6h`, `90m`, `2d`, or `45s`."""

    if seconds % 86400 == 0 and seconds >= 86400:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0 and seconds >= 3600:
        return f"{seconds // 3600}h"
    if seconds % 60 == 0:
        return f"{seconds // 60}m"
    return f"{seconds}s"
