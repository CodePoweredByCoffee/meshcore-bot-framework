"""Shared CLI arguments for bots. Apps keep their own subcommands."""

from __future__ import annotations

import argparse
from pathlib import Path

from .config import VALID_TRANSPORTS, BotConfig


def add_common_arguments(
    parser: argparse.ArgumentParser, *, version: str | None = None
) -> argparse.ArgumentParser:
    parser.add_argument("--data-dir", help="override the data directory")
    parser.add_argument(
        "--transport", choices=sorted(VALID_TRANSPORTS), help="override the radio transport"
    )
    parser.add_argument(
        "--live", action="store_true", help="acknowledge RF transmission (also needs LIVE=1)"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    if version:
        parser.add_argument("--version", action="version", version=f"%(prog)s {version}")
    return parser


def config_from_args(config: BotConfig, args: argparse.Namespace) -> BotConfig:
    """Apply the shared CLI overrides without mutating the original config."""

    changes: dict[str, object] = {}
    data_dir = getattr(args, "data_dir", None)
    if data_dir:
        changes["data_dir"] = Path(data_dir).expanduser()
    transport = getattr(args, "transport", None)
    if transport:
        changes["transport"] = transport
    return config.with_overrides(**changes) if changes else config
