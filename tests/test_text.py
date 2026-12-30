import pytest

from meshcore_bot.text import (
    HARD_LIMIT_BYTES,
    ChunkError,
    ascii_safe,
    chunk_text,
    fit_to_budget,
    one_line,
    visible_len,
)


def test_single_chunk_has_no_prefix():
    chunks = chunk_text("hello mesh")
    assert len(chunks) == 1
    assert chunks[0].text == "hello mesh"


def test_multi_chunk_is_prefixed_and_within_limit():
    chunks = chunk_text("word " * 200, limit=60)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.byte_size <= 60
        assert chunk.text.startswith(f"{chunk.index}/{chunk.count} ")


def test_never_splits_utf8_characters():
    chunks = chunk_text("café ☕ 日本語 " * 40, limit=50)
    for chunk in chunks:
        chunk.text.encode("utf-8").decode("utf-8")
        assert chunk.byte_size <= 50


def test_long_word_is_split_hard():
    chunks = chunk_text("x" * 400, limit=40)
    assert len(chunks) > 1
    assert all(chunk.byte_size <= 40 for chunk in chunks)


def test_rejects_limit_above_firmware_max():
    with pytest.raises(ChunkError):
        chunk_text("hello", limit=HARD_LIMIT_BYTES + 1)


def test_empty_text_yields_no_chunks():
    assert chunk_text("   \n  ") == []


def test_one_line_and_visible_len():
    assert one_line("a\n\n b\tc  ") == "a b c"
    assert visible_len("café") == 5


def test_fit_to_budget_is_byte_aware():
    assert fit_to_budget("short", 20) == "short"
    trimmed = fit_to_budget("one two three four five", 12)
    assert visible_len(trimmed) <= 12
    assert trimmed.endswith("...")


def test_ascii_safe_is_lossy_but_safe():
    assert ascii_safe("café ☕") == "cafe ?"
