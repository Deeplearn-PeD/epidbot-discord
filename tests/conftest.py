"""Shared fixtures: an in-process fake EpidBot and clients bound to it."""

import aiohttp
import pytest
from cryptography.fernet import Fernet
from fake_epidbot import FakeEpidBot

from epidbot_discord.config import Settings
from epidbot_discord.epidbot import EpidBotClient
from epidbot_discord.services import Services


@pytest.fixture
async def fake():
    bot = FakeEpidBot()
    await bot.start()
    try:
        yield bot
    finally:
        await bot.stop()


@pytest.fixture
async def http():
    async with aiohttp.ClientSession() as session:
        yield session


@pytest.fixture
async def client(fake, http):
    return EpidBotClient(http, fake.base_url, fake.key)


@pytest.fixture
def settings(tmp_path):
    """Valid settings for tests: linking enabled, state in a temp directory."""
    return Settings(
        discord_token="token",
        discord_application_id=42,
        secret_key=Fernet.generate_key().decode(),
        state_db_path=tmp_path / "state.db",
        _env_file=None,
    )


@pytest.fixture
async def services(fake, settings):
    """Real services (store, queue, coordinator) talking to the fake EpidBot."""
    settings.epidbot_api_url = fake.base_url
    settings.status_edit_interval_s = 1.0
    instance = await Services.create(settings)
    try:
        yield instance
    finally:
        await instance.aclose()
