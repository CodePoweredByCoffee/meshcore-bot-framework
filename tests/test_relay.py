import asyncio
from pathlib import Path

import pytest

from meshcore_bot.models import Contact
from meshcore_bot.radio import FakeRadio, RadioError
from meshcore_bot.relay import (
    RelayConfig,
    RelayError,
    RelayStore,
    RelayWatcher,
    find_contact,
    parse_lpp,
    seconds_until_next_hour,
)
from meshcore_bot.testing import make_config

PAYLOAD = [
    {"channel": 1, "type": "temperature", "value": 20.5},
    {"channel": 2, "type": "voltage", "value": 4.02},
    {"channel": 3, "type": "percentage", "value": 87},
]


def make_watcher(
    tmp_path, *, payload=PAYLOAD, node="Grey Repeater", contact_name=None
):
    config = make_config(tmp_path)
    radio = FakeRadio(config)
    radio.add_contact(
        Contact(
            prefix="abc123def456",
            name=contact_name or node,
            public_key="ab" * 32,
        )
    )
    radio.telemetry_payload = payload
    store = RelayStore(tmp_path / "relay.db")
    settings = RelayConfig(
        node=node,
        password="guest",
        db_path=tmp_path / "relay.db",
    )
    return RelayWatcher(settings, radio, store, clock=lambda: 10000.0)


def test_parse_lpp():
    parsed = parse_lpp(PAYLOAD)
    assert parsed == {"battery_pct": 87.0, "battery_v": 4.02, "temp_c": 20.5}


def test_parse_lpp_ignores_unknown_and_bad_values():
    parsed = parse_lpp(
        [
            {"type": "gps", "value": {"latitude": 1, "longitude": 2}},
            {"type": "temperature", "value": "nope"},
            {"type": "humidity", "value": 50},
        ]
    )
    assert parsed == {"battery_pct": None, "battery_v": None, "temp_c": None}


def test_find_contact_by_name_and_prefix():
    contacts = [
        Contact(prefix="abc123def456", name="Grey Repeater", public_key="ab" * 32),
        Contact(prefix="9911aa22bb33", name="Other", public_key="cd" * 32),
    ]
    assert find_contact(contacts, "grey repeater") is contacts[0]
    assert find_contact(contacts, "9911") is contacts[1]
    assert find_contact(contacts, "missing") is None


def test_store_dedupes_by_hour(tmp_path):
    store = RelayStore(tmp_path / "relay.db")
    from meshcore_bot.relay import RelaySample

    store.add(RelaySample("Grey Repeater", 7200, 80, 4.0, 20.0, "{}"))
    store.add(RelaySample("Grey Repeater", 7200, 81, 4.1, 21.0, "{}"))
    rows = store.samples_between("grey repeater", 0, 10_000)
    assert len(rows) == 1
    assert rows[0].battery_pct == 81


def test_watcher_samples_and_logs_in(tmp_path):
    watcher = make_watcher(tmp_path)
    sample = asyncio.run(watcher.sample_once())

    assert sample.node == "Grey Repeater"
    assert sample.hour_ts == 7200
    assert sample.temp_c == 20.5
    assert sample.battery_v == 4.02
    assert sample.battery_pct == 87
    assert watcher.radio.logins == [("ab" * 32, "guest")]
    assert watcher.radio.telemetry_requests == ["ab" * 32]
    rows = watcher.store.samples_between("Grey Repeater", 0, 10000)
    assert len(rows) == 1


def test_watcher_missing_contact(tmp_path):
    watcher = make_watcher(
        tmp_path, node="Not There", contact_name="Grey Repeater"
    )
    with pytest.raises(RelayError):
        asyncio.run(watcher.sample_once())


def test_watcher_empty_telemetry(tmp_path):
    watcher = make_watcher(tmp_path, payload=[])
    with pytest.raises(RelayError):
        asyncio.run(watcher.sample_once())


def test_safe_sample_retries_transient_failure(tmp_path):
    watcher = make_watcher(tmp_path)
    original = watcher.radio.telemetry
    calls = 0

    async def flaky(recipient):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RadioError("telemetry request failed or timed out")
        return await original(recipient)

    watcher.radio.telemetry = flaky
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    watcher._sleep = fake_sleep
    sample = asyncio.run(watcher.safe_sample())

    assert sample is not None
    assert sample.temp_c == 20.5
    assert calls == 2
    assert sleeps == [5.0]
    assert watcher.radio.reset_paths == ["ab" * 32]
    assert watcher.radio.reported_errors == []


def test_safe_sample_reports_after_all_attempts_fail(tmp_path):
    watcher = make_watcher(tmp_path)
    calls = 0

    async def always_fail(recipient):
        nonlocal calls
        calls += 1
        raise RadioError("telemetry request failed or timed out")

    watcher.radio.telemetry = always_fail
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)

    watcher._sleep = fake_sleep
    assert asyncio.run(watcher.safe_sample()) is None
    assert calls == 2
    assert sleeps == [5.0]
    assert watcher.radio.reset_paths == ["ab" * 32]
    assert watcher.radio.reported_errors == [
        ("relay-watcher", "telemetry sample failed")
    ]


def test_custom_interval_is_honored(tmp_path):
    config = make_config(tmp_path)
    radio = FakeRadio(config)
    store = RelayStore(tmp_path / "relay.db")
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        watcher.stop()

    watcher = RelayWatcher(
        RelayConfig(
            node="Grey Repeater",
            password="",
            db_path=store.path,
            interval_seconds=900,
            sample_on_start=False,
        ),
        radio,
        store,
        clock=lambda: 0.0,
        sleep=fake_sleep,
    )
    asyncio.run(watcher.run())
    assert sleeps == [900.0]


def test_seconds_until_next_hour():
    assert seconds_until_next_hour(3600, 30) == 30
    assert seconds_until_next_hour(3630, 30) == 3600
    assert seconds_until_next_hour(950, 30) == 2680


def test_readonly_store_requires_existing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        RelayStore(tmp_path / "missing.db", create=False)
    path = Path(tmp_path / "relay.db")
    RelayStore(path)
    assert RelayStore(path, create=False) is not None
