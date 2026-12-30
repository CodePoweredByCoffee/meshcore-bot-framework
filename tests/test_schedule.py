from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from meshcore_bot.schedule import DailySchedule, parse_hhmm


def test_parse_hhmm():
    assert parse_hhmm("05:30").hour == 5
    assert parse_hhmm("5:30").minute == 30
    with pytest.raises(ValueError):
        parse_hhmm("25:00")
    with pytest.raises(ValueError):
        parse_hhmm("nope")


def test_next_run_today_and_tomorrow():
    zone = ZoneInfo("UTC")
    schedule = DailySchedule("05:30", "UTC")

    before = datetime(2026, 1, 1, 4, 0, tzinfo=zone)
    assert schedule.next_after(before) == datetime(2026, 1, 1, 5, 30, tzinfo=zone)

    after = datetime(2026, 1, 1, 6, 0, tzinfo=zone)
    assert schedule.next_after(after) == datetime(2026, 1, 2, 5, 30, tzinfo=zone)


def test_seconds_until_next_is_positive():
    zone = ZoneInfo("UTC")
    now = datetime(2026, 1, 1, 4, 0, tzinfo=zone)
    schedule = DailySchedule("05:30", "UTC")
    assert schedule.seconds_until_next(now) == 5400


def test_naive_now_is_localized():
    schedule = DailySchedule("05:30", "UTC")
    assert schedule.next_after(datetime(2026, 1, 1, 4, 0)).tzinfo is not None
