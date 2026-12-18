"""Core orchestration: accounts, conversation bindings, queueing and the turn runner."""

import asyncio

import pytest
from cryptography.fernet import Fernet
from fake_epidbot import FakeEpidBot

from epidbot_discord.config import Settings
from epidbot_discord.core import (
    SHARED_ACCOUNT_ID,
    AccountLinkError,
    AccountManager,
    AccountQueues,
    ClarificationQuestion,
    ClarificationReply,
    ConversationManager,
    PendingQuestions,
    TurnJob,
    TurnRunner,
    TurnSink,
    session_title,
)
from epidbot_discord.crypto import KeyCipher
from epidbot_discord.epidbot import EpidBotClient, TurnRequest
from epidbot_discord.epidbot.errors import EpidBotQuotaError, EpidBotTransportError
from epidbot_discord.render.progress import ANSWERING, THINKING, WAITING, WORKING, ProgressState
from epidbot_discord.store import Database, Repository
from epidbot_discord.store.repository import DM, THREAD, ConversationKey


@pytest.fixture
async def repo(tmp_path):
    db = Database(tmp_path / "state.db")
    await db.open()
    try:
        yield Repository(db)
    finally:
        await db.close()


def _settings(tmp_path, **overrides) -> Settings:
    from epidbot_discord.config import Settings as S

    return S(
        discord_token="t",
        discord_application_id=1,
        secret_key=Fernet.generate_key().decode(),
        state_db_path=tmp_path / "state.db",
        _env_file=None,
        **overrides,
    )


# -- session titles and conversation bindings --------------------------------


def test_session_title_is_one_line_and_bounded():
    assert session_title("Dengue cases in RJ\nfor 2026") == "Dengue cases in RJ"
    assert session_title("   ") == "New conversation"
    long = session_title("x" * 80)
    assert len(long) == 50 and long.endswith("…")


async def test_session_for_creates_then_reuses(fake, client, repo, tmp_path):
    manager = ConversationManager(repo, _settings(tmp_path))
    key = ConversationKey(DM, scope_id=1, owner_id=1)

    first = await manager.session_for(key, client, "dengue in RJ")
    assert fake.sessions[first]["name"] == "[Discord] dengue in RJ"
    assert await manager.session_for(key, client, "and SP?") == first
    assert len(fake.sessions) == 1

    assert await manager.reset(key) is True
    second = await manager.session_for(key, client, "new topic")
    assert second != first
    assert await manager.current_session(key) == second


async def test_session_for_starts_fresh_after_idle(fake, client, repo, tmp_path):
    settings = _settings(tmp_path, session_idle_hours=0.2 / 3600)  # 0.2 s
    manager = ConversationManager(repo, settings)
    key = ConversationKey(THREAD, scope_id=5, owner_id=1)
    first = await manager.session_for(key, client, "one")
    await asyncio.sleep(0.3)
    second = await manager.session_for(key, client, "two")
    assert second != first


# -- per-account queue --------------------------------------------------------


def _job(name, log, gate=None):
    async def run():
        log.append(f"start {name}")
        if gate is not None:
            await gate.wait()
        log.append(f"end {name}")

    return TurnJob(account_id=1, conversation_id=name, run=run)


async def test_queue_runs_turns_of_one_account_in_order():
    log, gate = [], asyncio.Event()
    queues = AccountQueues()
    first = _job("a", log, gate)
    second = _job("b", log)
    assert await queues.submit(first) == 0
    assert await queues.submit(second) == 1
    await asyncio.sleep(0.01)
    assert log == ["start a"]  # b waits for a
    assert queues.position(1, second) == 1 and queues.running(1) is first
    gate.set()
    await asyncio.sleep(0.01)
    assert log == ["start a", "end a", "start b", "end b"]
    assert queues.running(1) is None
    await queues.aclose()


async def test_queue_cancels_pending_turns_without_running_them():
    log = []
    queues = AccountQueues()
    gate = asyncio.Event()
    running = _job("running", log, gate)
    skip = _job("skip", log)
    keep = _job("keep", log)
    for job in (running, skip, keep):
        await queues.submit(job)
    await asyncio.sleep(0.01)
    assert queues.cancel_pending(lambda job: job is skip) == 1
    assert skip.cancelled.is_set() and keep.cancelled.is_set() is False
    assert queues.find("skip") is None and queues.find("keep") is keep
    gate.set()
    await asyncio.sleep(0.01)
    assert log == ["start running", "end running", "start keep", "end keep"]
    await queues.aclose()


