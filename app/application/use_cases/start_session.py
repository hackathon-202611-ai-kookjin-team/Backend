from __future__ import annotations

import logging
from dataclasses import dataclass

from app.application.blueprints import fit_to_criteria, ground_draft, unflagged_draft
from app.application.errors import EmptySourceError, QuestionGenerationError
from app.application.ports import (
    AiToolkitProvider,
    Clock,
    IdGenerator,
    PlainQuestionWriter,
    QuestionBrief,
    SessionRepository,
    SourceRequest,
    SubmissionLoader,
    TokenGenerator,
)
from app.domain.answer import AnswerRules
from app.domain.assignment import Assignment
from app.domain.demo_script import DemoProfile
from app.domain.errors import InvalidSessionError
from app.domain.exam import ExamMode
from app.domain.question import Question, QuestionDraft
from app.domain.rubric import Criterion, ReviewMode
from app.domain.session import (
    QUESTIONS_PER_SESSION,
    AnswerHandling,
    DemoScenario,
    Session,
    SessionMode,
)

logger = logging.getLogger(__name__)

RELAYED_NAME_MARKER = "(시연-낭독)"


def resolve_scenario(
    mode: SessionMode, requested: DemoScenario | None, student_name: str
) -> DemoScenario | None:
    """체험 모드에서만 시연 시나리오를 쓴다. 이름에 '(시연-낭독)'이 있으면 relayed."""
    if mode is not SessionMode.DEMO:
        return None
    if requested is not None:
        return requested
    if RELAYED_NAME_MARKER in student_name:
        return DemoScenario.RELAYED
    return DemoScenario.HONEST


@dataclass(frozen=True, slots=True)
class StartSessionCommand:
    student_name: str
    source: SourceRequest
    mode: SessionMode = SessionMode.LIVE
    scenario: DemoScenario | None = None  # demo 모드에서만 의미가 있다
    # demo 모드인데 답은 실제로 다루기를 바란다(과제에 응시한 사람). 서버에 실제 AI가 있을 때만 그렇게 되고,
    # 일부러 고른 낭독 시연(relayed)·시드의 대본 학생은 대본 그대로다 → `plan_answers`.
    live_answers: bool = False
    exam_mode: ExamMode = ExamMode.VOICE_ONLY
    assignment: Assignment | None = None  # 과제에 낸 제출이면 그 과제(안내문·goals로 질문을 만든다)
    # 내부용(시드): 시연 대본의 학생 유형. i번째 값은 goal i를 겨냥한 질문(goal이 없으면 i번째 질문)에.
    demo_profiles: tuple[DemoProfile, ...] = ()
    preview: bool = False  # 교수의 미리 보기(목록·지도·통계에서 빠지고 검수 대기 없이 연다)
    session_id: str | None = None  # 접수할 때 미리 정한 id(비동기 시작·멱등 키). 비우면 새로 만든다
    session_token: str | None = (
        None  # 접수할 때 미리 정한 세션 토큰(비동기 시작). 비우면 새로 만든다
    )


def plan_answers(
    command: StartSessionCommand, *, live_available: bool
) -> tuple[AnswerHandling, DemoScenario | None]:
    """이 응시의 답을 어떻게 다룰지와, 그때 쓸 시연 시나리오.

    질문의 출처(`mode`)와 따로 정한다. demo 모드라도 실제 사람이 과제에 응시했고(`live_answers`) 서버에
    실제 AI가 붙어 있으면 답은 실제로 다룬다: 녹음을 받아쓰고, 그 말로 이어 묻고, 평가한다. 이때 시연
    시나리오는 없다(흉내 낼 학생이 없다 — "직접 설명"은 말 그대로 직접 설명하는 것이다).
    대본으로 남는 경우: 시드가 만드는 반 학생(`live_answers=False`·`demo_profiles`), 일부러 고른 낭독
    시연(`relayed` 또는 이름의 "(시연-낭독)"), 서버에 실제 AI가 없을 때.
    """
    if command.mode is SessionMode.LIVE:
        return AnswerHandling.LIVE, None
    scenario = resolve_scenario(command.mode, command.scenario, command.student_name)
    simulated = (
        not command.live_answers
        or bool(command.demo_profiles)
        or scenario is DemoScenario.RELAYED
        or not live_available
    )
    if simulated:
        return AnswerHandling.SCRIPTED, scenario
    return AnswerHandling.LIVE, None


