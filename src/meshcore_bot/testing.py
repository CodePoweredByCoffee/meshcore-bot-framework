"""Helpers for writing a bot's own test suite without a radio."""

from __future__ import annotations

from pathlib import Path

from .config import BotConfig
from .models import DirectMessage
from .radio import FakeRadio


def make_config(tmp_path: Path | str, *, prefix: str = "TESTBOT", **overrides) -> BotConfig:
    """A fast, offline config: no pacing, a generous budget, one test channel."""

    config = BotConfig.from_env(prefix, data_dir=tmp_path, channels="1:#test")
    defaults: dict[str, object] = {
        "transport": "stdout",
        "chunk_delay_seconds": 0.0,
        "chunks_per_hour": 1000,
    }
    defaults.update(overrides)
    return config.with_overrides(**defaults)


def fake_radio(config: BotConfig) -> FakeRadio:
    return FakeRadio(config)


async def send_command(
    bot,
    sender: str,
    text: str,
    *,
    sender_name: str | None = None,
):
    """Deliver a DM to the bot exactly as the radio would."""

    return await bot.handle_direct(
        DirectMessage(sender=sender, text=text, sender_name=sender_name)
    )
