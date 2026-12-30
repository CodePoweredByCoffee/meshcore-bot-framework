import pytest

from meshcore_bot.config import BotConfig, ConfigError, parse_channels


def test_parse_channels_and_dedupe():
    channels = parse_channels("3:#local,1:#general,3:#dupe")
    assert [(c.index, c.name) for c in channels] == [(1, "#general"), (3, "#local")]


def test_parse_channels_rejects_bad_index():
    with pytest.raises(ConfigError):
        parse_channels("9:#nope")
    with pytest.raises(ConfigError):
        parse_channels("general")


def test_empty_channels_is_allowed_for_dm_only():
    assert parse_channels("") == ()


def test_env_prefix(monkeypatch, tmp_path):
    monkeypatch.setenv("MYBOT_CHANNELS", "2:#two")
    monkeypatch.setenv("MYBOT_CHUNK_BYTES", "120")
    config = BotConfig.from_env("MYBOT", data_dir=tmp_path)
    assert config.name == "mybot"
    assert config.channels[0].index == 2
    assert config.chunk_bytes == 120


def test_allowlist_matches_prefix_or_name(tmp_path):
    config = BotConfig.from_env("TEST", data_dir=tmp_path, channels="1:#t").with_overrides(
        allowed_senders=("abc123", "alice")
    )
    assert config.allows("abc123def456")
    assert config.allows("ffff", "Alice")
    assert not config.allows("ffff", "bob")


def test_require_live_double_gate(tmp_path):
    config = BotConfig.from_env("LIVEBOT", data_dir=tmp_path, channels="1:#t").with_overrides(
        transport="serial", live=True
    )
    config.require_live(True)
    with pytest.raises(ConfigError):
        config.require_live(False)

    offline = config.with_overrides(live=False)
    with pytest.raises(ConfigError):
        offline.require_live(True)


def test_redacted_hides_nothing_secret(tmp_path):
    config = BotConfig.from_env("TEST", data_dir=tmp_path, channels="1:#t")
    data = config.redacted()
    assert data["channels"] == ["1:#t"]
    assert "serial_port" not in data
