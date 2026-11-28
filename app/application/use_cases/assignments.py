"""과제: 만들기·고치기·조회·목록(반 통계)·제출(응시 시작)·미리 보기·검수·초안."""

from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import (
    AiToolkitProvider,
    AssignmentRepository,
    Clock,
    IdGenerator,
    SessionRepository,
    SourceRequest,
)
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.domain.assignment import Assignment
from app.domain.demo_script import DemoProfile
from app.domain.errors import InvalidAssignmentError
from app.domain.exam import ExamMode
from app.domain.grading import GradingSettings
from app.domain.question import Question
from app.domain.recording import RecordingSettings
from app.domain.results import ready_count
from app.domain.rubric import Criterion, ReviewMode, distribute_weights
from app.domain.session import DemoScenario, Session, SessionMode, SessionStatus


@dataclass(frozen=True, slots=True)
class AssignmentStats:
    """반 통계. `reviewed`는 교수가 한 질문이라도 판정한 학생, `needs_check`는 대면 확인 권장."""

    students: int
    completed: int
    reviewed: int
    needs_check: int
    awaiting_review: int = 0
    ready: int = 0  # 결과를 공개하면 바로 볼 수 있는 학생(응시 끝 + 모든 질문에 교수 판정)

    @classmethod
    def of(cls, sessions: list[Session]) -> AssignmentStats:
        sessions = [s for s in sessions if not s.preview]
        return cls(
            students=len(sessions),
            completed=sum(1 for s in sessions if s.status is SessionStatus.COMPLETED),
            reviewed=sum(1 for s in sessions if s.reviewed_count > 0),
            needs_check=sum(
                1 for s in sessions if s.report is not None and s.report.integrity.needs_check
            ),
            awaiting_review=sum(1 for s in sessions if s.is_awaiting_review),
            ready=ready_count(sessions),
        )


@dataclass(frozen=True, slots=True)
class AssignmentView:
    assignment: Assignment
    stats: AssignmentStats


@dataclass(frozen=True, slots=True)
class CreateAssignmentCommand:
    course: str
    title: str
    instructions: str
    goals: tuple[str, ...] = ()
    exam_mode: ExamMode = ExamMode.VOICE_ONLY
    mode: SessionMode = SessionMode.LIVE
    sample_id: str | None = None
    criteria: tuple[Criterion, ...] = ()  # 있으면 goals 대신 이것
    review_mode: ReviewMode = ReviewMode.AUTO
    recording: RecordingSettings | None = None  # 비우면 근거 사진 몇 장(기본)


class CreateAssignment:
    def __init__(
        self, *, assignments: AssignmentRepository, ids: IdGenerator, clock: Clock
    ) -> None:
        self._assignments = assignments
        self._ids = ids
        self._clock = clock

    def execute(self, command: CreateAssignmentCommand) -> Assignment:
        assignment = Assignment.create(
            assignment_id=self._ids.new_id(),
            course=command.course,
            title=command.title,
            instructions=command.instructions,
            goals=command.goals,
            criteria=command.criteria,
            exam_mode=command.exam_mode,
            mode=command.mode,
            created_at=self._clock.now(),
            sample_id=command.sample_id,
            review_mode=command.review_mode,
            recording=command.recording,
        )
        self._assignments.add(assignment)
        return assignment


@dataclass(frozen=True, slots=True)
class UpdateAssignmentCommand:
    assignment_id: str
    course: str
    title: str
    instructions: str
    criteria: tuple[Criterion, ...]
    exam_mode: ExamMode
    review_mode: ReviewMode
    recording: RecordingSettings | None = None  # 비우면 지금 설정 그대로


class UpdateAssignment:
    """과제를 고친다. 이미 만든 세션은 그대로(질문이 기준 사본을 들고 있다), 새 세션부터 적용."""

    def __init__(self, *, assignments: AssignmentRepository) -> None:
        self._assignments = assignments

    def execute(self, command: UpdateAssignmentCommand) -> Assignment:
        current = self._assignments.get(command.assignment_id)
        revised = current.revised(
            course=command.course,
            title=command.title,
            instructions=command.instructions,
            criteria=command.criteria,
            exam_mode=command.exam_mode,
            review_mode=command.review_mode,
            recording=command.recording,
        )
        self._assignments.save(revised)
        return revised


