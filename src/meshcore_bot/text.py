"""Byte-safe text handling for MeshCore's 160-byte message limit.

MeshCore firmware caps channel and direct text at 160 UTF-8 bytes
(``MAX_TEXT_LEN = 10 * CIPHER_BLOCK_SIZE``). This module never splits a UTF-8
character and adds an ``n/m`` prefix only when a reply needs more than one
message.
"""

from __future__ import annotations

import re
import unicodedata

from .models import Chunk

HARD_LIMIT_BYTES = 160
MAX_CHUNKS = 99
DEFAULT_LIMIT_BYTES = 150

# Worst-case "99/99 " is 6 bytes; 8 leaves a small formatting margin.
PREFIX_RESERVE_BYTES = 8


class ChunkError(ValueError):
    pass


def one_line(value: str) -> str:
    """Collapse all whitespace (including newlines) into single spaces."""

    return " ".join(str(value).replace("\u00a0", " ").split())


def ascii_safe(value: str, replacement: str = "?") -> str:
    """Best-effort ASCII. Lossy by design; useful when a bot needs strict bytes."""

    value = (
        value.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2026", "...")
    )
    normalized = unicodedata.normalize("NFKD", value)
    # Drop combining marks (accents) so "café" becomes "cafe", then replace any
    # remaining non-ASCII symbol with a visible placeholder.
    stripped = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return stripped.encode("ascii", "replace").decode("ascii").replace("\ufffd", replacement)


def chunk_text(
    text: str,
    limit: int = DEFAULT_LIMIT_BYTES,
    *,
    preserve_lines: bool = False,
    numbered: bool = True,
) -> list[Chunk]:
    """Split `text` into chunks whose encoded size never exceeds `limit` bytes.

    A single-chunk reply has no prefix. Multi-chunk replies are prefixed
    ``n/m `` so the receiver can reassemble them.

    `preserve_lines=True` keeps intentional line breaks (digests, alert blocks)
    and packs whole lines where possible. The default collapses to one line,
    which is what most DM replies want.
    """

    if limit > HARD_LIMIT_BYTES:
        raise ChunkError(f"limit {limit} exceeds MeshCore hard limit {HARD_LIMIT_BYTES}")
    if limit < 24:
        raise ChunkError("limit is too small for a prefix and content")

    body = _body(text, preserve_lines)
    if not body:
        return []

    wrap = _wrap_lines if preserve_lines else _wrap_words
    pieces = wrap(body, limit)
    for _ in range(4):
        count = len(pieces)
        reserve = len(f"{count}/{count} ") if (numbered and count > 1) else 0
        candidate = wrap(body, limit - reserve)
        if candidate == pieces:
            break
        pieces = candidate

    if len(pieces) > MAX_CHUNKS:
        raise ChunkError(f"message needs {len(pieces)} chunks; refusing to flood the mesh")

    count = len(pieces)
    chunks: list[Chunk] = []
    for index, body_piece in enumerate(pieces, start=1):
        prefix = f"{index}/{count} " if (numbered and count > 1) else ""
        assembled = prefix + body_piece
        if len(assembled.encode("utf-8")) > limit:  # safety net for exotic input
            raise ChunkError("internal error: chunk exceeded byte limit")
        chunks.append(Chunk(index=index, count=count, text=assembled))
    return chunks


def fit_to_budget(text: str, budget: int, ellipsis: str = "...") -> str:
    """Trim `text` to at most `budget` bytes on a word boundary."""

    body = one_line(text)
    if budget <= 0:
        return ""
    if len(body.encode("utf-8")) <= budget:
        return body
    if budget <= len(ellipsis):
        return _split_hard(body, budget)[0]

    limit = budget - len(ellipsis)
    words: list[str] = []
    used = 0
    for word in body.split():
        extra = len(word.encode("utf-8")) + (1 if words else 0)
        if used + extra > limit:
            break
        words.append(word)
        used += extra
    if not words:
        return _split_hard(body, budget)[0]
    return " ".join(words).rstrip(" ,.;:-|") + ellipsis


def visible_len(text: str) -> int:
    """Encoded size of a string, for callers that think in bytes."""

    return len(text.encode("utf-8"))


def _body(text: str, preserve_lines: bool) -> str:
    if not preserve_lines:
        return one_line(text)
    lines = [one_line(line) for line in str(text).splitlines() if line.strip()]
    return "\n".join(lines)


def _wrap_lines(text: str, limit: int) -> list[str]:
    """Pack whole lines where possible so chunks do not start mid-story."""

    lines = [line for line in text.splitlines() if line.strip()]
    chunks: list[str] = []
    current = ""
    for line in lines:
        pieces = [line] if len(line.encode("utf-8")) <= limit else _wrap_words(line, limit)
        for piece in pieces:
            candidate = piece if not current else f"{current}\n{piece}"
            if len(candidate.encode("utf-8")) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = piece
    if current:
        chunks.append(current)
    return chunks


def _wrap_words(text: str, limit: int) -> list[str]:
    if limit <= 0:
        raise ChunkError("limit must be positive")
    pieces: list[str] = []
    current = ""
    for word in text.split():
        candidate = word if not current else f"{current} {word}"
        if len(candidate.encode("utf-8")) <= limit:
            current = candidate
            continue
        if current:
            pieces.append(current)
        if len(word.encode("utf-8")) > limit:
            split = _split_hard(word, limit)
            pieces.extend(split[:-1])
            current = split[-1]
        else:
            current = word
    if current:
        pieces.append(current)
    return pieces


def _split_hard(unit: str, limit: int) -> list[str]:
    """Split one over-long token without breaking a UTF-8 code point."""

    pieces: list[str] = []
    current = ""
    for char in unit:
        candidate = current + char
        if len(candidate.encode("utf-8")) > limit:
            if current:
                pieces.append(current)
            current = char
        else:
            current = candidate
    if current:
        pieces.append(current)
    return pieces


def is_ascii(text: str) -> bool:
    return bool(re.fullmatch(r"[\x20-\x7e]*", text))
