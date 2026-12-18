"""Client for the EpidBot API."""

from .client import API_PREFIX, SESSION_PREFIX, DownloadedFile, EpidBotClient, plot_path
from .errors import EpidBotError, error_from_event
from .transport import (
    TERMINAL_EVENTS,
    ChatTransport,
    ChatTurn,
    TurnEvent,
    TurnRequest,
    UnsupportedOperationError,
)

__all__ = [
    "API_PREFIX",
    "ChatTransport",
    "ChatTurn",
    "DownloadedFile",
    "EpidBotClient",
    "EpidBotError",
    "SESSION_PREFIX",
    "TERMINAL_EVENTS",
    "TurnEvent",
    "TurnRequest",
    "UnsupportedOperationError",
    "error_from_event",
    "plot_path",
]