@dataclass(frozen=True, slots=True)
class UpdateGradingCommand:
    assignment_id: str
    settings: GradingSettings


class UpdateGrading:
    """과제의 채점 설정(부분 이해 비율·등급 경계)만 바꾼다. 점수는 조회할 때마다 다시 계산된다."""

    def __init__(self, *, assignments: AssignmentRepository) -> None:
        self._assignments = assignments

    def current(self, assignment_id: str) -> GradingSettings:
        return self._assignments.get(assignment_id).grading

    def execute(self, command: UpdateGradingCommand) -> Assignment:
        revised = self._assignments.get(command.assignment_id).with_grading(command.settings)
        self._assignments.save(revised)
        return revised


class GetAssignment:
    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def assignment(self, assignment_id: str) -> Assignment:
        """과제만(통계 없이). 세션 응답을 만들 때처럼 자주 부르는 곳은 이것을 쓴다 — 세션을 읽지 않는다."""
        return self._assignments.get(assignment_id)

    def execute(self, assignment_id: str) -> AssignmentView:
        assignment = self._assignments.get(assignment_id)
        mine = self._sessions.list_for_assignment(assignment_id)
        return AssignmentView(assignment=assignment, stats=AssignmentStats.of(mine))


class ListAssignments:
    """최신 과제가 먼저 온다."""

    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self) -> list[AssignmentView]:
        by_assignment: dict[str, list[Session]] = {}
        for session in self._sessions.list_all():
            if session.assignment_id is not None and not session.preview:
                by_assignment.setdefault(session.assignment_id, []).append(session)
        views = [
            AssignmentView(assignment=a, stats=AssignmentStats.of(by_assignment.get(a.id, [])))
            for a in self._assignments.list_all()
        ]
        return sorted(views, key=lambda v: v.assignment.created_at, reverse=True)


@dataclass(frozen=True, slots=True)
class SubmitToAssignmentCommand:
    assignment_id: str
    student_name: str
    source: SourceRequest
    scenario: DemoScenario | None = None
    demo_profiles: tuple[DemoProfile, ...] = ()  # 내부용(시드)
    exam_mode: ExamMode | None = None  # 내부용(시드): 비우면 과제의 시험 방식
    # 내부용(시드): 대본 속 학생을 재생한다 — 서버에 실제 AI가 있어도 답을 대본으로 다룬다.
    simulated: bool = False


class SubmitToAssignment:
    """학생이 과제 링크에서 이름을 적고 파일을 올리면 세션을 연다(과제 안내문·goals로 질문)."""

    def __init__(self, *, assignments: AssignmentRepository, start: StartSession) -> None:
        self._assignments = assignments
        self._start = start

    def start_command(self, command: SubmitToAssignmentCommand) -> StartSessionCommand:
        """과제에 낸 제출을 세션 시작 명령으로(시험 방식·AI 모드는 과제를 따른다)."""
        assignment = self._assignments.get(command.assignment_id)
        return StartSessionCommand(
            student_name=command.student_name,
            source=command.source,
            mode=assignment.mode,
            scenario=command.scenario if assignment.mode is SessionMode.DEMO else None,
            exam_mode=command.exam_mode or assignment.exam_mode,
            assignment=assignment,
            demo_profiles=command.demo_profiles,
            # 과제에 응시한 사람의 답은 실제로 다룬다(demo 과제라도 — 질문만 대본에서 온다)
            live_answers=not command.simulated,
        )

    async def execute(self, command: SubmitToAssignmentCommand) -> Session:
        return await self._start.execute(self.start_command(command))


class DraftGoals:
    """안내문 → "확인하고 싶은 것" 초안 2~4개. 모드에 맞는 초안기를 쓴다."""

    def __init__(self, *, ai: AiToolkitProvider) -> None:
        self._ai = ai

    async def execute(self, instructions: str, mode: SessionMode = SessionMode.LIVE) -> list[str]:
        if not instructions.strip():
            raise InvalidAssignmentError("과제 안내문이 비어 있어요.")
        drafter = self._ai.for_mode(mode).goal_drafter
        if drafter is None:
            raise RuntimeError("goal 초안기가 조립되지 않았습니다")
        return await drafter.draft(instructions)


