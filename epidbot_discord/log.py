"""Logging setup: one line per record, quiet third-party loggers by default."""

import logging
import os

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

#: Loggers that are chatty at INFO without being useful day to day.
_QUIET_LOGGERS = ("discord", "aiohttp", "aiosqlite")


def setup_logging(level: str) -> None:
    """Configure root logging.

    ``DISCORD_DEBUG=1`` keeps discord.py at DEBUG; the API keys never appear in
    logs because the EpidBot client redacts them before logging.
    """
    resolved = level.upper()
    logging.basicConfig(level=resolved, format=_FORMAT, datefmt="%Y-%m-%d %H:%M:%S")
    if not os.environ.get("DISCORD_DEBUG"):
        for name in _QUIET_LOGGERS:
            logging.getLogger(name).setLevel(logging.WARNING)


__all__ = ["setup_logging"]