async def test_queue_isolates_accounts():
    log = []
    queues = AccountQueues()
    gate = asyncio.Event()
    a = TurnJob(account_id=1, conversation_id="a1", run=_job("a", log, gate).run)
    b = TurnJob(account_id=2, conversation_id="b", run=_job("b", log).run)
    await queues.submit(a)
    await queues.submit(b)
    await asyncio.sleep(0.01)
    assert log == ["start a", "start b", "end b"]
    gate.set()
    await asyncio.sleep(0.01)
    assert log == ["start a", "start b", "end b", "end a"]  # other accounts don't wait
    await queues.aclose()


async def test_queue_reports_worker_failure_and_keeps_going():
    log = []
    queues = AccountQueues()

    async def boom():
        raise RuntimeError("sink exploded")

    await queues.submit(TurnJob(account_id=1, conversation_id="bad", run=boom))
    await queues.submit(TurnJob(account_id=1, conversation_id="ok", run=_job("ok", log).run))
    await asyncio.sleep(0.01)
    assert log == ["start ok", "end ok"]
    await queues.aclose()


async def test_closing_the_queues_winds_down_a_running_turn():
    log = []
    queues = AccountQueues()

    async def slow():
        try:
            await asyncio.sleep(10)
        finally:
            log.append("wound down")

    await queues.submit(TurnJob(account_id=1, conversation_id="slow", run=slow))
    await asyncio.sleep(0.01)
    await queues.aclose()
    assert log == ["wound down"] and queues.running(1) is None


async def test_closed_queue_refuses_turns():
    queues = AccountQueues()
    await queues.aclose()
    with pytest.raises(RuntimeError):
        await queues.submit(TurnJob(account_id=1, conversation_id="x", run=_job("x", []).run))


# -- typed answers ------------------------------------------------------------


async def test_pending_questions_route_typed_text():
    pending = PendingQuestions()
    key = ConversationKey(DM, 1, 1)
    assert pending.submit_text(key, "RJ") is False
    answers: list[str] = []
    pending.open(key, lambda text: answers.append(text) or True)
    assert pending.is_pending(key)
    assert pending.submit_text(key, "RJ") is True
    assert answers == ["RJ"]
    pending.close(key)
    assert not pending.is_pending(key)


# -- accounts -----------------------------------------------------------------


async def test_link_validates_and_stores_the_key_encrypted(fake, http, repo, tmp_path):
    settings = _settings(tmp_path)
    manager = AccountManager(
        settings,
        repo,
        KeyCipher(settings.secret_key),
        lambda key: EpidBotClient(http, fake.base_url, key),
    )

    credential, warning = await manager.link(10, fake.key)
    assert credential.epidbot_username == "alice" and warning is None

    stored = await repo.get_account(10)
    assert stored is not None and fake.key.encode() not in stored.key_ciphertext
    found = await manager.credential_for(10)
    assert found is not None and found.api_key == fake.key

    assert await manager.unlink(10) is True
    assert await manager.credential_for(10) is None


async def test_link_reports_why_a_key_was_refused(fake, http, repo, tmp_path):
    settings = _settings(tmp_path)
    manager = AccountManager(
        settings,
        repo,
        KeyCipher(settings.secret_key),
        lambda key: EpidBotClient(http, fake.base_url, key),
    )

    with pytest.raises(AccountLinkError) as refused:
        await manager.link(10, "ek_wrong_key_00000000000000")
    assert refused.value.reason == "auth"

    me = await manager.link(10, fake.key)
    assert me[1] is None


async def test_link_flags_unverified_email_but_accepts(http, repo, tmp_path):
    fake = FakeEpidBot(email_verified=False)
    await fake.start()
    try:
        settings = _settings(tmp_path)
        manager = AccountManager(
            settings,
            repo,
            KeyCipher(settings.secret_key),
            lambda key: EpidBotClient(http, fake.base_url, key),
        )
        _, warning = await manager.link(10, fake.key)
        assert warning == "email_unverified"
    finally:
        await fake.stop()


async def test_shared_key_mode_acts_as_one_account(repo, tmp_path):
    settings = _settings(tmp_path, epidbot_api_key="ek_shared_key_000000000")
    manager = AccountManager(settings, repo, KeyCipher(settings.secret_key), lambda key: None)
    credential = await manager.credential_for(123)
    assert credential is not None and credential.api_key == "ek_shared_key_000000000"
    assert SHARED_ACCOUNT_ID == 0
    assert manager.linking_enabled is False


