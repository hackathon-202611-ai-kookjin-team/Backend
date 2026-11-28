from __future__ import annotations

import itertools
import os
import random
from datetime import UTC, datetime, timedelta

import pytest

from app.application.ports import AiToolkit
from app.config import Settings
from app.domain.answer import AnswerRules
from app.domain.question import Question
from app.domain.session import AnswerHandling, Session, SessionMode
from app.domain.submission import Submission
from app.infrastructure.ai.fake import (
    FakeAnswerEvaluator,
    FakeFollowUpPolicy,
    FakeSpeechTranscriber,
    FakeTelemetrySimulator,
)
from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator
from app.infrastructure.integrity.rules import RuleBasedIntegrityAnalyzer
from app.infrastructure.integrity.style import RuleBasedStyleDetector
from app.infrastructure.sources.samples import SampleLibrary

# 테스트는 개발자 PC의 실제 API 키를 쓰지 않는다: .env(SEOLMYEONG_AI_MODE=live와 키)도, 셸에 걸린
# ANTHROPIC_API_KEY·OPENAI_API_KEY도 읽지 않는다. 읽으면 키를 정하지 않은 테스트가 실제 Claude·OpenAI를
# 부르고(비용) 결과가 PC마다 달라진다. 키가 필요한 테스트는 가짜 키를 Settings에 직접 넘긴다.
Settings.model_config["env_file"] = None
for _name in (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "SEOLMYEONG_ANTHROPIC_API_KEY",
    "SEOLMYEONG_OPENAI_API_KEY",
):
    os.environ.pop(_name, None)


class FixedClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 24, 9, 0, tzinfo=UTC)

    def now(self) -> datetime:
        self.current += timedelta(seconds=1)
        return self.current


class SequentialIds:
    def __init__(self) -> None:
        self._counter = itertools.count(1)

    def new_id(self) -> str:
        return f"id{next(self._counter)}"


class StaticToolkitProvider:
    def __init__(
        self, live: AiToolkit, demo: AiToolkit, *, live_answers_available: bool = False
    ) -> None:
        self._toolkits = {SessionMode.LIVE: live, SessionMode.DEMO: demo}
        self._answers = {AnswerHandling.LIVE: live, AnswerHandling.SCRIPTED: demo}
        self.live_answers_available = live_answers_available

    def for_mode(self, mode: SessionMode) -> AiToolkit:
        return self._toolkits[mode]

    def for_answers(self, handling: AnswerHandling) -> AiToolkit:
        return self._answers[handling]


def seeded_generator(seed: int = 7) -> HeuristicQuestionGenerator:
    return HeuristicQuestionGenerator(lambda: random.Random(seed))


def fake_toolkit(*, typed: bool, simulator: bool = False) -> AiToolkit:
    return AiToolkit(
        question_generator=seeded_generator(),
        follow_up_policy=FakeFollowUpPolicy(),
        evaluator=FakeAnswerEvaluator(),
        transcriber=FakeSpeechTranscriber(),
        integrity_analyzer=RuleBasedIntegrityAnalyzer(RuleBasedStyleDetector()),
        typed_answers_allowed=typed,
        telemetry_simulator=FakeTelemetrySimulator() if simulator else None,
    )


def load_sample(sample_id: str) -> Submission:
    return SampleLibrary().get(sample_id)


def make_session(
    sample_id: str = "word-count",
    *,
    rules: AnswerRules | None = None,
    mode: SessionMode = SessionMode.LIVE,
) -> Session:
    submission = load_sample(sample_id)
    drafts = seeded_generator().generate_sync(submission, 3)
    questions = [
        Question.from_draft(d, question_id=f"q{i}", order=i) for i, d in enumerate(drafts, start=1)
    ]
    return Session.start(
        session_id="s1",
        student_name="홍길동",
        submission=submission,
        questions=questions,
        rules=rules or AnswerRules(),
        mode=mode,
        created_at=datetime(2026, 11, 24, tzinfo=UTC),
    )


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def ids() -> SequentialIds:
    return SequentialIds()
