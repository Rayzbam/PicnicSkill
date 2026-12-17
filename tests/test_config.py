import pytest

from picnic_skill.config import Settings


@pytest.mark.parametrize(("value", "expected"), [("1", 1), ("14", 14)])
def test_favorites_refresh_interval_is_configurable(monkeypatch, value, expected):
    monkeypatch.setenv("ALEXA_SKILL_ID", "skill")
    monkeypatch.setenv("ALEXA_SESSION_HMAC_KEY", "a" * 32)
    monkeypatch.setenv("HOME_ASSISTANT_URL", "https://home-assistant.example")
    monkeypatch.setenv("HOME_ASSISTANT_TOKEN", "token")
    monkeypatch.setenv("PICNIC_CONFIG_ENTRY_ID", "entry")
    monkeypatch.setenv("PICNIC_FAVORITES_REFRESH_DAYS", value)

    assert Settings.from_env().favorites_refresh_days == expected


@pytest.mark.parametrize("value", ["0", "-1", "invalid"])
def test_invalid_favorites_refresh_interval_is_rejected(monkeypatch, value):
    monkeypatch.setenv("ALEXA_SKILL_ID", "skill")
    monkeypatch.setenv("ALEXA_SESSION_HMAC_KEY", "a" * 32)
    monkeypatch.setenv("HOME_ASSISTANT_URL", "https://home-assistant.example")
    monkeypatch.setenv("HOME_ASSISTANT_TOKEN", "token")
    monkeypatch.setenv("PICNIC_CONFIG_ENTRY_ID", "entry")
    monkeypatch.setenv("PICNIC_FAVORITES_REFRESH_DAYS", value)

    with pytest.raises(ValueError):
        Settings.from_env()
