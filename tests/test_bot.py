"""The bot class: what it asks of Discord, what it publishes, how it starts and stops."""

import asyncio
import signal
from contextlib import asynccontextmanager
from types import SimpleNamespace

import discord
import pytest
from cryptography.fernet import Fernet
from discord import app_commands
from doubles import FakeInteraction

from epidbot_discord import __main__ as cli
from epidbot_discord.bot import EpidBotBot
from epidbot_discord.commands_locale import PtBrTranslator

SUBCOMMANDS = ["ask", "new", "cancel", "status", "locale", "history", "link", "unlink", "help"]


@asynccontextmanager
async def bot(settings):
    """A bot that never connects, closed again afterwards."""
    instance = EpidBotBot(settings)
    try:
        yield instance
    finally:
        await instance.close()


async def published_commands(instance: EpidBotBot) -> dict:
    """The ``/epidbot`` command group exactly as it would be sent to Discord."""
    await instance.load_extension("epidbot_discord.cogs")
    await instance.tree.set_translator(PtBrTranslator())
    group = instance.tree.get_command("epidbot")
    assert isinstance(group, app_commands.Group)
    payload = await group.get_translated_payload(instance.tree, instance.tree.translator)
    return {"epidbot": payload, **{option["name"]: option for option in payload["options"]}}


# -- what the bot asks of Discord ---------------------------------------------


async def test_only_the_intents_needed_are_requested(settings):
    async with bot(settings) as instance:
        intents = instance.intents
        # Reading plain replies inside the bot's own threads needs this one;
        # DMs and @mentions do not.
        assert intents.message_content
        assert intents.guilds and intents.guild_messages and intents.dm_messages
        assert not intents.members and not intents.presences
        assert not intents.typing and not intents.voice_states
        # The bot never pings @everyone or roles.
        assert instance.allowed_mentions.to_dict() == {"parse": []}
        # Spares discord.py a request for it at login.
        assert instance.application_id == settings.discord_application_id


async def test_the_published_epidbot_commands(settings):
    async with bot(settings) as instance:
        commands = await published_commands(instance)

    assert list(commands) == ["epidbot", *SUBCOMMANDS]
    group = commands.pop("epidbot")
    assert group["contexts"] == [0, 1] and group["dm_permission"] is True  # servers and DMs
    assert all(len(command["name"]) <= 32 for command in commands.values())
    # Every name and description exists in Brazilian Portuguese as well.
    for command in [group, *commands.values()]:
        assert command["name_localizations"]["pt-BR"], command["name"]
        assert command["description_localizations"]["pt-BR"], command["name"]

    prompt, ephemeral = commands["ask"]["options"]
    assert prompt["max_length"] == 600 and prompt["required"] is False
    assert ephemeral["type"] == 5 and ephemeral["required"] is False  # a boolean switch
    languages = commands["locale"]["options"][0]["choices"]
    assert [choice["value"] for choice in languages] == ["auto", "en", "pt-BR", "es", "ar", "zh-CN"]
    assert all(
        command["options"] == []
        for name, command in commands.items()
        if name not in ("ask", "locale")
    )


# -- starting up --------------------------------------------------------------


async def test_setup_hook_wires_services_cogs_translator_and_sync(settings, monkeypatch):
    synced: list[str] = []

    async def record_sync(self: EpidBotBot) -> None:
        synced.append("synced")

    monkeypatch.setattr(EpidBotBot, "sync_commands", record_sync)
    async with bot(settings) as instance:
        with pytest.raises(RuntimeError):
            _ = instance.services  # nothing is wired before setup_hook
        await instance.setup_hook()
        services = instance.services
        assert services is not None and services.settings is settings
        assert {"CommandsCog", "ChatCog", "EventsCog"} <= set(instance.cogs)
        assert isinstance(instance.tree.translator, PtBrTranslator)
        assert synced == ["synced"]
        assert await services.repo.list_inflight() == []
    # Closing the bot closes what the services hold open.
    assert services.http.closed
    with pytest.raises(RuntimeError):
        await services.repo.list_inflight()


async def test_commands_sync_to_the_development_servers_only(settings, monkeypatch):
    synced_with: list[int | None] = []

    async def record_sync(self, *, guild=None):
        synced_with.append(guild.id if guild is not None else None)
        return []

    monkeypatch.setattr(app_commands.CommandTree, "sync", record_sync)
    async with bot(settings) as instance:
        await instance.load_extension("epidbot_discord.cogs")

        # Developing: instant, and only in the test servers.
        settings.discord_dev_guild_ids = {7, 5}
        await instance.sync_commands()
        assert synced_with == [5, 7]
        assert [
            command.name for command in instance.tree.get_commands(guild=discord.Object(id=5))
        ] == ["epidbot"]

        # Otherwise everywhere, which can take up to an hour to show up.
        synced_with.clear()
        settings.discord_dev_guild_ids = set()
        await instance.sync_commands()
        assert synced_with == [None]


async def test_server_allowlist(settings):
    async with bot(settings) as instance:
        assert instance.guild_allowed(None) and instance.guild_allowed(SimpleNamespace(id=1))
        settings.discord_guild_ids = {5}
        assert instance.guild_allowed(None)  # DMs always work
        assert instance.guild_allowed(SimpleNamespace(id=5))
        assert not instance.guild_allowed(SimpleNamespace(id=6))


