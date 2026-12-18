"""Polling (REST) transport against the in-process fake EpidBot."""

import pytest

from epidbot_discord.epidbot import EpidBotClient, TurnRequest, UnsupportedOperationError


def rest_client(fake, http) -> EpidBotClient:
    return EpidBotClient(http, fake.base_url, fake.key, transport="rest", poll_interval_s=0.02)


async def collect(client, request=None):
    request = request or TurnRequest(message="hi", session_id=3, locale="pt-BR")
    async with client.turn(request) as turn:
        return [event async for event in turn]


async def test_polls_until_the_job_completes(fake, http):
    fake.rest_delay_s = 0.1
    events = await collect(rest_client(fake, http))
    assert [event.type for event in events] == ["complete"]
    assert events[0].data["content"] == "Done."
    assert events[0].session_id == 3
    submit = fake.requests[0]
    assert submit == ("POST", "/api/v1/chat", {"message": "hi", "session_id": 3, "locale": "pt-BR"})
    polls = [r for r in fake.requests if r[1].startswith("/api/v1/chat/job_")]
    assert len(polls) >= 2


async def test_completed_job_with_error_yields_error_event(fake, http):
    fake.rest_result = {"status": "completed", "content": "", "error": "agent gave up"}
    events = await collect(rest_client(fake, http))
    assert [event.type for event in events] == ["error"]
    assert events[0].data == {"error": "agent gave up"}


async def test_failed_job_yields_error_event(fake, http):
    fake.rest_result = {"status": "failed", "error": "boom"}
    events = await collect(rest_client(fake, http))
    assert [(e.type, e.data) for e in events] == [("error", {"error": "boom"})]


async def test_cancelled_job_yields_cancelled_event(fake, http):
    fake.rest_result = {"status": "cancelled"}
    events = await collect(rest_client(fake, http))
    assert [event.type for event in events] == ["cancelled"]


async def test_controls_are_unsupported(fake, http):
    turn = rest_client(fake, http).turn(TurnRequest(message="hi", session_id=1))
    async with turn as running:
        with pytest.raises(UnsupportedOperationError):
            await running.cancel()
        with pytest.raises(UnsupportedOperationError):
            await running.answer(None, text="RJ")


async def test_images_are_rejected_before_submitting(fake, http):
    request = TurnRequest(message="hi", session_id=1, images=("plots/a.png",))
    with pytest.raises(ValueError):
        await collect(rest_client(fake, http), request)
    assert not any(r[1] == "/api/v1/chat" for r in fake.requests)
