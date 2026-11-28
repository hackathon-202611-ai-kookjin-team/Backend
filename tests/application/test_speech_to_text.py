"""음성 답변의 받아쓰기: 서버 인식이 먼저이고, 실패하면 브라우저 받아쓰기로 이어 가되 표시한다.
침묵·소음(빈 인식)은 지어내지 않고 다시 녹음하게 한다."""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.application.errors import TranscriptionError
from app.application.ports import AudioClip, TranscriptionRequest
from app.application.sources import SampleSource, SourceLoaderRegistry
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.application.use_cases.submit_turn_answer import SubmitTurnAnswer, SubmitTurnAnswerCommand
from app.domain.answer import DEVICE_TRANSCRIPT_LABEL, RERECORD_LABEL, AnswerRules
from app.domain.errors import EmptyAnswerError
from app.domain.session import Session
from app.infrastructure.persistence import InMemoryAudioStore, InMemorySessionRepository
from app.infrastructure.sources.samples import SampleLibrary
from tests.conftest import FixedClock, SequentialIds, StaticToolkitProvider, fake_toolkit

AUDIO = AudioClip(content=b"\x1aE\xdf\xa3webm", filename="a.webm", content_type="audio/webm")


class Stt:
    """정해 둔 결과(글 또는 예외)를 차례로 내는 받아쓰기 대역."""

    def __init__(self, *outcomes: str | Exception) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[TranscriptionRequest] = []

    async def transcribe(self, request: TranscriptionRequest) -> str:
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class World:
    def __init__(self, stt: Stt) -> None:
        toolkit = replace(fake_toolkit(typed=False), transcriber=stt)
        ai = StaticToolkitProvider(live=toolkit, demo=toolkit)
        self.repo = InMemorySessionRepository()
        self.audio = InMemoryAudioStore()
        clock, ids = FixedClock(), SequentialIds()
        self.start = StartSession(
            loader=SourceLoaderRegistry().register("sample", SampleLibrary()),
            ai=ai, repository=self.repo, ids=ids, clock=clock, rules=AnswerRules(),
        )  # fmt: skip
        self.submit = SubmitTurnAnswer(
            repository=self.repo, ai=ai, audio_store=self.audio, clock=clock
        )

    async def session(self) -> Session:
        return await self.start.execute(
            StartSessionCommand(student_name="홍길동", source=SampleSource("word-count"))
        )

    async def say(self, session: Session, turn_id: str, device: str | None = None) -> object:
        qid = session.questions[0].question.id
        return await self.submit.execute(
            SubmitTurnAnswerCommand(
                session_id=session.id,
                question_id=qid,
                turn_id=turn_id,
                answer=AnswerInput(duration_sec=20, audio=AUDIO, device_transcript=device),
            )
        )


async def test_server_transcript_is_authoritative_over_the_devices() -> None:
    stt = Stt("서버가 들은 답이에요. 단어를 정규화해서 셉니다.")
    world = World(stt)
    session = await world.session()
    turn = session.questions[0].main_turn.id
    await world.say(session, turn, device="브라우저가 들은 답")
    attempt = world.repo.get(session.id).questions[0].main_turn.attempts[0]
    assert attempt.transcript.startswith("서버가 들은 답") and not attempt.from_device_transcript
    assert attempt.label is None and stt.requests[0].duration_sec == 20  # 길이도 넘긴다


async def test_stt_failure_falls_back_to_the_device_transcript_and_says_so() -> None:
    world = World(Stt(TranscriptionError("음성 인식 실패: APITimeoutError")))
    session = await world.session()
    turn = session.questions[0].main_turn.id
    await world.say(
        session, turn, device="정규화를 먼저 해서 같은 단어가 따로 세어지지 않게 했어요."
    )
    stored = world.repo.get(session.id).questions[0].main_turn
    attempt = stored.attempts[0]
    assert attempt.from_device_transcript and attempt.label == DEVICE_TRANSCRIPT_LABEL
    assert attempt.transcript.startswith("정규화를 먼저")
    assert (
        attempt.audio_id is not None and world.audio.get(attempt.audio_id) == AUDIO
    )  # 녹음은 남는다
    assert len(world.repo.get(session.id).questions[0].turns) == 2  # 꼬리질문으로 이어진다


async def test_stt_failure_without_a_device_transcript_asks_to_send_again() -> None:
    world = World(Stt(TranscriptionError("down"), "두 번째에는 들렸어요. 단어를 세요."))
    session = await world.session()
    turn = session.questions[0].main_turn.id
    with pytest.raises(TranscriptionError):
        await world.say(session, turn)
    assert (
        world.repo.get(session.id).questions[0].main_turn.attempts == []
    )  # 시도 횟수를 쓰지 않는다
    await world.say(session, turn)  # 같은 턴으로 다시 보내면 된다
    assert len(world.repo.get(session.id).questions[0].main_turn.attempts) == 1


async def test_silence_is_an_empty_answer_even_if_the_device_heard_something() -> None:
    """서버가 아무 말도 못 들었으면(침묵·소음) 브라우저가 주운 소리(읽어 준 질문일 수 있다)로 채우지 않는다."""
    world = World(Stt(""))
    session = await world.session()
    with pytest.raises(EmptyAnswerError):
        await world.say(session, session.questions[0].main_turn.id, device="질문을 읽어 주는 소리")


async def test_rerecord_and_device_labels_combine() -> None:
    world = World(Stt("처음 답이에요. 단어를 세요.", TranscriptionError("down")))
    session = await world.session()
    turn = session.questions[0].main_turn.id
    await world.say(session, turn)
    await world.say(session, turn, device="다시 말한 답이에요. 정규화해서 세요.")
    second = world.repo.get(session.id).questions[0].main_turn.attempts[1]
    assert second.label == f"{RERECORD_LABEL} · {DEVICE_TRANSCRIPT_LABEL}"