def profiles_for_questions(
    questions: list[Question], plan: tuple[DemoProfile, ...]
) -> tuple[DemoProfile, ...]:
    """goal별(없으면 순서별) 프로필 계획을 질문 순서대로 펼친다."""
    if not plan:
        return ()
    result: list[DemoProfile] = []
    for index, question in enumerate(questions):
        key = question.goal_index if question.goal_index is not None else index
        result.append(plan[key] if key < len(plan) else plan[-1])
    return tuple(result)


class StartSession:
    """제출물을 읽고, 실제 위치에 고정된 질문(탭 과제 포함)으로 새 세션을 연다.

    질문은 세션 모드의 생성기가 만든다(demo면 시연 대본의 검수된 질문 — 바로 나온다). 답을 어떻게
    다룰지는 따로 정해 세션에 적는다(`plan_answers`).

    과제 세션은 루브릭 기준마다 질문 하나, 과제 없는 세션은 3개. 검수 후 응시 과제면
    질문을 만든 뒤 `awaiting_review`로 두고 교수 승인을 기다린다. 바로 응시(교수가 미리 보지 않음)에는
    "근거 확인 필요"가 붙은 질문을 내보내지 않고 같은 곳의 인용 없는 문장(`plain`)으로 바꾼다.
    """

    def __init__(
        self,
        *,
        loader: SubmissionLoader,
        ai: AiToolkitProvider,
        repository: SessionRepository,
        ids: IdGenerator,
        clock: Clock,
        rules: AnswerRules,
        plain: PlainQuestionWriter | None = None,
        tokens: TokenGenerator | None = None,
    ) -> None:
        self._plain = plain
        self._tokens = tokens
        self._loader = loader
        self._ai = ai
        self._repository = repository
        self._ids = ids
        self._clock = clock
        self._rules = rules

    def plan_answers(
        self, command: StartSessionCommand
    ) -> tuple[AnswerHandling, DemoScenario | None]:
        """이 명령으로 열릴 세션의 답 처리 방식과 시나리오(접수 응답도 같은 값을 보여 준다)."""
        return plan_answers(command, live_available=self._ai.live_answers_available)

    async def execute(self, command: StartSessionCommand) -> Session:
        if not command.student_name.strip():
            raise InvalidSessionError("학생 이름이 비어 있습니다")
        submission = await self._loader.load(command.source)
        toolkit = self._ai.for_mode(command.mode)
        assignment = command.assignment
        brief = QuestionBrief.of(assignment) if assignment else None
        criteria = assignment.criteria if assignment else ()
        count = len(criteria) or QUESTIONS_PER_SESSION
        drafts = await toolkit.question_generator.generate(submission, count, brief)
        fitted: list[tuple[QuestionDraft, Criterion | None]] = (
            list(fit_to_criteria(drafts, criteria)) if criteria else [(d, None) for d in drafts]
        )
        if not fitted:
            raise EmptySourceError(
                "제출물에서 질문할 만한 내용을 찾지 못했어요. 내용이 보이는 파일로 다시 올려 주세요."
            )
        if len(fitted) < count:
            raise QuestionGenerationError(f"질문을 {count}개 만들지 못했습니다({len(fitted)}개)")
        awaiting_review = (
            assignment is not None
            and assignment.review_mode is ReviewMode.REVIEW
            and not command.preview
        )
        # 교수가 먼저 보는 응시(검수 후 응시·미리 보기)는 표시를 단 채 보여 주고,
        # 바로 응시는 근거가 확인되지 않은 질문을 내보내지 않는다.
        professor_sees_first = awaiting_review or command.preview
        questions: list[Question] = []
        for order, (draft, criterion) in enumerate(fitted[:count], start=1):
            grounded = ground_draft(submission, draft, criterion)
            if not professor_sees_first and self._plain is not None:
                grounded = unflagged_draft(submission, grounded, criterion, self._plain)
            questions.append(
                Question.from_draft(
                    grounded, question_id=self._ids.new_id(), order=order, criterion=criterion
                )
            )
        answers, scenario = self.plan_answers(command)
        session = Session.start(
            session_id=command.session_id or self._ids.new_id(),
            student_name=command.student_name,
            submission=submission,
            questions=questions,
            rules=self._rules,
            mode=command.mode,
            created_at=self._clock.now(),
            exam_mode=command.exam_mode,
            scenario=scenario,
            answers=answers,
            assignment_id=command.assignment.id if command.assignment else None,
            demo_profiles=profiles_for_questions(questions, command.demo_profiles),
            awaiting_review=awaiting_review,
            access_token=command.session_token
            or (self._tokens.new_token() if self._tokens else None),
            preview=command.preview,
        )
        self._repository.add(session)
        logger.info(
            "세션 시작 id=%s source=%s mode=%s answers=%s",
            session.id,
            submission.source.kind,
            command.mode,
            answers,
        )
        return session
