import asyncio

from meshcore_bot.broker import BrokerRadio, RadioBroker, parse_broker_url
from meshcore_bot.models import Contact
from meshcore_bot.radio import FakeRadio
from meshcore_bot.testing import make_config


def test_parse_broker_url():
    assert parse_broker_url("127.0.0.1:41337") == ("127.0.0.1", 41337)
    assert parse_broker_url("tcp://localhost:5000") == ("localhost", 5000)
    assert parse_broker_url("localhost") == ("localhost", 41337)


def test_client_reconnects_after_broker_restart(tmp_path):
    import socket

    def free_port() -> int:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    async def go() -> None:
        port = free_port()
        config = make_config(tmp_path)
        first = RadioBroker(config, radio=FakeRadio(config), port=port)
        await first.start()
        client = BrokerRadio(
            config.with_overrides(broker_url=f"127.0.0.1:{port}"), timeout=10
        )
        await client.connect()
        await client.announce("demo", ["digest"])
        for _ in range(100):
            if client.installed_bots():
                break
            await asyncio.sleep(0.02)
        assert client.installed_bots() == {"demo": ("digest",)}

        await first.shutdown()
        await asyncio.sleep(0.3)

        second = RadioBroker(config, radio=FakeRadio(config), port=port)
        await second.start()
        for _ in range(200):
            if client.installed_bots() == {"demo": ("digest",)}:
                break
            await asyncio.sleep(0.05)
        assert client.installed_bots() == {"demo": ("digest",)}

        await client.send_direct("abc123def456", "after restart")
        assert second.radio.sent_direct[-1] == ("abc123def456", "after restart")

        await client.disconnect()
        await second.shutdown()

    asyncio.run(go())


def test_error_bus_queues_dedupes_and_sends_in_order(tmp_path):
    async def go() -> None:
        config = make_config(tmp_path, operator="abc123def456")
        fake = FakeRadio(config)
        broker = RadioBroker(config, radio=fake, port=0)
        broker.error_pace_seconds = 0.05
        port = await broker.start()

        client = BrokerRadio(config.with_overrides(broker_url=f"127.0.0.1:{port}"))
        await client.connect()
        await client.report_error("demo", "digest failed")
        await client.report_error("demo", "digest failed")
        await client.report_error("wordle", "game failed")

        for _ in range(100):
            if len(fake.sent_direct) >= 2:
                break
            await asyncio.sleep(0.05)
        assert fake.sent_direct == [
            ("abc123def456", "DEMO: digest failed"),
            ("abc123def456", "WORDLE: game failed"),
        ]
        await asyncio.sleep(0.2)
        assert len(fake.sent_direct) == 2

        await client.disconnect()
        await broker.shutdown()

    asyncio.run(go())


def test_broker_bridges_events_and_sends(tmp_path):
    async def go() -> None:
        config = make_config(tmp_path)
        fake = FakeRadio(config)
        fake.add_contact(Contact(prefix="abc123def456", name="Ana"))
        broker = RadioBroker(config, radio=fake, port=0)
        port = await broker.start()

        client_config = config.with_overrides(broker_url=f"127.0.0.1:{port}")
        client = BrokerRadio(client_config)
        await client.connect()

        direct_seen = []
        channel_seen = []
        direct_event = asyncio.Event()
        channel_event = asyncio.Event()
        client.on_direct(lambda message: (direct_seen.append(message), direct_event.set()))
        client.on_channel(
            lambda message: (channel_seen.append(message), channel_event.set())
        )

        await fake.emit_direct("abc123def456", "ping")
        await asyncio.wait_for(direct_event.wait(), 2)
        assert direct_seen[0].text == "ping"
        assert direct_seen[0].sender_name == "Ana"

        await fake.emit_channel(1, "hello", sent_ts=5)
        await asyncio.wait_for(channel_event.wait(), 2)
        assert channel_seen[0].channel.index == 1

        await client.send_direct("abc123def456", "pong")
        assert fake.sent_direct[-1] == ("abc123def456", "pong")

        await client.send_channel(1, "chan")
        assert fake.sent_channel[-1] == (1, "chan")
        assert fake.sent_channel_calls[-1] == (1, "chan", None)

        await client.send_channel(1, "retry", timestamp=1700000000)
        assert fake.sent_channel[-1] == (1, "retry")
        assert fake.sent_channel_calls[-1] == (1, "retry", 1700000000)

        contacts = await client.contacts()
        assert contacts[0].name == "Ana"

        await client.advert(True)
        assert fake.adverts[-1] is True

        await client.set_path_hash_mode(1)
        assert fake.path_mode == 1
        assert await client.path_hash_mode() == 1

        await client.announce("demo", ["digest", "stats"])
        for _ in range(100):
            if client.installed_bots():
                break
            await asyncio.sleep(0.01)
        assert client.installed_bots() == {"demo": ("digest", "stats")}

        cli_task = asyncio.create_task(client.send_cli("abc123def456", "power"))
        for _ in range(100):
            if fake.sent_cli:
                break
            await asyncio.sleep(0.01)
        assert fake.sent_cli[-1] == ("abc123def456", "power")
        await fake.emit_direct("abc123def456", "batt:4300 mV")
        assert await asyncio.wait_for(cli_task, 2) == "batt:4300 mV"

        fake.telemetry_payload = [{"channel": 1, "type": "temperature", "value": 21}]
        await client.login("abc123def456", "guest")
        assert fake.logins[-1] == ("abc123def456", "guest")

        await client.provision_contact("ab" * 32, "Test Node", 1)
        assert fake.contacts_added[-1] == ("ab" * 32, "Test Node", 1)
        lpp = await client.telemetry("abc123def456")
        assert lpp[0]["value"] == 21
        assert fake.telemetry_requests[-1] == "abc123def456"

        await client.reset_path("abc123def456")
        assert fake.reset_paths[-1] == "abc123def456"

        await client.disconnect()
        await broker.shutdown()

    asyncio.run(go())
