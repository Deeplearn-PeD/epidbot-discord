"""Command-line entry point: ``python -m epidbot_discord [command]``.

Commands:
    run      start the bot (default)
    check    validate the configuration, the Discord token and EpidBot's reachability
    genkey   print a fresh Fernet key for ``SECRET_KEY``
"""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys

from . import __version__
from .config import Settings
from .log import setup_logging

logger = logging.getLogger(__name__)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="epidbot-discord", description="Discord app for EpidBot")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "genkey"])
    args = parser.parse_args(argv)

    if args.command == "genkey":
        from .crypto import KeyCipher

        print(KeyCipher.generate_key())
        return 0

    try:
        settings = Settings()
    except ValueError as error:
        print(f"Configuration error: {error}", file=sys.stderr)
        return 2
    setup_logging(settings.log_level)

    if args.command == "check":
        return asyncio.run(check(settings))
    return asyncio.run(run(settings))


def stop_on_signals(bot) -> None:
    """Make SIGTERM and SIGINT close the bot rather than kill it.

    Closing winds running turns down and tells EpidBot to stop them; a plain
    termination would leave EpidBot working for an account nobody is watching.
    """
    loop = asyncio.get_running_loop()

    def requested(number: int) -> None:
        logger.info("Signal %s received: stopping", signal.Signals(number).name)
        asyncio.create_task(bot.close(), name="epidbot-shutdown")

    for number in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):  # not offered on Windows
            loop.add_signal_handler(number, requested, number)


async def run(settings: Settings) -> int:
    from .bot import EpidBotBot

    try:
        settings.validate_runtime()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    logger.info("Starting epidbot-discord %s (EpidBot at %s)", __version__, settings.api_base)
    async with EpidBotBot(settings) as bot:
        stop_on_signals(bot)
        await bot.start(settings.discord_token)
    return 0


async def discord_identity(
    http, token: str, api_url: str = "https://discord.com/api/v10"
) -> tuple[str | None, str | None]:
    """Who Discord says this token belongs to: ``(name, None)``, or ``(None, problem)``.

    The token itself never appears in what is returned.
    """
    import aiohttp

    if not token:
        return None, None
    try:
        async with http.get(
            f"{api_url.rstrip('/')}/users/@me", headers={"Authorization": f"Bot {token}"}
        ) as reply:
            if reply.status == 401:
                return None, "Discord rejected DISCORD_TOKEN (401 Unauthorized)"
            if reply.status != 200:
                return None, f"Discord answered {reply.status} when asked about the bot"
            payload = await reply.json()
    except (aiohttp.ClientError, OSError) as error:
        return None, f"Discord is unreachable ({type(error).__name__})"
    return str(payload.get("username") or "the application's bot"), None


async def check(settings: Settings) -> int:
    """Report configuration problems, and whether Discord and EpidBot answer."""
    import aiohttp

    from .epidbot import EpidBotClient, EpidBotError

    problems: list[str] = []
    try:
        settings.validate_runtime()
    except ValueError as error:
        # The message is a title followed by "- one problem per line".
        problems.extend(line.removeprefix("- ") for line in str(error).splitlines()[1:])

    print(f"EpidBot API: {settings.api_base}")
    mode = (
        "one shared account"
        if not settings.linking_enabled
        else "each user links their own account"
    )
    print(f"Accounts:    {mode}")
    print(f"Threads:     {settings.thread_mode}")
    print(f"State:       {settings.state_db_path}")
    print(f"Dev guilds:  {sorted(settings.discord_dev_guild_ids) or 'none (global command sync)'}")
    print(f"Allowlist:   {sorted(settings.discord_guild_ids) or 'all servers'}")

    async with aiohttp.ClientSession() as http:
        name, problem = await discord_identity(
            http, settings.discord_token, settings.discord_api_url
        )
        if problem is not None:
            problems.append(problem)
        elif name is not None:
            print(f"Discord:     ok, the token belongs to {name}")

        client = EpidBotClient(http, settings.epidbot_api_url, settings.epidbot_api_key or "ek_")
        try:
            payload = await client.health()
        except EpidBotError as error:
            problems.append(f"EpidBot is unreachable: {error}")
        else:
            print(f"EpidBot:     reachable ({payload.get('status', 'no status')})")

    if problems:
        print("\nProblems:", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 1
    print("\nConfiguration looks good.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
