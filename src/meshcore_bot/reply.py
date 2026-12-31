"""Turn arbitrary text into polite, byte-budgeted MeshCore replies."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from .config import BotConfig
from .limits import ChunkBudget
from .models import Chunk, SendReceipt
from .radio import Radio
from .text import PREFIX_RESERVE_BYTES, chunk_text, fit_to_budget

logger = logging.getLogger(__name__)


class Replier:
    """Chunk, trim, pace, budget, and send. Fails closed on radio errors."""

    def __init__(
        self,
        config: BotConfig,
        radio: Radio,
        *,
        clock: Callable[[], float] = time.time,
        budget: ChunkBudget | None = None,
    ):
        self.config = config
        self.radio = radio
        self.clock = clock
        self.budget = budget or ChunkBudget(config.chunks_per_hour)
        self._last_notice: dict[str, float] = {}

    def prepare(self, text: str) -> list[Chunk]:
        """Fit text to the reply caps and return byte-safe chunks."""

        per_chunk = self.config.chunk_bytes - PREFIX_RESERVE_BYTES
        total_budget = max(1, self.config.max_reply_chunks * per_chunk)
        trimmed = fit_to_budget(text, total_budget)
        return chunk_text(
            trimmed, limit=self.config.chunk_bytes, numbered=self.config.chunk_numbering
        )

    async def direct(self, recipient: str, text: str) -> SendReceipt:
        return await self._send(
            target=recipient,
            text=text,
            sender=self.radio.send_direct,
        )

    async def channel(self, index: int, text: str) -> SendReceipt:
        if not self.config.allow_channel_replies:
            return SendReceipt(
                ok=False,
                target=f"channel {index}",
                error="channel replies are disabled (set allow_channel_replies)",
            )
        return await self._send(
            target=f"channel {index}",
            text=text,
            sender=lambda target, payload: self.radio.send_channel(index, payload),
        )

    async def _send(self, *, target: str, text: str, sender) -> SendReceipt:
        chunks = self.prepare(text)
        if not chunks:
            return SendReceipt(ok=False, target=target, error="empty reply")

        now = float(self.clock())
        if not self.budget.can_send(len(chunks), now):
            logger.warning("airtime budget exhausted; dropping reply to %s", target)
            await self._notice(target, "airtime limit reached; try again shortly")
            return SendReceipt(
                ok=False,
                target=target,
                chunks=tuple(chunks),
                error="airtime budget exhausted",
            )

        sent = 0
        for position, chunk in enumerate(chunks):
            if position and self.config.chunk_delay_seconds > 0:
                await asyncio.sleep(self.config.chunk_delay_seconds)
            try:
                await sender(target, chunk.text)
            except Exception as exc:
                error = f"{exc.__class__.__name__}: {exc}"
                logger.warning("reply to %s failed at chunk %d: %s", target, position + 1, error)
                self.budget.record(sent, now)
                await self._notice(target, "reply failed; try again shortly")
                return SendReceipt(
                    ok=False,
                    target=target,
                    sent=sent,
                    chunks=tuple(chunks),
                    error=error,
                )
            sent += 1

        self.budget.record(sent, now)
        return SendReceipt(ok=True, target=target, sent=sent, chunks=tuple(chunks))

    async def _notice(self, target: str, text: str) -> None:
        """Best-effort direct notice that bypasses the airtime budget, once a minute."""

        if not _looks_like_direct(target):
            return
        now = float(self.clock())
        last = self._last_notice.get(target)
        if last is not None and now - last < 60.0:
            return
        self._last_notice[target] = now
        try:
            await self.radio.send_direct(target, text)
        except Exception:
            logger.debug("could not deliver notice to %s", target, exc_info=True)


def _looks_like_direct(target: str) -> bool:
    value = (target or "").strip().lower()
    return len(value) >= 8 and all(char in "0123456789abcdef" for char in value)