class DraftRubric:
    """안내문(·교수 루브릭 글) → 기준·수준 문장·출제 틀 초안. 모드에 맞는 초안기를 쓴다."""

    def __init__(self, *, ai: AiToolkitProvider) -> None:
        self._ai = ai

    async def execute(
        self,
        instructions: str,
        rubric_text: str | None = None,
        mode: SessionMode = SessionMode.LIVE,
    ) -> list[Criterion]:
        if not instructions.strip() and not (rubric_text or "").strip():
            raise InvalidAssignmentError("과제 안내문이 비어 있어요.")
        drafter = self._ai.for_mode(mode).rubric_drafter
        if drafter is None:
            raise RuntimeError("루브릭 초안기가 조립되지 않았습니다")
        text = (rubric_text or "").strip() or None
        criteria = await drafter.draft(instructions, text)
        # 초안의 배점은 늘 고르게 나눈다(초안기가 무엇을 적었든 교수가 정한다)
        return list(
            distribute_weights(
                tuple(
                    Criterion(index=i, title=c.title, levels=c.levels, blueprint=c.blueprint)
                    for i, c in enumerate(criteria)
                )
            )
        )


PREVIEW_STUDENT_NAME = "미리 보기"


class CreatePreview:
    """교수가 견본 파일로 질문이 어떻게 나오는지 본다(목록·지도·통계에서 빠지는 세션)."""

    def __init__(self, *, assignments: AssignmentRepository, start: StartSession) -> None:
        self._assignments = assignments
        self._start = start

    async def execute(self, assignment_id: str, source: SourceRequest) -> Session:
        assignment = self._assignments.get(assignment_id)
        return await self._start.execute(
            StartSessionCommand(
                student_name=PREVIEW_STUDENT_NAME,
                source=source,
                mode=assignment.mode,
                exam_mode=assignment.exam_mode,
                assignment=assignment,
                preview=True,
                live_answers=True,  # 교수가 미리 응시해 볼 때도 자기 말이 그대로 받아쓰인다
            )
        )


@dataclass(frozen=True, slots=True)
class ReviewItem:
    session: Session
    question: Question

    @property
    def flagged(self) -> bool:
        return bool(self.question.flags)


@dataclass(frozen=True, slots=True)
class ReviewGroup:
    criterion: Criterion
    items: tuple[ReviewItem, ...]


@dataclass(frozen=True, slots=True)
class ReviewQueue:
    assignment_id: str
    waiting: int
    groups: tuple[ReviewGroup, ...]


class GetReviewQueue:
    """검수 대기 세션의 질문을 기준별로 묶는다. 표시(flags)가 있는 항목이 앞에 온다."""

    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self, assignment_id: str) -> ReviewQueue:
        assignment = self._assignments.get(assignment_id)
        waiting = sorted(
            (
                s
                for s in self._sessions.list_for_assignment(assignment_id)
                if s.is_awaiting_review and not s.preview
            ),
            key=lambda s: s.created_at,
        )
        groups: list[ReviewGroup] = []
        for criterion in assignment.criteria:
            items = [
                ReviewItem(session=s, question=p.question)
                for s in waiting
                for p in s.questions
                if p.question.goal_index == criterion.index
            ]
            items.sort(key=lambda item: not item.flagged)  # 안정 정렬: 그 안에서는 응시 순서
            groups.append(ReviewGroup(criterion=criterion, items=tuple(items)))
        return ReviewQueue(assignment_id=assignment_id, waiting=len(waiting), groups=tuple(groups))


class ApproveReview:
    """검수 대기 세션을 연다. `session_ids`가 비면 그 과제의 검수 대기 전부. 연 수를 돌려준다."""

    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self, assignment_id: str, session_ids: tuple[str, ...] | None = None) -> int:
        self._assignments.get(assignment_id)
        wanted = set(session_ids) if session_ids else None
        opened = 0
        for session in self._sessions.list_for_assignment(assignment_id):
            if not session.is_awaiting_review:
                continue
            if wanted is not None and session.id not in wanted:
                continue
            session.open_for_answers()
            self._sessions.save(session)
            opened += 1
        return opened
