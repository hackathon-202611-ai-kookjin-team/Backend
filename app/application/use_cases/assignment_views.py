"""과제 하나를 한 번에 보는 조회와 묶음 판단: 성적표 · 한눈에 · 기준별 답 · 여러 답 판단.

점수·등수·등급은 `app.domain.grading`의 함수로만 계산한다(교수 판정, 없으면 AI 제안 × 교수가 정한
배점). AI는 채점하지 않고, 서버는 교수가 보낸 판정만 저장한다. 미리 보기 세션은 모든 집계에서 빠지고,
끝나지 않은 응시(리포트 없음)는 점수·판정 집계에서 빠진다. 세션은 과제당 한 번만 읽는다.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from app.application.errors import CriterionNotFoundError, SessionNotFoundError
from app.application.ports import AssignmentRepository, SessionRepository
from app.application.use_cases.assignments import AssignmentStats
from app.domain.assessment import QuestionAssessment, Verdict, VerdictCounts
from app.domain.assignment import Assignment
from app.domain.attention import LOOK_ORDER, LookCode, StuckConcept, look_for, stuck_concepts
from app.domain.errors import InvalidJudgmentError, QuestionNotFoundError
from app.domain.grading import (
    AnswerScore,
    SessionScore,
    competition_ranks,
    effective_verdict,
    grade_for,
    score_session,
)
from app.domain.integrity import SignalCode
from app.domain.rubric import Criterion
from app.domain.session import (
    JUDGMENT_ADJUSTS,
    JUDGMENT_COMMENT_MAX_CHARS,
    QuestionProgress,
    Session,
    SessionStatus,
)

GRADES = ("A", "B", "C")
MAX_JUDGMENT_ITEMS = 200
# 판정이 낮은 것부터(가장 약했던 답 고르기)·높은 것부터(기준별 답 순서)
_WEAKEST_FIRST = {Verdict.NOT_EXPLAINED: 0, Verdict.PARTIAL: 1, Verdict.UNDERSTOOD: 2}
_STRONGEST_FIRST = {Verdict.UNDERSTOOD: 0, Verdict.PARTIAL: 1, Verdict.NOT_EXPLAINED: 2}


# ── 성적표 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class StudentScore:
    session: Session
    score: SessionScore
    rank: int
    grade: str

    @property
    def needs_check(self) -> bool:
        return needs_check(self.session)


@dataclass(frozen=True, slots=True)
class GradeSummary:
    count: int
    mean: float | None
    median: float | None
    grades: dict[str, int]
    final: int  # 교수 판단이 다 끝난 학생 수


@dataclass(frozen=True, slots=True)
class Gradebook:
    assignment: Assignment
    summary: GradeSummary
    students: tuple[StudentScore, ...]  # 등수 → 이름 순


def needs_check(session: Session) -> bool:
    return session.report is not None and session.report.integrity.needs_check


def counted_sessions(sessions: list[Session]) -> list[Session]:
    """미리 보기를 뺀 응시(응시 순서)."""
    return sorted((s for s in sessions if not s.preview), key=lambda s: s.created_at)


def gradebook(assignment: Assignment, sessions: list[Session]) -> Gradebook:
    scored = [
        (session, score)
        for session in counted_sessions(sessions)
        if (score := score_session(assignment, session)) is not None
    ]
    ranks = competition_ranks([score.value for _, score in scored])
    rows = sorted(
        (
            StudentScore(
                session=session,
                score=score,
                rank=rank,
                grade=grade_for(score.percent, assignment.grading),
            )
            for (session, score), rank in zip(scored, ranks, strict=True)
        ),
        key=lambda row: (row.rank, row.session.student_name),
    )
    values = [row.score.value for row in rows]
    summary = GradeSummary(
        count=len(rows),
        mean=round(statistics.fmean(values), 1) if values else None,
        median=round(statistics.median(values), 1) if values else None,
        grades={g: sum(1 for row in rows if row.grade == g) for g in GRADES},
        final=sum(1 for row in rows if row.score.final),
    )
    return Gradebook(assignment=assignment, summary=summary, students=tuple(rows))


def criterion_points(score: SessionScore, index: int) -> float:
    """그 기준의 점수(질문이 여럿이면 평균 — `score_session`과 같은 셈). 질문이 없으면 0."""
    points = [a.points for a in score.answers if a.criterion_index == index]
    return round(sum(points) / len(points), 1) if points else 0.0


class GetGrades:
    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self, assignment_id: str) -> Gradebook:
        assignment = self._assignments.get(assignment_id)
        return gradebook(assignment, self._sessions.list_for_assignment(assignment_id))


# ── 한눈에 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class LookedAnswer:
    answer: AnswerScore
    look: LookCode | None


@dataclass(frozen=True, slots=True)
class SaidLine:
    """그 학생의 가장 약했던 답 한 줄(평가 요약 그대로, 인용은 전사본에서 따온 첫 구절)."""

    criterion_index: int
    question_id: str
    verdict: Verdict
    summary: str
    quote: str | None


@dataclass(frozen=True, slots=True)
class OverviewStudent:
    session: Session
    scored: StudentScore | None  # 끝나지 않은 응시는 None
    answers: tuple[LookedAnswer, ...]
    said: SaidLine | None

    @property
    def needs_check(self) -> bool:
        return needs_check(self.session)


@dataclass(frozen=True, slots=True)
class CriterionOverview:
    criterion: Criterion
    asked: int  # 끝난 응시에서 이 기준을 겨냥한 답 수
    judged: int  # 그 가운데 교수 판정이 있는 답
    counts: VerdictCounts  # 교수 판정, 없으면 AI 제안
    follow_up_drop: int
    stuck: tuple[StuckConcept, ...]


@dataclass(frozen=True, slots=True)
class Attention:
    answers: int
    look: int
    reasons: tuple[tuple[LookCode, int], ...]  # 0개인 이유는 뺀다
    first: tuple[str, str] | None  # (session_id, question_id)


@dataclass(frozen=True, slots=True)
class OverviewCounts:
    stats: AssignmentStats
    in_progress: int


@dataclass(frozen=True, slots=True)
class Overview:
    assignment: Assignment
    counts: OverviewCounts
    summary: GradeSummary
    attention: Attention
    criteria: tuple[CriterionOverview, ...]
    students: tuple[OverviewStudent, ...]


def _said(session: Session, score: SessionScore) -> SaidLine | None:
    """판정이 낮은 것 → 배점이 큰 것 → 앞 기준 순으로 하나."""
    if not score.answers or session.report is None:
        return None
    weakest = min(
        score.answers,
        key=lambda a: (_WEAKEST_FIRST[a.verdict], -a.weight, a.criterion_index),
    )
    assessment = session.report.assessment_for(weakest.question_id)
    if assessment is None:
        return None
    return SaidLine(
        criterion_index=weakest.criterion_index,
        question_id=weakest.question_id,
        verdict=weakest.verdict,
        summary=assessment.summary,
        quote=assessment.evidence_quotes[0] if assessment.evidence_quotes else None,
    )


def _criterion_overview(
    criterion: Criterion, answers: list[tuple[Session, AnswerScore]]
) -> CriterionOverview:
    mine = [(s, a) for s, a in answers if a.criterion_index == criterion.index]
    missing: list[tuple[str, tuple[str, ...]]] = []
    drops = 0
    for session, answer in mine:
        assert session.report is not None
        assessment = session.report.assessment_for(answer.question_id)
        if assessment is not None:
            missing.append((session.id, assessment.concepts_missing))
        signals = session.report.integrity.for_question(answer.question_id)
        if any(signal.code is SignalCode.FOLLOWUP_DROP for signal in signals):
            drops += 1
    return CriterionOverview(
        criterion=criterion,
        asked=len(mine),
        judged=sum(1 for _, a in mine if a.by_professor),
        counts=VerdictCounts.tally(a.verdict for _, a in mine),
        follow_up_drop=drops,
        stuck=stuck_concepts(missing),
    )


def overview(assignment: Assignment, sessions: list[Session]) -> Overview:
    book = gradebook(assignment, sessions)
    counted = counted_sessions(sessions)
    finished: list[OverviewStudent] = []
    for row in book.students:
        items = {item.question.id: item for item in row.session.questions}
        finished.append(
            OverviewStudent(
                session=row.session,
                scored=row,
                answers=tuple(
                    LookedAnswer(answer=a, look=look_for(row.session, items[a.question_id]))
                    for a in row.score.answers
                ),
                said=_said(row.session, row.score),
            )
        )
    waiting = [
        OverviewStudent(session=s, scored=None, answers=(), said=None)
        for s in counted
        if s.report is None
    ]
    looked = [(student, a) for student in finished for a in student.answers]
    flagged = [(student, a) for student, a in looked if a.look is not None]
    first = flagged[0] if flagged else None
    attention = Attention(
        answers=len(looked),
        look=len(flagged),
        reasons=tuple(
            (code, count)
            for code in LOOK_ORDER
            if (count := sum(1 for _, a in flagged if a.look is code))
        ),
        first=(first[0].session.id, first[1].answer.question_id) if first else None,
    )
    pairs = [(student.session, a.answer) for student, a in looked]
    stats = AssignmentStats.of(counted)
    return Overview(
        assignment=assignment,
        counts=OverviewCounts(
            stats=stats,
            in_progress=sum(1 for s in counted if s.status is SessionStatus.IN_PROGRESS),
        ),
        summary=book.summary,
        attention=attention,
        criteria=tuple(_criterion_overview(c, pairs) for c in assignment.criteria),
        students=(*finished, *waiting),
    )


class GetOverview:
    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self, assignment_id: str) -> Overview:
        assignment = self._assignments.get(assignment_id)
        return overview(assignment, self._sessions.list_for_assignment(assignment_id))


# ── 기준별 답 ───────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CriterionAnswer:
    session: Session
    item: QuestionProgress
    verdict: Verdict
    by_professor: bool
    adjust: int
    assessment: QuestionAssessment
    look: LookCode | None

    @property
    def needs_check(self) -> bool:
        return needs_check(self.session)


@dataclass(frozen=True, slots=True)
class CriterionAnswers:
    assignment: Assignment
    criterion: Criterion
    counts: VerdictCounts
    judged: int
    answers: tuple[CriterionAnswer, ...]  # 판정(이해함 → 설명 못함) → adjust 큰 것 → 이름


def criterion_answers(
    assignment: Assignment, criterion: Criterion, sessions: list[Session]
) -> CriterionAnswers:
    rows: list[CriterionAnswer] = []
    for session in counted_sessions(sessions):
        if session.report is None:
            continue
        for item in session.questions:
            if item.question.goal_index != criterion.index:
                continue
            assessment = session.report.assessment_for(item.question.id)
            verdict, by_professor = effective_verdict(session, item)
            if assessment is None or verdict is None:
                continue
            rows.append(
                CriterionAnswer(
                    session=session,
                    item=item,
                    verdict=verdict,
                    by_professor=by_professor,
                    adjust=item.professor_adjust if by_professor else 0,
                    assessment=assessment,
                    look=look_for(session, item),
                )
            )
    rows.sort(key=lambda r: (_STRONGEST_FIRST[r.verdict], -r.adjust, r.session.student_name))
    return CriterionAnswers(
        assignment=assignment,
        criterion=criterion,
        counts=VerdictCounts.tally(r.verdict for r in rows),
        judged=sum(1 for r in rows if r.by_professor),
        answers=tuple(rows),
    )


class GetCriterionAnswers:
    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self, assignment_id: str, index: int) -> CriterionAnswers:
        assignment = self._assignments.get(assignment_id)
        criterion = assignment.criterion(index)
        if criterion is None:
            raise CriterionNotFoundError(f"과제 {assignment_id}에 기준 {index}이(가) 없습니다")
        return criterion_answers(
            assignment, criterion, self._sessions.list_for_assignment(assignment_id)
        )


# ── 여러 답 판단 ─────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class JudgmentItem:
    session_id: str
    question_id: str
    verdict: Verdict | None  # None이면 판정·조정·한마디를 지운다
    adjust: int | None = None
    comment: str | None = None


@dataclass(frozen=True, slots=True)
class SkippedJudgment:
    session_id: str
    question_id: str
    reason: str  # SESSION_NOT_FOUND | NOT_IN_ASSIGNMENT | REPORT_NOT_READY | QUESTION_NOT_FOUND


@dataclass(frozen=True, slots=True)
class JudgmentsResult:
    updated: int
    skipped: tuple[SkippedJudgment, ...]


def _check_item(item: JudgmentItem) -> None:
    """하나라도 틀리면 아무것도 저장하지 않는다(`Session.record_judgment`와 같은 규칙)."""
    if item.adjust is not None and item.adjust not in JUDGMENT_ADJUSTS:
        raise InvalidJudgmentError("세부 조정은 -1, 0, 1 중 하나예요.")
    if item.comment is not None and len(item.comment.strip()) > JUDGMENT_COMMENT_MAX_CHARS:
        raise InvalidJudgmentError(f"한마디는 {JUDGMENT_COMMENT_MAX_CHARS}자 이내로 써 주세요.")


class RecordJudgments:
    """교수가 화면에서 확인하고 보낸 판정만 저장한다(AI 제안을 서버가 알아서 확정하지 않는다).

    이 과제의 응시가 아니거나, 끝나지 않았거나, 없는 질문은 건너뛰고 이유를 돌려준다.
    같은 세션의 항목은 세션을 한 번 읽고 한 번 저장한다."""

    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self, assignment_id: str, items: list[JudgmentItem]) -> JudgmentsResult:
        self._assignments.get(assignment_id)
        if len(items) > MAX_JUDGMENT_ITEMS:
            raise InvalidJudgmentError(f"한 번에 {MAX_JUDGMENT_ITEMS}개까지 판단할 수 있어요.")
        for item in items:
            _check_item(item)
        by_session: dict[str, list[JudgmentItem]] = {}
        for item in items:
            by_session.setdefault(item.session_id, []).append(item)
        updated = 0
        skipped: list[SkippedJudgment] = []
        for session_id, group in by_session.items():
            session, reason = self._load(assignment_id, session_id)
            if session is None:
                skipped.extend(SkippedJudgment(i.session_id, i.question_id, reason) for i in group)
                continue
            changed = 0
            for item in group:
                try:
                    session.record_judgment(
                        item.question_id, item.verdict, item.adjust, item.comment
                    )
                except QuestionNotFoundError:
                    skipped.append(
                        SkippedJudgment(item.session_id, item.question_id, "QUESTION_NOT_FOUND")
                    )
                    continue
                changed += 1
            if changed:
                self._sessions.save(session)
                updated += changed
        return JudgmentsResult(updated=updated, skipped=tuple(skipped))

    def _load(self, assignment_id: str, session_id: str) -> tuple[Session | None, str]:
        try:
            session = self._sessions.get(session_id)
        except SessionNotFoundError:
            return None, "SESSION_NOT_FOUND"
        if session.assignment_id != assignment_id or session.preview:
            return None, "NOT_IN_ASSIGNMENT"
        if session.report is None:
            return None, "REPORT_NOT_READY"
        return session, ""


# ── 조립 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class AssignmentViews:
    """컨테이너에 한 칸으로 싣는 묶음."""

    grades: GetGrades
    overview: GetOverview
    criterion_answers: GetCriterionAnswers
    record_judgments: RecordJudgments

    @classmethod
    def build(
        cls, *, assignments: AssignmentRepository, sessions: SessionRepository
    ) -> AssignmentViews:
        return cls(
            grades=GetGrades(assignments=assignments, sessions=sessions),
            overview=GetOverview(assignments=assignments, sessions=sessions),
            criterion_answers=GetCriterionAnswers(assignments=assignments, sessions=sessions),
            record_judgments=RecordJudgments(assignments=assignments, sessions=sessions),
        )
