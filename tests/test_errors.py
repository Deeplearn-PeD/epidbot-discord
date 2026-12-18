"""Unit tests for mapping raw EpidBot failures to typed errors."""

import pytest

from epidbot_discord.epidbot.errors import (
    EpidBotAccessError,
    EpidBotAuthError,
    EpidBotEmailUnverifiedError,
    EpidBotError,
    EpidBotNotFoundError,
    EpidBotQuotaError,
    EpidBotRateLimitError,
    EpidBotTimeoutError,
    EpidBotTransportError,
    EpidBotTurnError,
    EpidBotUpstreamError,
    error_from_event,
    error_from_http,
    error_from_ws_close,
)


@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        (401, "Invalid API key", EpidBotAuthError),
        (403, "API access not enabled", EpidBotAccessError),
        (
            403,
            "Email verification required. Please verify your email address before using chat.",
            EpidBotEmailUnverifiedError,
        ),
        (404, "Session not found", EpidBotNotFoundError),
        (429, "Rate limit exceeded", EpidBotRateLimitError),
        (500, "Internal Server Error", EpidBotUpstreamError),
        (503, None, EpidBotUpstreamError),
        (418, "teapot", EpidBotError),
    ],
)
def test_error_from_http(status, detail, expected):
    error = error_from_http(status, detail)
    assert type(error) is expected
    assert error.kind  # every error exposes a stable kind for the UI


def test_validation_errors_are_flattened():
    detail = [{"loc": ["body", "name"], "msg": "Field required"}]
    error = error_from_http(422, detail)
    assert "Field required" in str(error)


def test_error_from_ws_close_codes():
    assert isinstance(error_from_ws_close(4001, "Authentication required"), EpidBotAuthError)
    access = error_from_ws_close(4003, "API access not enabled")
    assert isinstance(access, EpidBotAccessError)
    email = error_from_ws_close(4003, "Email verification required")
    assert isinstance(email, EpidBotEmailUnverifiedError)
    unexpected = error_from_ws_close(1006, None)
    assert isinstance(unexpected, EpidBotTransportError)
    assert unexpected.kind == "transport"


def test_error_from_event_quota():
    error = error_from_event(
        {
            "error": "quota_exceeded",
            "message": "Daily token quota exceeded. Resets on 2026-12-19.",
            "quota": {"reset_date": "2026-12-19"},
        }
    )
    assert isinstance(error, EpidBotQuotaError)
    assert error.reset_date == "2026-12-19"
    assert error.kind == "quota"


def test_error_from_event_other():
    error = error_from_event({"error": "Tool crashed"})
    assert isinstance(error, EpidBotTurnError)
    assert "Tool crashed" in str(error)
    assert error.kind == "turn_error"


def test_every_error_kind_is_distinct():
    kinds = {
        cls().kind
        for cls in (
            EpidBotAccessError,
            EpidBotAuthError,
            EpidBotEmailUnverifiedError,
            EpidBotNotFoundError,
            EpidBotQuotaError,
            EpidBotRateLimitError,
            EpidBotTimeoutError,
            EpidBotTransportError,
            EpidBotTurnError,
            EpidBotUpstreamError,
        )
    }
    assert len(kinds) == 10
