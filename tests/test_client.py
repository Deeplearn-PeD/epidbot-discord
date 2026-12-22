"""REST client against the in-process fake EpidBot."""

import unittest.mock

import aiohttp
import pytest
from fake_epidbot import FakeEpidBot

from epidbot_discord.epidbot import EpidBotClient, plot_path
from epidbot_discord.epidbot.client import IMAGE_EXTENSIONS, _may_retry
from epidbot_discord.epidbot.errors import (
    EpidBotAccessError,
    EpidBotAuthError,
    EpidBotRateLimitError,
    EpidBotTimeoutError,
    EpidBotTransportError,
    EpidBotUpstreamError,
)


def _client(fake: FakeEpidBot, http, **kwargs) -> EpidBotClient:
    return EpidBotClient(http, fake.base_url, fake.key, **kwargs)


async def test_me_returns_profile(fake, http):
    me = await _client(fake, http).me()
    assert me["username"] == "alice"
    assert me["is_api_enabled"] is True


async def test_wrong_key_is_an_auth_error(fake, http):
    client = EpidBotClient(http, fake.base_url, "ek_wrong_key_000000000000")
    with pytest.raises(EpidBotAuthError):
        await client.me()


async def test_disabled_api_access_is_an_access_error(fake, http):
    fake.api_enabled = False
    with pytest.raises(EpidBotAccessError) as info:
        await _client(fake, http).usage()
    assert info.value.kind == "api_access"


async def test_unreachable_epidbot_is_a_transport_error_without_the_key(http):
    key = "ek_secret_key_never_log_me"
    client = EpidBotClient(http, "http://127.0.0.1:9", key)
    with pytest.raises(EpidBotTransportError) as info:
        await client.me()
    assert key not in str(info.value)
    assert key not in repr(info.value)


async def test_key_hint_is_masked(fake, http):
    assert _client(fake, http).key_hint == "ek_…cdef"


async def test_create_session_posts_name(fake, http):
    session_id = await _client(fake, http).create_session("[Discord] dengue RJ")
    assert fake.sessions[session_id]["name"] == "[Discord] dengue RJ"


async def test_session_messages(fake, http):
    fake.sessions[3] = {
        "id": 3,
        "name": "s",
        "messages": [{"role": "user", "text_content": "hi"}],
    }
    messages = await _client(fake, http).session_messages(3)
    assert messages == [{"role": "user", "text_content": "hi"}]
    assert fake.requests[-1] == ("GET", "/api/v1/sessions/3/messages", None)


async def test_upload_image(fake, http):
    record = await _client(fake, http).upload_image(b"\x89PNG data", "chart.png", "image/png")
    assert record["path"].startswith("/plots/attachments/")
    assert record["plot_id"] in fake.plot_ids()
    assert fake.uploads == [{"filename": "chart.png", "size": 9}]
    assert IMAGE_EXTENSIONS["image/jpeg"] == ".jpg"


@pytest.mark.parametrize(
    ("content_type", "data"),
    [("text/csv", b"x"), ("image/png", b""), ("image/png", b"x" * (10 * 1024 * 1024 + 1))],
)
async def test_upload_image_rejects_bad_input(fake, http, content_type, data):
    with pytest.raises(ValueError):
        await _client(fake, http).upload_image(data, "f", content_type)
    assert fake.uploads == []


async def test_fetch_plot_by_name_and_by_id(fake, http):
    fake.add_plot("p1.png", b"png-bytes", "image/png")
    by_name = await _client(fake, http).fetch_plot("/api/v1/sessions/plots/p1.png")
    assert by_name is not None
    assert (by_name.data, by_name.filename, by_name.content_type) == (
        b"png-bytes",
        "p1.png",
        "image/png",
    )

    plot_id = next(iter(fake.plot_ids()))
    by_id = await _client(fake, http).fetch_plot(f"/api/v1/plots/{plot_id}/file")
    assert by_id.data == b"png-bytes"


async def test_fetch_plot_missing_or_external_is_none(fake, http):
    client = _client(fake, http)
    assert await client.fetch_plot("/api/v1/sessions/plots/nope.png") is None
    assert await client.fetch_plot("https://example.org/x.png") is None


async def test_get_is_retried_once_after_429(fake, http):
    fake.rate_limit_once.add(("GET", "/api/v1/usage"))
    usage = await _client(fake, http).usage()
    assert usage["quota"]["plan"] == "pro"
    assert [r[:2] for r in fake.requests] == [("GET", "/api/v1/usage")] * 2


async def test_429_with_long_retry_after_is_raised_without_retrying(fake, http):
    fake.retry_after = "120"
    fake.rate_limit_once.add(("GET", "/api/v1/usage"))
    with pytest.raises(EpidBotRateLimitError) as info:
        await _client(fake, http).usage()
    assert info.value.retry_after == 120
    assert [r[:2] for r in fake.requests] == [("GET", "/api/v1/usage")]


async def test_a_post_429_with_a_short_retry_after_is_retried(fake, http):
    """A 429 means EpidBot did not process the request, so re-sending is safe."""
    fake.rate_limit_once.add(("POST", "/api/v1/sessions"))
    session_id = await _client(fake, http).create_session("x")
    assert session_id > 0
    assert [r[:2] for r in fake.requests] == [("POST", "/api/v1/sessions")] * 2


