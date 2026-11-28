"""AI 평가 호출이 실패하면 규칙(낱말 맞추기)으로 대신하고 "규칙 기반 평가"로 표시한다.
교수는 다시 평가를 돌려 그 질문들을 되살릴 수 있다(답·교수 판정은 그대로)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.application.sources import SampleSource, SourceLoaderRegistry
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.complete_session import CompleteSession
from app.application.use_cases.record_judgment import RecordJudgment, RecordJudgmentCommand
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.application.use_cases.submit_turn_answer import SubmitTurnAnswer, SubmitTurnAnswerCommand
from app.domain.answer import AnswerRules
from app.domain.assessment import RULE_BASED_FLAG, Verdict
from app.domain.errors import QuestionNotFoundError, ReportNotReadyError
from app.domain.session import Session
from app.infrastructure.ai.claude_client import ClaudeCallError
from app.infrastructure.ai.claude_evaluator import ClaudeAnswerEvaluator
from app.infrastructure.ai.fake import FakeAnswerEvaluator
from app.infrastructure.exam_stores import InMemoryObservationLog
from app.infrastructure.persistence import InMemoryAudioStore, InMemorySessionRepository
from app.infrastructure.sources.samples import SampleLibrary
from tests.conftest import FixedClock, SequentialIds, StaticToolkitProvider, fake_toolkit
from tests.infrastructure.test_ai_adapters import StubClaude

GOOD: dict[str, Any] = {
    "verdict": "understood",
    "summary": "핵심 흐름을 자기 말로 설명함",
    "evidence_quotes": [],
    "concepts_explained": [],
    "concepts_missing": [],
    "main_coverage": 0.9,
    "follow_up_coverage": 0.8,
}


class World:
    def __init__(self, *responses: dict[str, Any] | Exception) -> None:
        self.stub = StubClaude(*responses)
        evaluator = ClaudeAnswerEvaluator(self.stub, model="m", fallback=FakeAnswerEvaluator())  # type: ignore[arg-type]
        toolkit = replace(fake_toolkit(typed=True), evaluator=evaluator)
        ai = StaticToolkitProvider(live=toolkit, demo=toolkit)
        clock, ids = FixedClock(), SequentialIds()
        self.repo = InMemorySessionRepository()
        self.start = StartSession(
            loader=SourceLoaderRegistry().register("sample", SampleLibrary()),
            ai=ai,
            repository=self.repo,
            ids=ids,
            clock=clock,
            rules=AnswerRules(),
        )
        self.submit = SubmitTurnAnswer(
            repository=self.repo, ai=ai, audio_store=InMemoryAudioStore(), clock=clock
        )
        self.complete = CompleteSession(
            repository=self.repo, ai=ai, observations=InMemoryObservationLog(), clock=clock
        )
        self.judge = RecordJudgment(repository=self.repo)

    async def answered(self) -> Session:
        session = await self.start.execute(
            StartSessionCommand(student_name="홍길동", source=SampleSource("word-count"))
        )
        for item in session.questions:
            turn_id: str | None = item.main_turn.id
            while turn_id is not None:
                result = await self.submit.execute(
                    SubmitTurnAnswerCommand(
                        session_id=session.id,
                        question_id=item.question.id,
                        turn_id=turn_id,
                        answer=AnswerInput(duration_sec=20, typed_transcript="단어를 세요."),
                    )
                )
                turn_id = result.next_turn.id if result.next_turn else None
        return session


def flags(session: Session) -> list[tuple[str, ...]]:
    return [e.assessment.flags for e in session.require_report().evaluations]


async def test_failed_evaluation_is_marked_and_reevaluation_restores_it() -> None:
    down = ClaudeCallError("답변 평가 호출 실패: RateLimitError")
    world = World(down, down, down, GOOD, GOOD, GOOD)
    session = await world.answered()
    done = await world.complete.execute(session.id)
    assert all(RULE_BASED_FLAG in f for f in flags(done))  # 셋 다 낱말 맞추기로 대신했다
    first = done.questions[0].question.id
    world.judge.execute(RecordJudgmentCommand(done.id, first, Verdict.PARTIAL))
    again = await world.complete.reevaluate(done.id, only_rule_based=True)
    assert flags(again) == [(), (), ()] and len(world.stub.calls) == 6
    assert [e.assessment.verdict for e in again.require_report().evaluations] == [
        Verdict.UNDERSTOOD
    ] * 3
    stored = world.repo.get(done.id)
    assert stored.progress(first).professor_verdict is Verdict.PARTIAL  # 교수 판정은 그대로
    assert stored.completed_at == done.completed_at
    await world.complete.reevaluate(done.id, only_rule_based=True)  # 남은 것이 없으면 부르지 않는다
    assert len(world.stub.calls) == 6


async def test_reevaluating_one_question_leaves_the_others_alone() -> None:
    down = ClaudeCallError("down")
    world = World(GOOD, down, GOOD, {**GOOD, "verdict": "partial"})
    session = await world.answered()
    done = await world.complete.execute(session.id)
    assert [RULE_BASED_FLAG in f for f in flags(done)] == [False, True, False]
    second = done.questions[1].question.id
    again = await world.complete.reevaluate(done.id, second)
    verdicts = [e.assessment.verdict for e in again.require_report().evaluations]
    assert verdicts == [Verdict.UNDERSTOOD, Verdict.PARTIAL, Verdict.UNDERSTOOD]
    assert flags(again) == [(), (), ()] and len(world.stub.calls) == 4
    with pytest.raises(QuestionNotFoundError):
        await world.complete.reevaluate(done.id, "nope")


async def test_reevaluation_needs_a_completed_session() -> None:
    world = World()
    session = await world.answered()
    with pytest.raises(ReportNotReadyError):
        await world.complete.reevaluate(session.id)
