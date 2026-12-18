"""Settings: where values come from, and what is required to run."""

import os
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from epidbot_discord.config import EPIDBOT_LOCALES, Settings, parse_id_set

ROOT = Path(__file__).resolve().parent.parent

#: Plain-named settings that could be set in a developer's shell by something else.
PLAIN_NAMES = (
    "SECRET_KEY",
    "THREAD_MODE",
    "EPIDBOT_DEFAULT_LOCALE",
    "SESSION_IDLE_HOURS",
    "STATUS_EDIT_INTERVAL_S",
    "TURN_TIMEOUT_S",
    "CLARIFICATION_TIMEOUT_S",
    "MAX_ANSWER_MESSAGES",
    "LIVE_PREVIEW",
    "USER_COOLDOWN_S",
    "STATE_DB_PATH",
    "LOG_LEVEL",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    """No DISCORD_* / EPIDBOT_* values from the developer's shell leak into tests."""
    for name in list(os.environ):
        if name.startswith(("DISCORD_", "EPIDBOT_")) or name in PLAIN_NAMES:
            monkeypatch.delenv(name)


def valid(**overrides) -> Settings:
    return Settings(
        discord_token="t",
        discord_application_id=1,
        secret_key=Fernet.generate_key().decode(),
        state_db_path="/tmp/epidbot-discord-test/state.db",
        _env_file=None,
        **overrides,
    )


# -- parsing ------------------------------------------------------------------


def test_id_lists_accept_env_style_strings():
    assert parse_id_set("1, 2,3") == {1, 2, 3}
    assert parse_id_set("") == set() and parse_id_set(None) == set()
    assert parse_id_set({4}) == {4}


def test_values_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "from-env")
    monkeypatch.setenv("DISCORD_DEV_GUILD_IDS", "11,12")
    monkeypatch.setenv("THREAD_MODE", "inline")
    monkeypatch.setenv("MAX_ANSWER_MESSAGES", "3")
    monkeypatch.setenv("STATE_DB_PATH", "/tmp/x/state.db")

    settings = Settings(_env_file=None)
    assert settings.discord_token == "from-env"
    assert settings.discord_dev_guild_ids == {11, 12} and settings.discord_guild_ids == set()
    assert settings.thread_mode == "inline" and settings.max_answer_messages == 3
    assert settings.state_db_path == Path("/tmp/x/state.db")


def test_a_dotenv_file_is_read_but_the_environment_wins(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "DISCORD_TOKEN=from-file\nDISCORD_APPLICATION_ID=5\nTHREAD_MODE=inline\n"
    )
    monkeypatch.setenv("DISCORD_TOKEN", "from-env")

    settings = Settings()
    assert settings.discord_token == "from-env" and settings.discord_application_id == 5
    assert settings.thread_mode == "inline"


def test_unknown_settings_are_ignored():
    assert valid(TOTALLY_UNRELATED="x").discord_token == "t"


def test_an_invalid_id_list_is_a_configuration_error():
    with pytest.raises(ValueError):
        Settings(discord_guild_ids="1,two", _env_file=None)


def test_an_unknown_thread_mode_is_a_configuration_error():
    with pytest.raises(ValueError):
        Settings(thread_mode="chaos", _env_file=None)


# -- defaults -----------------------------------------------------------------


def test_defaults_point_at_the_public_epidbot():
    settings = Settings(_env_file=None)
    assert settings.api_base == "https://api.epidbot.kwar-ai.com.br"
    assert settings.session_url(42) == "https://epidbot.kwar-ai.com.br/chat/42"
    assert settings.linking_enabled and settings.thread_mode == "auto"
    assert (
        settings.epidbot_chat_transport == "ws"
        and settings.epidbot_default_locale in EPIDBOT_LOCALES
    )
    # The server drops an unanswered question after 300 s; give up a little earlier.
    assert settings.clarification_timeout_s < 300


def test_env_example_documents_every_setting():
    lines = (ROOT / ".env.example").read_text().splitlines()
    documented = {
        line.split("=", 1)[0].strip() for line in lines if line and not line.startswith("#")
    }
    missing = {name.upper() for name in Settings.model_fields} - documented
    assert not missing, sorted(missing)


# -- what is required to run --------------------------------------------------


def test_shared_key_mode_needs_no_secret_key():
    settings = Settings(
        discord_token="t", discord_application_id=1, epidbot_api_key="ek_shared", _env_file=None
    )
    assert not settings.linking_enabled
    settings.validate_runtime()  # nothing is missing


def test_runtime_problems_are_listed_all_at_once():
    settings = Settings(
        secret_key="not-a-fernet-key", epidbot_default_locale="klingon", _env_file=None
    )
    with pytest.raises(ValueError) as refused:
        settings.validate_runtime()
    message = str(refused.value)
    assert message.startswith("Invalid configuration:")
    assert message.count("\n- ") == 4
    assert "DISCORD_TOKEN is required" in message
    assert "DISCORD_APPLICATION_ID is required" in message
    assert "SECRET_KEY is not a valid Fernet key" in message
    assert "EPIDBOT_DEFAULT_LOCALE must be one of" in message


def test_linking_mode_requires_a_secret_key():
    settings = Settings(discord_token="t", discord_application_id=1, _env_file=None)
    with pytest.raises(ValueError) as refused:
        settings.validate_runtime()
    assert "SECRET_KEY is required when users link their own accounts" in str(refused.value)
    assert "genkey" in str(refused.value)  # …and how to make one
