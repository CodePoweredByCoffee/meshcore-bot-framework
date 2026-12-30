from meshcore_bot.duration import format_duration, parse_duration


def test_units():
    assert parse_duration("90m", default_seconds=1, max_seconds=10**6) == 5400
    assert parse_duration("6h", default_seconds=1, max_seconds=10**6) == 21600
    assert parse_duration("2d", default_seconds=1, max_seconds=10**6) == 172800


def test_defaults_and_clamps():
    assert parse_duration("", default_seconds=3600, max_seconds=7200) == 3600
    assert parse_duration("nonsense", default_seconds=3600, max_seconds=7200) == 3600
    assert parse_duration("all", default_seconds=3600, max_seconds=7200) == 7200
    assert parse_duration("30d", default_seconds=3600, max_seconds=7200) == 7200
    assert parse_duration("0s", default_seconds=3600, max_seconds=7200) == 60


def test_labels():
    assert format_duration(21600) == "6h"
    assert format_duration(5400) == "90m"
    assert format_duration(172800) == "2d"
    assert format_duration(45) == "45s"
