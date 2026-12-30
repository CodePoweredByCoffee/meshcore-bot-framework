import asyncio

from meshcore_bot.radio import MeshCoreRadio
from meshcore_bot.testing import make_config


class Event:
    def __init__(self, kind: str, payload: dict):
        self.type = kind
        self.payload = payload


class Commands:
    async def get_bat(self):
        return Event("battery_info", {"level": 88})

    async def get_stats_radio(self):
        return Event("stats_radio", {"noise_floor": -100})

    async def get_channel(self, index: int):
        return Event("channel_info", {"index": index, "name": f"#ch{index}"})


class Core:
    def __init__(self):
        self.self_info = {"name": "test-node"}
        self.commands = Commands()


def test_probe_reads_identity_battery_and_channels(tmp_path):
    radio = MeshCoreRadio(make_config(tmp_path), listening=False)
    radio._core = Core()

    info = asyncio.run(radio.probe())

    assert info["identity"] == "test-node"
    assert info["battery"]["payload"]["level"] == 88
    assert info["radio"]["payload"]["noise_floor"] == -100
    assert info["channels"]["0"]["payload"]["name"] == "#ch0"
    assert info["channels"]["7"]["payload"]["index"] == 7
