"""Typed errors for talking to EpidBot.

Raw HTTP statuses, WebSocket close codes and stream ``error`` events are all
mapped here to one small hierarchy. Each class carries a stable ``kind`` the
UI layer uses to pick a localized message, so the Discord-facing code never
string-matches server responses itself.
"""

from typing import Any

#: WebSocket close codes sent by ``/api/v1/chat/stream`` after the handshake.
WS_CLOSE_UNAUTHORIZED = 4001
WS_CLOSE_FORBIDDEN = 4003


class EpidBotError(Exception):
    """Something went wrong while talking to EpidBot."""

    #: Stable code for the UI layer (see ``epidbot_discord.i18n``).
    kind = "unknown"

    def __init__(self, message: str = "", *, detail: Any = None) -> None:
        super().__init__(message)
        self.detail = detail


class EpidBotTransportError(EpidBotError):
    """Could not reach EpidBot or the exchange broke midway."""

    kind = "transport"


class EpidBotTimeoutError(EpidBotTransportError):
    """EpidBot did not answer in time."""

    kind = "timeout"


class EpidBotAuthError(EpidBotError):
    """The API key is missing, malformed or no longer valid (HTTP 401)."""

    kind = "auth"


class EpidBotAccessError(EpidBotError):
    """API access is not enabled for this account (HTTP 403)."""

    kind = "api_access"


class EpidBotEmailUnverifiedError(EpidBotError):
    """Chat requires a verified e-mail address (HTTP 403)."""

    kind = "email_unverified"


class EpidBotNotFoundError(EpidBotError):
    """The session, plot or job does not exist for this account (HTTP 404)."""

    kind = "not_found"


class EpidBotRateLimitError(EpidBotError):
    """HTTP 429. ``retry_after`` is in seconds when the server said."""

    kind = "rate_limited"

    def __init__(
        self, message: str = "", *, retry_after: float | None = None, detail: Any = None
    ) -> None:
        super().__init__(message, detail=detail)
        self.retry_after = retry_after


class EpidBotQuotaError(EpidBotError):
    """The account's token quota is exhausted until ``reset_date``."""

    kind = "quota"

    def __init__(
        self,
        message: str = "",
        *,
        reset_date: str | None = None,
        detail: Any = None,
    ) -> None:
        super().__init__(message, detail=detail)
        self.reset_date = reset_date


class EpidBotUpstreamError(EpidBotError):
    """EpidBot itself failed (HTTP 5xx)."""

    kind = "upstream"


class EpidBotTurnError(EpidBotError):
    """The agent reported an error mid-turn (stream ``error`` event)."""

    kind = "turn_error"


def _detail_text(detail: object) -> str:
    """Flatten FastAPI's ``detail`` (string or validation-error list)."""
    if detail is None:
        return ""
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        return "; ".join(
            str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail
        )
    return str(detail)


def error_from_http(status: int, detail: object) -> EpidBotError:
    """Map an HTTP response status plus its ``detail`` to a typed error."""
    text = _detail_text(detail)
    lowered = text.lower()
    if status == 401:
        return EpidBotAuthError(text or "Invalid or missing API key", detail=detail)
    if status == 403:
        if "email" in lowered and "verif" in lowered:
            return EpidBotEmailUnverifiedError(
                text or "E-mail verification required", detail=detail
            )
        return EpidBotAccessError(
            text or "API access is not enabled for this account", detail=detail
        )
    if status == 404:
        return EpidBotNotFoundError(text or "Not found", detail=detail)
    if status == 429:
        return EpidBotRateLimitError(text or "Rate limit exceeded", detail=detail)
    if status >= 500:
        return EpidBotUpstreamError(text or f"EpidBot returned HTTP {status}", detail=detail)
    return EpidBotError(text or f"EpidBot returned HTTP {status}", detail=detail)


def error_from_ws_close(code: int | None, reason: str | None) -> EpidBotError:
    """Map a WebSocket close during the chat handshake to a typed error."""
    text = reason or ""
    if code == WS_CLOSE_UNAUTHORIZED:
        return EpidBotAuthError(text or "Authentication required")
    if code == WS_CLOSE_FORBIDDEN:
        if "e-mail" in text.lower() or "email" in text.lower():
            return EpidBotEmailUnverifiedError(text or "E-mail verification required")
        return EpidBotAccessError(text or "API access not enabled")
    return EpidBotTransportError(
        f"Stream closed unexpectedly (code={code})" if code is not None else "Stream closed"
    )


def error_from_event(data: dict[str, Any]) -> EpidBotError:
    """Map a stream ``error`` event payload to a typed error."""
    code = str(data.get("error") or "unknown")
    message = str(data.get("message") or code)
    if code == "quota_exceeded":
        quota = data.get("quota") or {}
        return EpidBotQuotaError(message, reset_date=quota.get("reset_date"), detail=data)
    if code == "invalid_session":
        return EpidBotNotFoundError(message, detail=data)
    return EpidBotTurnError(message, detail=data)


__all__ = [
    "WS_CLOSE_FORBIDDEN",
    "WS_CLOSE_UNAUTHORIZED",
    "EpidBotAccessError",
    "EpidBotAuthError",
    "EpidBotEmailUnverifiedError",
    "EpidBotError",
    "EpidBotNotFoundError",
    "EpidBotQuotaError",
    "EpidBotRateLimitError",
    "EpidBotTimeoutError",
    "EpidBotTransportError",
    "EpidBotTurnError",
    "EpidBotUpstreamError",
    "error_from_event",
    "error_from_http",
    "error_from_ws_close",
]