async def test_a_post_429_with_a_long_retry_after_is_raised_without_retrying(fake, http):
    fake.retry_after = "120"
    fake.rate_limit_once.add(("POST", "/api/v1/sessions"))
    with pytest.raises(EpidBotRateLimitError):
        await _client(fake, http).create_session("x")
    assert [r[:2] for r in fake.requests] == [("POST", "/api/v1/sessions")]


async def test_server_error_maps_to_upstream(fake, http):
    fake.fail_once[("GET", "/api/v1/usage")] = 503
    with pytest.raises(EpidBotUpstreamError):
        await _client(fake, http).usage()


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("![plot](/api/v1/sessions/plots/a.png)", None),  # markdown is unwrapped by the renderer
        ("/api/v1/sessions/plots/a.png", "/api/v1/sessions/plots/a.png"),
        ("https://api.example.org/api/v1/plots/12/file", "/api/v1/plots/12/file"),
        ("plots/sub/a.png", "/api/v1/sessions/plots/a.png"),
        ("a.png", "/api/v1/sessions/plots/a.png"),
        ("https://example.org/a.png", None),
        ("/api/v1/sessions/12", None),
    ],
)
def test_plot_path_normalizes_refs(ref, expected):
    assert plot_path(ref) == expected


async def test_a_get_survives_a_dropped_connection(fake, http):
    """A stale keep-alive connection (machine slept) retries once and succeeds."""
    fake.drop_once.add(("GET", "/api/v1/usage"))
    usage = await _client(fake, http).usage()
    assert usage["quota"]["plan"] == "pro"
    assert [r[:2] for r in fake.requests] == [("GET", "/api/v1/usage")] * 2


async def test_a_post_through_a_dropped_connection_is_not_retried(fake, http):
    """A mid-connection drop may have delivered the POST: never re-send it."""
    fake.drop_once.add(("POST", "/api/v1/sessions"))
    with pytest.raises(EpidBotTransportError):
        await _client(fake, http).create_session("x")
    assert [r[:2] for r in fake.requests] == [("POST", "/api/v1/sessions")]


async def test_a_post_that_never_left_is_retried(fake, http):
    """A connect error proves EpidBot saw nothing: safe to send again."""

    class FlakyHTTP:
        def __init__(self) -> None:
            self.calls = 0

        def request(self, *args: object, **kwargs: object) -> object:
            self.calls += 1
            if self.calls == 1:
                raise NeverLeft()
            return _ok_response()

    class _Resp:
        status = 200
        headers: dict = {}

        async def read(self) -> bytes:
            return b'{"id": 7}'

        async def __aenter__(self) -> "_Resp":
            return self

        async def __aexit__(self, *exc: object) -> bool:
            return False

    def _ok_response() -> "_Resp":
        return _Resp()

    http = FlakyHTTP()
    client = _client(fake, http)  # type: ignore[arg-type]
    await client.create_session("x")
    assert http.calls == 2


async def test_timeouts_are_never_retried(fake, client):
    """EpidBot may already be working on it; re-sending could double a job."""
    with (
        unittest.mock.patch.object(client, "_send", side_effect=EpidBotTimeoutError("slow")),
        pytest.raises(EpidBotTimeoutError),
    ):
        await client.usage()


class NeverLeft(aiohttp.ClientConnectorError):
    """The connect error aiohttp raises for refused/DNS, minus attrs plumbing."""

    def __init__(self) -> None:
        pass

    def __str__(self) -> str:
        return "connection refused"


def test_only_safe_resends_are_retried():
    never_left = EpidBotTransportError("never left")
    never_left.__cause__ = NeverLeft()

    assert not _may_retry("GET", EpidBotTimeoutError("slow"))
    assert not _may_retry("POST", EpidBotTimeoutError("slow"))
    assert _may_retry("GET", EpidBotTransportError("reset"))  # a read: always safe
    assert not _may_retry("POST", EpidBotTransportError("reset"))  # may have arrived
    assert _may_retry("POST", never_left)  # provably never reached EpidBot


async def test_file_download_links_are_fetched_with_their_token(fake, http):
    fake.files[3] = (b"png-bytes", "figura.png", "image/png", "signed-token")
    client = _client(fake, http)

    got = await client.fetch_plot("/api/v1/files/3/download?token=signed-token")
    assert got.filename == "figura.png" and got.data == b"png-bytes"

    with pytest.raises(EpidBotAuthError):  # a wrong token is refused
        await client.fetch_plot("/api/v1/files/3/download?token=other")
    assert await client.fetch_plot("/api/v1/files/99/download?token=signed-token") is None


def test_plot_path_normalizes_file_links_and_drops_tokens():
    assert plot_path("/api/v1/files/3/download?token=abc") == "/api/v1/files/3/download"
    assert plot_path("/api/v1/files/3/download") == "/api/v1/files/3/download"
    assert (
        plot_path("https://api.epidbot.kwar-ai.com.br/api/v1/files/3/download?token=abc")
        == "/api/v1/files/3/download"
    )
    assert plot_path("/api/v1/files/abc/download") is None
