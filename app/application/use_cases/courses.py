"""수업 단위 보기(주차별 추이·눈여겨볼 학생)와 수업 노트(강조한 내용·자주 막힌 곳의 계획).

수업은 과제의 `course`가 글자 그대로 같은 것끼리(앞뒤 공백만 정리) 묶는다. 이름이 빈 과제는 빠진다.
점수·판정은 `grading.score_session`·`effective_verdict`로만 계산하고(교수 판정 우선), 미리 보기와
끝나지 않은 응시는 빼고 센다. 같은 과제에 같은 이름이 둘이면 가장 최근에 끝낸 응시를 쓴다.
세션 저장소의 `list_for_assignment`는 과제마다 한 번만 부른다(세션을 깊은 복사한다).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.application.errors import CourseNotFoundError, NoteNotFoundError
from app.application.ports import (
    AssignmentRepository,
    Clock,
    CourseNotesRepository,
    IdGenerator,
    SessionRepository,
)
from app.application.use_cases.answer_capture import answered_turns
from app.domain.assessment import Verdict, VerdictCounts
from app.domain.assignment import Assignment
from app.domain.course_notes import EmphasisNote, StuckPlan, course_key
from app.domain.course_trends import (
    AssignmentStuck,
    MissingAnswer,
    StudentTrend,
    WatchItem,
    count_said,
    course_stuck,
    watch_list,
)
from app.domain.grading import effective_verdict, score_session
from app.domain.session import Session


@dataclass(frozen=True, slots=True)
class CourseSummary:
    name: str
    assignments: int
    students: int  # 그 수업의 과제에 응시한 서로 다른 이름 수(미리 보기 제외, 응시 중 포함)


@dataclass(frozen=True, slots=True)
class AssignmentTrend:
    assignment: Assignment
    completed: int  # 응시가 끝난 학생 수
    counts: VerdictCounts  # 응시가 끝난 답의 판정(교수 판정 우선)
    mean_percent: float | None  # 만점 대비 % 평균(끝난 응시가 없으면 None)


@dataclass(frozen=True, slots=True)
class EmphasisCheck:
    assignment_id: str
    title: str
    said: int  # 낱말이 하나라도 나온 학생 수
    total: int  # 응시가 끝난 학생 수


@dataclass(frozen=True, slots=True)
class EmphasisView:
    note: EmphasisNote
    checks: tuple[EmphasisCheck, ...]  # 과제 순서(오래된 순)


@dataclass(frozen=True, slots=True)
class StuckView:
    concept: str
    plan: StuckPlan | None
    items: tuple[tuple[str, str, int, int], ...]  # (assignment_id, title, count, total)


@dataclass(frozen=True, slots=True)
class CourseOverview:
    course: str
    assignments: tuple[AssignmentTrend, ...]
    students: tuple[StudentTrend, ...]
    watch: tuple[WatchItem, ...]
    emphasis: tuple[EmphasisView, ...]
    stuck: tuple[StuckView, ...]


@dataclass(frozen=True, slots=True)
class _Finished:
    """과제 하나와, 그 과제에서 응시가 끝난 학생(이름 → 가장 최근에 끝낸 세션)."""

    assignment: Assignment
    by_name: dict[str, Session]


def _finished(assignment: Assignment, sessions: list[Session]) -> _Finished:
    by_name: dict[str, Session] = {}
    for session in sessions:
        if session.preview or session.report is None:
            continue
        name = session.student_name.strip()
        current = by_name.get(name)
        if current is None or _finished_at(session) > _finished_at(current):
            by_name[name] = session
    return _Finished(assignment=assignment, by_name=by_name)


def _finished_at(session: Session) -> float:
    at = session.completed_at or session.created_at
    return at.timestamp()


def transcript_of(session: Session) -> str:
    """평가에 쓰인 답 전체(질문마다 답한 턴의 유효한 시도)."""
    return " ".join(turn.transcript for item in session.questions for turn in answered_turns(item))


def _trend(data: _Finished) -> AssignmentTrend:
    verdicts: list[Verdict] = []
    percents: list[float] = []
    for session in data.by_name.values():
        for item in session.questions:
            verdict, _ = effective_verdict(session, item)
            if verdict is not None:
                verdicts.append(verdict)
        score = score_session(data.assignment, session)
        if score is not None:
            percents.append(score.percent)
    mean = round(sum(percents) / len(percents), 1) if percents else None
    return AssignmentTrend(
        assignment=data.assignment,
        completed=len(data.by_name),
        counts=VerdictCounts.tally(verdicts),
        mean_percent=mean,
    )


def _students(rows: list[_Finished]) -> list[StudentTrend]:
    names = sorted({name for data in rows for name in data.by_name})
    trends: list[StudentTrend] = []
    for name in names:
        percents: list[float | None] = []
        checks = 0
        for data in rows:
            session = data.by_name.get(name)
            score = score_session(data.assignment, session) if session else None
            percents.append(score.percent if score else None)
            report = session.report if session else None
            if report is not None and report.integrity.needs_check:
                checks += 1
        trends.append(StudentTrend(student_name=name, percents=tuple(percents), needs_check=checks))
    return trends


def _emphasis_checks(
    note: EmphasisNote, rows: list[_Finished], transcripts: list[dict[str, str]]
) -> tuple[EmphasisCheck, ...]:
    return tuple(
        EmphasisCheck(
            assignment_id=data.assignment.id,
            title=data.assignment.title,
            said=count_said(texts, note.keywords),
            total=len(data.by_name),
        )
        for data, texts in zip(rows, transcripts, strict=True)
    )


def _missing(data: _Finished) -> AssignmentStuck:
    answers: list[MissingAnswer] = []
    for name, session in data.by_name.items():
        report = session.report
        if report is None:
            continue
        for item in session.questions:
            assessment = report.assessment_for(item.question.id)
            if assessment is None or not assessment.concepts_missing:
                continue
            index = item.question.goal_index
            answers.append(
                MissingAnswer(
                    student_name=name,
                    criterion_index=index if index is not None else -item.question.order,
                    concepts=assessment.concepts_missing,
                )
            )
    return AssignmentStuck(
        assignment_id=data.assignment.id,
        title=data.assignment.title,
        total=len(data.by_name),
        missing=tuple(answers),
    )


class Courses:
    """수업 목록·수업 단위 보기·수업 노트 쓰기(모두 교수용)."""

    def __init__(
        self,
        *,
        assignments: AssignmentRepository,
        sessions: SessionRepository,
        notes: CourseNotesRepository,
        ids: IdGenerator,
        clock: Clock,
    ) -> None:
        self._assignments = assignments
        self._sessions = sessions
        self._notes = notes
        self._ids = ids
        self._clock = clock

    def summaries(self) -> list[CourseSummary]:
        """수업 목록. 최근 과제가 있는 수업이 먼저."""
        groups: dict[str, list[Assignment]] = {}
        for assignment in self._assignments.list_all():
            key = course_key(assignment.course)
            if key:
                groups.setdefault(key, []).append(assignment)
        rows: list[tuple[float, CourseSummary]] = []
        for name, members in groups.items():
            students = {
                session.student_name.strip()
                for assignment in members
                for session in self._sessions.list_for_assignment(assignment.id)
                if not session.preview
            }
            latest = max(a.created_at.timestamp() for a in members)
            rows.append(
                (latest, CourseSummary(name=name, assignments=len(members), students=len(students)))
            )
        rows.sort(key=lambda row: (-row[0], row[1].name))
        return [summary for _, summary in rows]

    def overview(self, course: str) -> CourseOverview:
        key, rows = self._course(course)
        transcripts = [
            {name: transcript_of(s) for name, s in data.by_name.items()} for data in rows
        ]
        notes = self._notes.get(key)
        students = _students(rows)
        stuck = course_stuck([_missing(data) for data in rows])
        return CourseOverview(
            course=key,
            assignments=tuple(_trend(data) for data in rows),
            students=tuple(students),
            watch=tuple(watch_list(students)),
            emphasis=tuple(
                EmphasisView(note=note, checks=_emphasis_checks(note, rows, transcripts))
                for note in notes.emphasis
            ),
            stuck=tuple(
                StuckView(
                    concept=row.concept,
                    plan=notes.plan_for(row.concept),
                    items=tuple((i.assignment_id, i.title, i.count, i.total) for i in row.items),
                )
                for row in stuck
            ),
        )

    def add_emphasis(
        self, course: str, *, text: str, keywords: tuple[str, ...], source: str
    ) -> EmphasisView:
        """강조한 내용을 더하고, 그 낱말이 과제마다 몇 명의 답에 나왔는지 바로 센다."""
        key, rows = self._course(course)
        note = EmphasisNote.create(
            note_id=self._ids.new_id(),
            text=text,
            keywords=keywords,
            source=source,
            created_at=self._clock.now(),
        )
        self._notes.save(self._notes.get(key).with_emphasis(note))
        transcripts = [
            {name: transcript_of(s) for name, s in data.by_name.items()} for data in rows
        ]
        return EmphasisView(note=note, checks=_emphasis_checks(note, rows, transcripts))

    def remove_emphasis(self, course: str, note_id: str) -> None:
        notes = self._notes.get(self._course_key(course))
        if notes.note(note_id) is None:
            raise NoteNotFoundError(f"수업 노트 {note_id}을(를) 찾을 수 없습니다")
        self._notes.save(notes.without_emphasis(note_id))

    def set_stuck_plan(self, course: str, concept: str, plan: StuckPlan | None) -> None:
        notes = self._notes.get(self._course_key(course))
        self._notes.save(notes.with_plan(concept, plan))

    def _course_key(self, course: str) -> str:
        key = course_key(course)
        if not key or not any(course_key(a.course) == key for a in self._assignments.list_all()):
            raise CourseNotFoundError(f"수업 '{key}'에 낸 과제가 없습니다")
        return key

    def _course(self, course: str) -> tuple[str, list[_Finished]]:
        key = self._course_key(course)
        members = sorted(
            (a for a in self._assignments.list_all() if course_key(a.course) == key),
            key=lambda a: (a.created_at, a.id),
        )
        rows = [_finished(a, self._sessions.list_for_assignment(a.id)) for a in members]
        return key, rows
