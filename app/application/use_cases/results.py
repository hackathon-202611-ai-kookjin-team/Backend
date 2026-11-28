"""학생에게 결과 보내기: 공개 설정 바꾸기(교수), 학생이 자기 결과·녹음 보기(세션 토큰).

학생에게 나가는 것은 교수가 판단한 것뿐이다. 여기서는 "볼 수 있나"(상태)와 점수·등수를 정하고,
무엇을 내보낼지는 API 계층이 허용 목록으로 만든다.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.application.errors import (
    AssignmentNotFoundError,
    AudioNotFoundError,
    ResultNotAvailableError,
)
from app.application.ports import (
    AssignmentRepository,
    AudioClip,
    Clock,
    ProfileStore,
    SessionRepository,
)
from app.application.use_cases.get_answer_audio import GetAnswerAudio, GetAnswerAudioQuery
from app.domain.assignment import Assignment
from app.domain.errors import TurnNotFoundError
from app.domain.grading import competition_ranks, score_session
from app.domain.results import judged_completely
from app.domain.session import Session


@dataclass(frozen=True, slots=True)
class UpdateResultsCommand:
    assignment_id: str
    released: bool | None = None  # None이면 그대로
    show_comment: bool | None = None
    show_answers: bool | None = None
    show_review_points: bool | None = None
    show_score: bool | None = None


class UpdateResults:
    """과제의 결과 공개 설정을 바꾼다. 닫으면 학생 결과는 바로 `not_released`로 돌아간다."""

    def __init__(self, *, assignments: AssignmentRepository, clock: Clock) -> None:
        self._assignments = assignments
        self._clock = clock

    def execute(self, command: UpdateResultsCommand) -> Assignment:
        current = self._assignments.get(command.assignment_id)
        settings = current.results.changed(
            now=self._clock.now(),
            released=command.released,
            show_comment=command.show_comment,
            show_answers=command.show_answers,
            show_review_points=command.show_review_points,
            show_score=command.show_score,
        )
        revised = current.with_results(settings)
        self._assignments.save(revised)
        return revised


class ResultStatus(StrEnum):
    NOT_RELEASED = "not_released"  # 과제 없음·공개 전·응시가 끝나지 않음(미리 보기 포함)
    WAITING = "waiting"  # 공개됐지만 이 학생의 판단이 아직 다 끝나지 않음
    READY = "ready"


@dataclass(frozen=True, slots=True)
class ResultRank:
    value: float
    max: int
    rank: int
    total: int  # 응시가 끝난 전체 학생 수(미리 보기 제외)


@dataclass(frozen=True, slots=True)
class StudentResult:
    """`status`가 READY일 때만 나머지 칸이 찬다."""

    status: ResultStatus
    session: Session | None = None
    assignment: Assignment | None = None
    professor_name: str = ""
    score: ResultRank | None = None  # 과제가 점수 보이기를 켰을 때만


class GetStudentResult:
    def __init__(
        self,
        *,
        sessions: SessionRepository,
        assignments: AssignmentRepository,
        profile: ProfileStore,
    ) -> None:
        self._sessions = sessions
        self._assignments = assignments
        self._profile = profile

    def status_of(self, session: Session) -> tuple[ResultStatus, Assignment | None]:
        if session.assignment_id is None or session.preview or session.report is None:
            return ResultStatus.NOT_RELEASED, None
        try:
            assignment = self._assignments.get(session.assignment_id)
        except AssignmentNotFoundError:
            return ResultStatus.NOT_RELEASED, None
        if not assignment.results.released:
            return ResultStatus.NOT_RELEASED, assignment
        if not judged_completely(session):
            return ResultStatus.WAITING, assignment
        return ResultStatus.READY, assignment

    def execute(self, session_id: str) -> StudentResult:
        session = self._sessions.get(session_id)
        status, assignment = self.status_of(session)
        if status is not ResultStatus.READY or assignment is None:
            return StudentResult(status=status)
        profile = self._profile.get()
        return StudentResult(
            status=status,
            session=session,
            assignment=assignment,
            professor_name=profile.professor_name if profile else "",
            score=self._rank(assignment, session) if assignment.results.show_score else None,
        )

    def _rank(self, assignment: Assignment, session: Session) -> ResultRank | None:
        mine = score_session(assignment, session)
        if mine is None:
            return None
        # 등수는 응시가 끝난 전체 학생(교수 판단이 다 끝났는지와 상관없이) 기준
        others = [
            s
            for s in self._sessions.list_for_assignment(assignment.id)
            if s.id != session.id and not s.preview and s.report is not None
        ]
        values = [mine.value]
        for other in others:
            scored = score_session(assignment, other)
            if scored is not None:
                values.append(scored.value)
        return ResultRank(
            value=mine.value,
            max=mine.max,
            rank=competition_ranks(values)[0],
            total=len(values),
        )


class GetResultAudio:
    """학생이 자기 녹음을 듣는다: 공개 + ready + 답 보이기일 때만, 그 턴의 평가에 쓰인 시도."""

    def __init__(self, *, results: GetStudentResult, audio: GetAnswerAudio) -> None:
        self._results = results
        self._audio = audio

    def execute(self, session_id: str, turn_id: str) -> AudioClip:
        result = self._results.execute(session_id)
        if (
            result.status is not ResultStatus.READY
            or result.session is None
            or result.assignment is None
            or not result.assignment.results.show_answers
        ):
            raise ResultNotAvailableError("아직 볼 수 있는 결과가 아니에요")
        question_id = next(
            (
                item.question.id
                for item in result.session.questions
                if any(t.id == turn_id for t in item.turns)
            ),
            None,
        )
        if question_id is None:
            raise ResultNotAvailableError("결과에 없는 녹음이에요")
        try:
            return self._audio.execute(
                GetAnswerAudioQuery(session_id=session_id, question_id=question_id, turn_id=turn_id)
            )
        except (AudioNotFoundError, TurnNotFoundError) as exc:
            raise ResultNotAvailableError("저장된 녹음이 없어요") from exc
