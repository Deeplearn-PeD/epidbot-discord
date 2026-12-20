"""WebSocket transport against the in-process fake EpidBot."""

import asyncio

import pytest
from fake_epidbot import DEFAULT_KEY, FakeEpidBot

from epidbot_discord.epidbot import EpidBotClient, TurnEvent, TurnRequest
from epidbot_discord.epidbot.errors import (
    EpidBotAccessError,
    EpidBotAuthError,
    EpidBotEmailUnverifiedError,
    EpidBotTimeoutError,
    EpidBotTransportError,
)
from epidbot_discord.epidbot.ws_transport import WebSocketTransport


async def collect(client: EpidBotClient, request: TurnRequest | None = None) -> list[TurnEvent]:
    request = request or TurnRequest(message="hi", session_id=1)
    async with client.turn(request) as turn:
        return [event async for event in turn]


async def test_turn_streams_events_until_complete(fake, client):
    events = await collect(client)
    assert [event.type for event in events] == ["thinking", "tool_start", "chunk", "complete"]
    assert events[-1].data["content"] == "Dengue cases are **rising**."
    assert events[-1].terminal


async def test_the_key_travels_in_the_handshake_headers(fake, client):
    """The deployed API authenticates the upgrade itself, by header."""
    await collect(client)
    sent = {name.lower(): value for name, value in fake.ws_handshakes[-1].items()}
    assert sent == {"x-api-key": fake.key, "authorization": f"Bearer {fake.key}"}


async def test_start_frame(fake, client):
    await collect(client, TurnRequest(message="oi", session_id=3, locale="pt-BR"))
    assert fake.ws_inbox == [
        {
            "type": "start",
            "payload": {"message": "oi", "session_id": 3, "locale": "pt-BR"},
        }
    ]


async def test_images_are_passed_and_capped_at_four(fake, client):
    request = TurnRequest(
        message="see this", session_id=1, images=tuple(f"plots/p{i}.png" for i in range(6))
    )
    await collect(client, request)
    payload = fake.ws_inbox[0]["payload"]
    assert payload["images"] == [f"plots/p{i}.png" for i in range(4)]


async def test_stale_question_and_interrupted_turn_are_dropped(fake, client):
    fake.stale_chatter = [
        {
            "type": "clarification_request",
            "data": {"question": "Old question", "batch_id": "stale1"},
            "session_id": 1,
        }
    ]
    fake.superseded_partial = "half of an older answer"
    events = await collect(client)
    assert [event.type for event in events] == ["thinking", "tool_start", "chunk", "complete"]


async def test_events_of_another_session_are_dropped(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "download"})
        await ctx.send_raw({"type": "chunk", "data": {"content": "elsewhere"}, "session_id": 999})
        await ctx.send("complete", {"content": "here", "images": [], "usage": None})

    fake.on_turn = script
    events = await collect(client)
    assert [(event.type, event.data.get("content")) for event in events] == [
        ("tool_start", None),
        ("complete", "here"),
    ]


async def test_genuine_question_is_delivered_and_answer_can_be_sent(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "ask_user_question"})
        await ctx.send(
            "clarification_request",
            {
                "question": "Which state?",
                "batch_id": "b1",
                "questions": [{"header": "State", "question": "Which state?", "options": []}],
            },
        )
        answer = await ctx.wait_for_answer()
        assert answer == {
            "session_id": 1,
            "batch_id": "b1",
            "answers": [{"header": "State", "values": ["RJ"], "custom": ""}],
        }
        await ctx.send("complete", {"content": "ok", "images": [], "usage": None})

    fake.on_turn = script
    types = []
    async with client.turn(TurnRequest(message="hi", session_id=1)) as turn:
        async for event in turn:
            types.append(event.type)
            if event.type == "clarification_request":
                await turn.answer(
                    event.data["batch_id"],
                    answers=[{"header": "State", "values": ["RJ"], "custom": ""}],
                )
    assert types == ["tool_start", "clarification_request", "complete"]


