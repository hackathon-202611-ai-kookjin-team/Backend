"""세션 시작 접수: 멱등 키(같은 키 = 같은 세션, 생성은 한 번)와 비동기 시작(접수 → 생성 → 세션),
실패 뒤 다시 시도, 제한 시간, 서버가 다시 켜졌을 때 멈춘 접수 정리."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from app.application.errors import EmptySourceError, SessionNotFoundError
from app.application.sources import SampleSource
from app.application.use_cases.session_start import PendingStart, PendingStatus, SessionStartFlow
from app.application.use_cases.start_session import StartSessionCommand
from app.domain.answer import AnswerRules
from app.domain.session import Session
from app.infrastructure.file_stores import FileStartRegistry
from app.infrastructure.persistence import InMemorySessionRepository, InMemoryStartRegistry
from tests.conftest import FixedClock, SequentialIds, make_session

COMMAND = StartSessionCommand(student_name="홍길동", source=SampleSource("word-count"))


class StubStart:
    """`StartSession` 대역: 부른 횟수를 세고, 정해 둔 만큼 기다리거나 실패한다."""

    def __init__(self, sessions: InMemorySessionRepository, *, delay: float = 0.01) -> None:
        self.sessions = sessions
        self.delay = delay
        self.calls = 0
        self.failures: list[Exception] = []

    async def execute(self, command: StartSessionCommand) -> Session:
        self.calls += 1
        number = self.calls
        await asyncio.sleep(self.delay)
        if self.failures:
            raise self.failures.pop(0)
        session = replace(make_session(), id=command.session_id or f"new{number}")
        self.sessions.add(session)
        return session


def flow(
    start: StubStart, registry: InMemoryStartRegistry | None = None, *, timeout: float = 5.0
) -> SessionStartFlow:
    return SessionStartFlow(
        start=start,  # type: ignore[arg-type]
        sessions=start.sessions,
        registry=registry or InMemoryStartRegistry(),
        ids=SequentialIds(),
        clock=FixedClock(),
        rules=AnswerRules(),
        timeout_sec=timeout,
    )


async def settled(starter: SessionStartFlow, session_id: str) -> PendingStart | None:
    for _ in range(200):
        pending = starter.pending(session_id)
        if pending is None or pending.status is not PendingStatus.GENERATING:
            return pending
        await asyncio.sleep(0.005)
    raise AssertionError("접수가 끝나지 않았다")


async def test_without_a_key_every_request_starts_its_own_session() -> None:
    start = StubStart(InMemorySessionRepository())
    starter = flow(start)
    first, second = await asyncio.gather(starter.run(COMMAND), starter.run(COMMAND))
    assert start.calls == 2 and first.id != second.id


async def test_same_key_shares_one_generation_even_while_it_is_running() -> None:
    start = StubStart(InMemorySessionRepository(), delay=0.05)
    starter = flow(start)
    first, retried = await asyncio.gather(starter.run(COMMAND, "k1"), starter.run(COMMAND, "k1"))
    later = await starter.run(COMMAND, "k1")  # 끝난 뒤에 다시 와도 같은 세션
    other = await starter.run(COMMAND, "k2")
    assert first.id == retried.id == later.id and other.id != first.id
    assert start.calls == 2  # k1 한 번 + k2 한 번


async def test_a_failed_keyed_start_can_be_sent_again() -> None:
    start = StubStart(InMemorySessionRepository())
    start.failures.append(EmptySourceError("빈 파일"))
    starter = flow(start)
    with pytest.raises(EmptySourceError):
        await starter.run(COMMAND, "k1")
    session = await starter.run(COMMAND, "k1")
    assert start.calls == 2 and start.sessions.exists(session.id)


async def test_async_start_returns_at_once_then_becomes_a_session_with_the_same_id() -> None:
    start = StubStart(InMemorySessionRepository(), delay=0.03)
    starter = flow(start)
    pending = starter.begin(COMMAND, "k1")
    assert isinstance(pending, PendingStart) and pending.status is PendingStatus.GENERATING
    assert not start.sessions.exists(pending.session_id)
    again = starter.begin(COMMAND, "k1")  # 기다리는 동안 다시 보내도 같은 접수
    assert isinstance(again, PendingStart) and again.session_id == pending.session_id
    assert await settled(starter, pending.session_id) is None  # 접수 기록은 사라지고
    assert start.sessions.get(pending.session_id).id == pending.session_id  # 세션이 생겼다
    done = starter.begin(COMMAND, "k1")
    assert isinstance(done, Session) and done.id == pending.session_id and start.calls == 1


async def test_failed_async_start_keeps_the_submission_and_can_be_retried() -> None:
    start = StubStart(InMemorySessionRepository())
    start.failures.append(EmptySourceError("제출물에서 글이나 풀이를 찾지 못했어요."))
    starter = flow(start)
    pending = starter.begin(COMMAND)
    assert isinstance(pending, PendingStart)
    failed = await settled(starter, pending.session_id)
    assert failed is not None and failed.status is PendingStatus.FAILED
    assert failed.failure is not None and failed.failure.error == "EmptySourceError"
    retried = starter.retry(pending.session_id)
    assert isinstance(retried, PendingStart) and retried.attempts == 2
    assert retried.status is PendingStatus.GENERATING
    assert await settled(starter, pending.session_id) is None
    assert isinstance(starter.retry(pending.session_id), Session)  # 이미 됐으면 그 세션
    with pytest.raises(SessionNotFoundError):
        starter.retry("nope")


async def test_generation_that_never_finishes_is_failed_by_the_timeout() -> None:
    start = StubStart(InMemorySessionRepository(), delay=5)
    starter = flow(start, timeout=0.02)
    pending = starter.begin(COMMAND)
    assert isinstance(pending, PendingStart)
    failed = await settled(starter, pending.session_id)
    assert failed is not None and failed.status is PendingStatus.FAILED
    assert failed.failure is not None and failed.failure.error == "TimeoutError"


async def test_restart_turns_a_stuck_generating_record_into_a_retryable_failure(
    tmp_path: Path,
) -> None:
    registry = FileStartRegistry(tmp_path)
    start = StubStart(InMemorySessionRepository(), delay=5)
    starter = flow(start, registry)
    pending = starter.begin(COMMAND, "k1")
    assert isinstance(pending, PendingStart)
    # 서버가 꺼졌다 켜진다: 돌던 작업은 사라지고 디스크에는 generating이 남아 있다.
    reopened = FileStartRegistry(tmp_path)
    stale = reopened.pending(pending.session_id)
    assert stale is not None and stale.status is PendingStatus.FAILED
    assert stale.failure is not None and stale.failure.error == "GenerationInterruptedError"
    assert reopened.session_for_key("k1") == pending.session_id  # 키도 남는다
    restarted = flow(StubStart(start.sessions), reopened)
    assert isinstance(restarted.retry(pending.session_id), PendingStart)
    assert await settled(restarted, pending.session_id) is None
    assert start.sessions.exists(pending.session_id)
    assert FileStartRegistry(tmp_path).pending(pending.session_id) is None