async def test_undecryptable_key_is_dropped(repo, tmp_path):
    settings = _settings(tmp_path)
    await repo.save_account(
        discord_user_id=10,
        epidbot_user_id=1,
        epidbot_username="a",
        plan="",
        key_ciphertext=b"garbage",
    )
    other = KeyCipher(Fernet.generate_key().decode())
    manager = AccountManager(settings, repo, other, lambda key: None)
    assert await manager.credential_for(10) is None
    assert await repo.get_account(10) is None


# -- turn runner --------------------------------------------------------------


class RecordingSink(TurnSink):
    def __init__(self, reply: ClarificationReply | None = None, answer_delay: float = 0.0):
        self.calls: list[tuple[str, object]] = []
        self.reply = reply
        self.answer_delay = answer_delay
        self.asked = asyncio.Event()

    async def progress(self, state: ProgressState) -> None:
        self.calls.append(("progress", state.phase))

    async def ask(self, question: ClarificationQuestion) -> ClarificationReply:
        self.calls.append(("ask", question))
        self.asked.set()
        await asyncio.sleep(self.answer_delay)
        return self.reply if self.reply is not None else ClarificationReply.skip()

    async def completed(self, result) -> None:
        self.calls.append(("completed", result))

    async def stopped(self, reason, partial: str) -> None:
        self.calls.append(("stopped", (reason, partial)))

    async def failed(self, error: Exception) -> None:
        self.calls.append(("failed", error))

    @property
    def final(self) -> tuple[str, object]:
        return self.calls[-1]


async def test_runner_reports_progress_then_completion(fake, client):
    sink = RecordingSink()
    await TurnRunner(client, TurnRequest(message="hi", session_id=1), sink).run()
    assert sink.final[0] == "completed"
    result = sink.final[1]
    assert result.content == "Dengue cases are **rising**." and result.images == []
    phases = [call[1] for call in sink.calls if call[0] == "progress"]
    assert phases[0] == THINKING and WORKING in phases and phases[-1] == ANSWERING


async def test_runner_maps_error_events_to_typed_failures(fake, client):
    async def script(ctx):
        await ctx.send(
            "error",
            {"error": "quota_exceeded", "message": "Over", "quota": {"reset_date": "2026-12-19"}},
        )

    fake.on_turn = script
    sink = RecordingSink()
    await TurnRunner(client, TurnRequest(message="hi", session_id=1), sink).run()
    assert sink.final[0] == "failed" and isinstance(sink.final[1], EpidBotQuotaError)


async def test_runner_reports_stream_errors_as_failures(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "x"})
        await ctx.close(code=1011)

    fake.on_turn = script
    sink = RecordingSink()
    await TurnRunner(client, TurnRequest(message="hi", session_id=1), sink).run()
    assert sink.final[0] == "failed" and isinstance(sink.final[1], EpidBotTransportError)


async def test_runner_cancel_sends_cancel_and_reports_it(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "long"})
        await ctx.cancelled.wait()
        await ctx.send("chunk", {"content": "half "})
        await ctx.send("cancelled")

    fake.on_turn = script
    sink = RecordingSink()
    runner = TurnRunner(client, TurnRequest(message="hi", session_id=1), sink)
    task = asyncio.create_task(runner.run())
    await asyncio.sleep(0.05)
    await runner.cancel()
    await asyncio.wait_for(task, 2)
    assert sink.final == ("stopped", ("cancelled", "half "))
    assert fake.ws_inbox[1] == {"type": "cancel", "payload": {"session_id": 1}}


async def test_runner_answers_a_question_with_the_users_choice(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "ask_user_question"})
        await ctx.send(
            "clarification_request",
            {
                "batch_id": "b1",
                "question": "Which?",
                "questions": [{"header": "State", "question": "Which?", "options": []}],
            },
        )
        answer = await ctx.wait_for_answer()
        await ctx.send("complete", {"content": f"got {answer}", "images": []})

    fake.on_turn = script
    sink = RecordingSink(
        reply=ClarificationReply(answers=[{"header": "State", "values": ["RJ"], "custom": ""}])
    )
    await TurnRunner(client, TurnRequest(message="hi", session_id=1), sink).run()
    assert sink.final[0] == "completed" and "RJ" in sink.final[1].content
    # thinking at once -> tool running -> waiting for the answer -> resumed -> done
    assert [call[0] for call in sink.calls] == [
        "progress",
        "progress",
        "progress",
        "ask",
        "progress",
        "completed",
    ]
    assert [sink.calls[i][1] for i in (0, 1, 2, 4)] == [THINKING, WORKING, WAITING, THINKING]
    assert sink.calls[3][1].question == "Which?"
    sent = fake.ws_inbox[1]
    assert sent["type"] == "clarification_response" and sent["payload"]["answers"][0]["values"] == [
        "RJ"
    ]
    assert sent["payload"]["batch_id"] == "b1"