async def test_cancel_is_sent_and_cancellation_passes_through(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "long"})
        await ctx.cancelled.wait()
        await ctx.send("cancelled")

    fake.on_turn = script
    types = []
    async with client.turn(TurnRequest(message="hi", session_id=1)) as turn:
        async for event in turn:
            types.append(event.type)
            if event.type == "tool_start":
                await turn.cancel()
    assert types == ["tool_start", "cancelled"]
    assert fake.ws_inbox[1] == {"type": "cancel", "payload": {"session_id": 1}}


async def test_cancel_before_any_output_still_ends_the_turn(fake, client):
    async def script(ctx):
        await ctx.cancelled.wait()
        await ctx.send("cancelled")

    fake.on_turn = script
    async with client.turn(TurnRequest(message="hi", session_id=1)) as turn:
        await turn.cancel()
        events = [event async for event in turn]
    assert [event.type for event in events] == ["cancelled"]


async def test_error_event_is_delivered_as_terminal(fake, client):
    async def script(ctx):
        await ctx.send("error", {"error": "quota_exceeded", "message": "Over quota"})

    fake.on_turn = script
    events = await collect(client)
    assert events[0].type == "error" and events[0].terminal


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"api_key": "ek_some_other_key_0000000000"}, EpidBotAuthError),
        ({"api_enabled": False}, EpidBotAccessError),
        ({"email_verified": False}, EpidBotEmailUnverifiedError),
    ],
)
async def test_refused_handshake_maps_to_typed_error(http, overrides, expected):
    fake = FakeEpidBot(**({"api_key": DEFAULT_KEY} | overrides))
    await fake.start()
    try:
        client = EpidBotClient(http, fake.base_url, DEFAULT_KEY)
        with pytest.raises(expected):
            await collect(client)
    finally:
        await fake.stop()


@pytest.mark.parametrize(
    ("status", "expected"), [(401, EpidBotAuthError), (403, EpidBotAccessError)]
)
async def test_an_http_refusal_at_the_handshake_is_typed(fake, client, status, expected):
    """Production rejects bad keys at the HTTP level, not with a close code."""
    fake.ws_handshake_status = status
    with pytest.raises(expected) as refused:
        await collect(client)
    assert fake.key not in str(refused.value)  # the keyed URL never reaches a message


async def test_an_http_handshake_failure_of_any_other_kind_stays_keyless(fake, client):
    fake.ws_handshake_status = 503
    with pytest.raises(EpidBotTransportError) as failed:
        await collect(client)
    assert fake.key not in str(failed.value)
    assert "HTTP 503" in str(failed.value)


async def test_unexpected_close_mid_turn_is_a_transport_error(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "download"})
        await ctx.close(code=1011)

    fake.on_turn = script
    with pytest.raises(EpidBotTransportError):
        await collect(client)


async def test_silent_stream_times_out(fake, http):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "download"})
        await asyncio.sleep(10)

    fake.on_turn = script
    client = EpidBotClient(http, fake.base_url, fake.key, idle_timeout_s=0.2)
    with pytest.raises(EpidBotTimeoutError):
        await collect(client)


async def test_a_start_that_never_completed_is_withdrawn(http):
    class FlakySocket:
        def __init__(self) -> None:
            self.frames: list[str] = []
            self.closed = False

        async def send_json(self, frame: dict) -> None:
            self.frames.append(frame["type"])
            if len(self.frames) == 1:
                raise asyncio.CancelledError()  # the bot stopped while ``start`` went out

        async def close(self, **kwargs: object) -> None:
            self.closed = True

    class FlakyHTTP:
        def __init__(self) -> None:
            self.socket = FlakySocket()

        async def ws_connect(self, *args: object, **kwargs: object) -> FlakySocket:
            return self.socket

    http = FlakyHTTP()
    transport = WebSocketTransport(http, "http://127.0.0.1:1", DEFAULT_KEY)  # type: ignore[arg-type]
    with pytest.raises(asyncio.CancelledError):
        async with transport.turn(TurnRequest(message="hi", session_id=1)):
            pass
    assert http.socket.frames == ["start", "cancel"] and http.socket.closed


async def test_breaking_out_early_closes_the_stream_cleanly(fake, client):
    async with client.turn(TurnRequest(message="hi", session_id=1)) as turn:
        async for event in turn:
            assert event.type == "thinking"
            break
    await asyncio.sleep(0.05)  # the fake's script may still try to write
    assert fake.ws_inbox[0]["type"] == "start"
