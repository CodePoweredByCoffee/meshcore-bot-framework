import asyncio

from meshcore_bot.models import Contact
from meshcore_bot.radio import FakeRadio, StdoutRadio, build_radio
from meshcore_bot.testing import make_config


def test_fake_radio_emits_to_sync_and_async_handlers(tmp_path):
    config = make_config(tmp_path)
    radio = FakeRadio(config)
    seen_sync = []
    seen_async = []

    radio.on_channel(lambda message: seen_sync.append(message.text))

    async def async_handler(message):
        seen_async.append(message.text)

    radio.on_channel(async_handler)
    asyncio.run(radio.emit_channel(1, "hello"))

    assert seen_sync == ["hello"]
    assert seen_async == ["hello"]


def test_fake_radio_direct_uses_contact_name(tmp_path):
    config = make_config(tmp_path)
    radio = FakeRadio(config)
    radio.add_contact(Contact(prefix="abc123def456", name="Ana"))
    seen = []
    radio.on_direct(seen.append)

    asyncio.run(radio.emit_direct("abc123def456", "digest"))
    assert seen[0].sender_name == "Ana"


def test_fake_radio_records_sends(tmp_path):
    config = make_config(tmp_path)
    radio = FakeRadio(config)
    asyncio.run(radio.send_direct("abc", "hi"))
    asyncio.run(radio.send_channel(1, "hello"))
    asyncio.run(radio.send_channel(2, "retry", timestamp=1700000000))
    assert radio.sent_direct == [("abc", "hi")]
    assert radio.sent_channel == [(1, "hello"), (2, "retry")]
    assert radio.sent_channel_calls == [
        (1, "hello", None),
        (2, "retry", 1700000000),
    ]


def test_build_radio_resolves_offline_transports(tmp_path):
    config = make_config(tmp_path, transport="stdout")
    assert isinstance(build_radio(config), StdoutRadio)
    assert isinstance(build_radio(config.with_overrides(transport="mock")), FakeRadio)


def test_stdout_radio_prints_sends(tmp_path, capsys):
    config = make_config(tmp_path)
    radio = StdoutRadio(config)
    asyncio.run(radio.send_direct("abc123def456", "hi"))
    asyncio.run(radio.send_channel(1, "hello"))
    out = capsys.readouterr().out
    assert "abc123def456: hi" in out
    assert "channel 1: hello" in out