async def test_runner_skips_an_unanswered_question(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "ask_user_question"})
        await ctx.send("clarification_request", {"batch_id": "b2", "question": "Which?"})
        answer = await ctx.wait_for_answer()
        await ctx.send("complete", {"content": f"got {answer}", "images": []})

    fake.on_turn = script
    sink = RecordingSink(reply=None)
    await TurnRunner(
        client, TurnRequest(message="hi", session_id=1), sink, clarification_timeout_s=0.1
    ).run()
    assert sink.final[0] == "completed"
    sent = fake.ws_inbox[1]
    assert sent["type"] == "clarification_response" and sent["payload"] == {
        "session_id": 1,
        "response": "",
    }


async def test_runner_cancel_during_a_question_unblocks_it(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "ask_user_question"})
        await ctx.send("clarification_request", {"batch_id": "b3", "question": "Which?"})
        await ctx.wait_for_answer()
        await ctx.cancelled.wait()
        await ctx.send("cancelled")

    fake.on_turn = script
    sink = RecordingSink(reply=ClarificationReply.skip(), answer_delay=30)
    runner = TurnRunner(client, TurnRequest(message="hi", session_id=1), sink)
    task = asyncio.create_task(runner.run())
    await asyncio.wait_for(sink.asked.wait(), 2)
    await runner.cancel()
    await asyncio.wait_for(task, 2)
    assert sink.final == ("stopped", ("cancelled", ""))


async def test_runner_tells_epidbot_and_the_user_when_it_is_stopped(fake, client):
    async def until_cancelled(ctx):
        await ctx.cancelled.wait()

    fake.on_turn = until_cancelled
    sink = RecordingSink()
    runner = TurnRunner(client, TurnRequest(message="hi", session_id=1), sink)
    task = asyncio.create_task(runner.run())
    await asyncio.sleep(0.05)  # the start frame is out and the runner is listening
    task.cancel()  # what shutting the bot down does
    with pytest.raises(asyncio.CancelledError):
        await task
    assert sink.final == ("stopped", ("shutdown", ""))
    assert [frame["type"] for frame in fake.ws_inbox] == ["start", "cancel"]


async def test_runner_times_out_a_slow_turn(fake, client):
    async def script(ctx):
        await ctx.send("tool_start", {"tool_name": "long"})
        await asyncio.sleep(30)

    fake.on_turn = script
    sink = RecordingSink()
    await TurnRunner(client, TurnRequest(message="hi", session_id=1), sink, timeout_s=0.2).run()
    assert sink.final == ("stopped", ("timeout", ""))


async def test_runner_reports_a_turn_interrupted_elsewhere(fake, client):
    async def script(ctx):
        await ctx.send("chunk", {"content": "so far"})
        await ctx.send("turn_interrupted", {"partial_content": "so far, cut"})

    fake.on_turn = script
    sink = RecordingSink()
    await TurnRunner(client, TurnRequest(message="hi", session_id=1), sink).run()
    assert sink.final == ("stopped", ("interrupted", "so far, cut"))


async def test_runner_reports_a_sink_failure_instead_of_hanging(fake, client):
    class BrokenSink(RecordingSink):
        async def completed(self, result) -> None:
            raise RuntimeError("discord exploded")

    sink = BrokenSink()
    await TurnRunner(client, TurnRequest(message="hi", session_id=1), sink).run()
    assert sink.calls[-1][0] == "failed" and isinstance(sink.calls[-1][1], RuntimeError)


async def test_runner_without_live_preview(fake, client):
    sink = RecordingSink()
    await TurnRunner(
        client, TurnRequest(message="hi", session_id=1), sink, live_preview=False
    ).run()
    assert sink.final[0] == "completed"


def test_question_typed_ok_only_for_a_single_question():
    single = ClarificationQuestion.from_event({"question": "q", "questions": [{"header": "a"}]})
    batch = ClarificationQuestion.from_event(
        {"question": "q", "questions": [{"header": "a"}, {"header": "b"}]}
    )
    closed = ClarificationQuestion.from_event(
        {"question": "q", "allow_free_text": False, "questions": [{"header": "a"}]}
    )
    assert single.typed_ok and not batch.typed_ok and not closed.typed_ok
    assert ClarificationReply.skip().skipped and not ClarificationReply(text="RJ").skipped