async def test_ready_accounts_for_interrupted_turns_only_once(settings):
    recoveries: list[int] = []

    async def recover(self_bot) -> int:
        recoveries.append(1)
        return 2

    async with bot(settings) as instance:
        instance.services = SimpleNamespace(  # type: ignore[assignment]
            coordinator=SimpleNamespace(recover_after_restart=recover)
        )
        # READY arrives again on every reconnect; turns keep running through those.
        await instance.on_ready()
        await instance.on_ready()
        instance.services = None
    assert recoveries == [1]


async def test_command_failures_are_reported_privately(settings):
    async with bot(settings) as instance:
        actor = FakeInteraction(locale="pt-BR")
        await instance.on_app_command_error(actor, app_commands.CheckFailure())
        assert actor.response.messages == [("Esse comando não funcionou. Tente novamente.", True)]

        # Already answered (deferred): the follow-up is used instead.
        late = FakeInteraction()
        await late.response.defer()
        failing = app_commands.Command(name="x", description="d", callback=lambda interaction: None)
        await instance.on_app_command_error(
            late, app_commands.CommandInvokeError(failing, RuntimeError("x"))
        )
        assert late.followup.sent[0]["content"] == "That command didn't work. Please try again."
        assert late.followup.sent[0]["ephemeral"] is True


# -- command line -------------------------------------------------------------


def test_genkey_prints_a_usable_secret_key(capsys):
    assert cli.main(["genkey"]) == 0
    Fernet(capsys.readouterr().out.strip().encode())  # accepted as a key


def test_an_unknown_command_is_rejected(capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(["teleport"])
    assert stopped.value.code == 2


def test_a_configuration_error_explains_itself(monkeypatch, capsys):
    monkeypatch.setenv("DISCORD_GUILD_IDS", "one,two")
    assert cli.main(["check"]) == 2
    assert "Configuration error" in capsys.readouterr().err


async def test_check_reports_a_healthy_setup(fake, settings, capsys):
    settings.epidbot_api_url = fake.base_url
    settings.discord_api_url = fake.base_url + "/api/v10"
    settings.discord_token = fake.discord_token = "a-secret-bot-token"
    assert await cli.check(settings) == 0
    captured = capsys.readouterr()
    assert "Discord:     ok, the token belongs to EpidBotTestBot" in captured.out
    assert "EpidBot:     reachable (ok)" in captured.out
    assert "each user links their own account" in captured.out
    assert "global command sync" in captured.out
    assert captured.err == ""
    assert "a-secret-bot-token" not in captured.out  # never echoed


async def test_check_reports_a_token_discord_rejects(fake, settings, capsys):
    settings.epidbot_api_url = fake.base_url
    settings.discord_api_url = fake.base_url + "/api/v10"
    settings.discord_token = "wrong-token"
    assert await cli.check(settings) == 1
    captured = capsys.readouterr()
    assert "EpidBot:     reachable (ok)" in captured.out  # EpidBot itself is fine
    assert "Discord rejected DISCORD_TOKEN (401 Unauthorized)" in captured.err
    assert "wrong-token" not in captured.err


async def test_check_lists_everything_that_is_missing(fake, settings, capsys):
    settings.secret_key = ""
    settings.epidbot_api_url = "http://127.0.0.1:9"  # nothing listens on the discard port
    settings.discord_api_url = "http://127.0.0.1:9"
    assert await cli.check(settings) == 1
    err = capsys.readouterr().err
    assert "SECRET_KEY is required" in err
    assert "EpidBot is unreachable" in err and "Discord is unreachable" in err


# -- staying alive, stopping cleanly ------------------------------------------


async def test_signals_close_the_bot_instead_of_killing_it(monkeypatch):
    closed: list[str] = []

    class Bot:
        async def close(self) -> None:
            closed.append(asyncio.current_task().get_name())

    registered: dict[int, object] = {}

    def record(number: int, callback, *args: object) -> None:
        registered[number] = (callback, args)

    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", record)
    cli.stop_on_signals(Bot())
    assert set(registered) == {signal.SIGTERM, signal.SIGINT}

    for callback, args in registered.values():
        callback(*args)
    await asyncio.sleep(0)  # let the shutdown tasks start
    assert closed == ["epidbot-shutdown", "epidbot-shutdown"]


async def test_a_heartbeat_file_proves_the_bot_is_logged_in(settings, tmp_path):
    settings.heartbeat_path = tmp_path / "heartbeat"
    settings.heartbeat_interval_s = 0.02
    async with bot(settings) as instance:
        beating = asyncio.create_task(instance._beat())
        await asyncio.sleep(0.08)
        assert not settings.heartbeat_path.exists()  # not logged in yet: nothing to vouch for

        instance._ready = asyncio.Event()  # what login() creates
        instance._ready.set()  # …and READY sets
        await asyncio.sleep(0.08)
        assert settings.heartbeat_path.read_text().strip().isdigit()
        beating.cancel()

    settings.heartbeat_path = None
    async with bot(settings) as instance:
        async with asyncio.timeout(1):
            await instance._beat()  # off unless a path is configured


async def test_run_refuses_to_start_with_an_incomplete_configuration(settings, capsys):
    settings.secret_key = ""
    assert await cli.run(settings) == 2
    assert "SECRET_KEY is required" in capsys.readouterr().err
