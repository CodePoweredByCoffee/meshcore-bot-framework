"""Airtime etiquette: per-key cooldowns and a rolling global chunk budget."""

from __future__ import annotations

from collections import defaultdict, deque


class RateLimiter:
    """Cooldown plus hourly quota for arbitrary keys.

    A key is usually ``sender`` or ``sender|command``. `cooldown` and `per_hour`
    of zero mean unlimited.
    """

    def __init__(self, cooldown_seconds: int = 0, per_hour: int = 0):
        self.cooldown_seconds = max(0, cooldown_seconds)
        self.per_hour = max(0, per_hour)
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, now: float) -> tuple[bool, str | None]:
        events = self._events[key]
        self._prune(events, now)
        if self.cooldown_seconds and events and now - events[-1] < self.cooldown_seconds:
            remaining = int(self.cooldown_seconds - (now - events[-1])) + 1
            return False, f"cooldown {remaining}s"
        if self.per_hour and len(events) >= self.per_hour:
            return False, "hourly limit reached"
        return True, None

    def record(self, key: str, now: float) -> None:
        self._events[key].append(now)

    def _prune(self, events: deque[float], now: float) -> None:
        while events and events[0] <= now - 3600:
            events.popleft()


class ChunkBudget:
    """A rolling hourly cap on outbound chunks across all recipients."""

    def __init__(self, per_hour: int = 0):
        self.per_hour = max(0, per_hour)
        self._sent: deque[float] = deque()

    def can_send(self, count: int, now: float) -> bool:
        if self.per_hour == 0:
            return True
        self._prune(now)
        return len(self._sent) + count <= self.per_hour

    def record(self, count: int, now: float) -> None:
        if count > 0:
            self._sent.extend([now] * count)

    def remaining(self, now: float) -> int:
        if self.per_hour == 0:
            return 2**31
        self._prune(now)
        return max(0, self.per_hour - len(self._sent))

    def _prune(self, now: float) -> None:
        while self._sent and self._sent[0] <= now - 3600:
            self._sent.popleft()
