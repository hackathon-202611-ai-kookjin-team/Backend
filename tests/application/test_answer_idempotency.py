"""같은 답이 두 번 와도(두 번 누름·네트워크 재시도) 한 번만 처리한다: AI 호출도, 재녹음 기회도."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from app.application.errors import AnswerInProgressError
from app.application.ports import AudioClip, TranscriptionRequest
from app.application.sources import SampleSource, SourceLoaderRegistry
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.application.use_cases.submit_turn_answer import (
    SubmitTurnAnswer,
    SubmitTurnAnswerCommand,
    TurnAnswerResult,
)
from app.domain.answer import AnswerRules
from app.domain.session import Session
from app.infrastructure.persistence import InMemoryAudioStore, InMemorySessionRepository
from app.infrastructure.sources.samples import SampleLibrary
from tests.conftest import FixedClock, SequentialIds, StaticToolkitProvider, fake_toolkit

AUDIO = AudioClip(content=b"\x1aE\xdf\xa3webm", filename="a.webm", content_type="audio/webm")


class SlowStt:
    def __init__(self) -> None:
        self.calls = 0

    async def transcribe(self, request: TranscriptionRequest) -> str:
        self.calls += 1
        await asyncio.sleep(0.03)
        return f"{self.calls}번째로 들은 답이에요. 단어를 정규화해서 셉니다."


class World:
    def __init__(self) -> None:
        self.stt = SlowStt()
        toolkit = replace(fake_toolkit(typed=False), transcriber=self.stt)
        ai = StaticToolkitProvider(live=toolkit, demo=toolkit)
        self.repo = InMemorySessionRepository()
        clock, ids = FixedClock(), SequentialIds()
        self.start = StartSession(
            loader=SourceLoaderRegistry().register("sample", SampleLibrary()),
            ai=ai, repository=self.repo, ids=ids, clock=clock, rules=AnswerRules(),
        )  # fmt: skip
        self.submit = SubmitTurnAnswer(
            repository=self.repo, ai=ai, audio_store=InMemoryAudioStore(), clock=clock
        )

    async def session(self) -> Session:
        return await self.start.execute(
            StartSessionCommand(student_name="홍길동", source=SampleSource("word-count"))
        )

    async def say(self, session: Session, attempt_id: str | None) -> TurnAnswerResult:
        item = session.questions[0]
        return await self.submit.execute(
            SubmitTurnAnswerCommand(
                session_id=session.id,
                question_id=item.question.id,
                turn_id=item.main_turn.id,
                answer=AnswerInput(duration_sec=20, audio=AUDIO),
                client_attempt_id=attempt_id,
            )
        )


async def test_the_same_recording_sent_twice_at_once_is_processed_once() -> None:
    world = World()
    session = await world.session()
    first, second = await asyncio.gather(world.say(session, "rec-1"), world.say(session, "rec-1"))
    assert world.stt.calls == 1  # 음성 인식·꼬리질문은 한 번만
    assert first.attempt == second.attempt and first.next_turn == second.next_turn
    turn = world.repo.get(session.id).questions[0].main_turn
    assert len(turn.attempts) == 1 and turn.attempts[0].client_attempt_id == "rec-1"


async def test_the_same_recording_sent_again_later_is_not_a_rerecord() -> None:
    world = World()
    session = await world.session()
    first = await world.say(session, "rec-1")
    again = await world.say(session, "rec-1")  # 응답을 놓쳐 다시 보냈다
    assert world.stt.calls == 1 and again.attempt == first.attempt
    assert again.rerecords_left == first.rerecords_left == 1  # 재녹음 기회를 쓰지 않는다
    assert again.next_turn is not None and first.next_turn is not None
    assert again.next_turn.id == first.next_turn.id  # 같은 꼬리질문으로 이어진다
    rerecorded = await world.say(session, "rec-2")  # 새 녹음은 새 id: 이것이 재녹음이다
    assert (
        world.stt.calls == 2 and rerecorded.attempt.number == 2 and rerecorded.rerecords_left == 0
    )
    assert (
        await world.say(session, "rec-1")
    ).attempt.number == 1  # 옛 id는 여전히 그 답을 가리킨다


async def test_a_different_request_for_a_turn_being_processed_is_turned_away_before_any_ai_call() -> (
    None
):
    world = World()
    session = await world.session()
    running = asyncio.create_task(world.say(session, None))
    await asyncio.sleep(0.005)
    for other in (None, "rec-9"):
        with pytest.raises(AnswerInProgressError):
            await world.say(session, other)
    await running
    assert world.stt.calls == 1  # 두 번째 요청은 음성 인식을 부르지 않았다
    assert (
        await world.say(session, None)
    ).attempt.number == 2  # 끝난 뒤 id 없이 보내면 예전처럼 재녹음
