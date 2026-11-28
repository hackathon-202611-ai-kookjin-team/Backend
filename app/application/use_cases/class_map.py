"""반 전체 이해도 지도: 과제의 "확인하고 싶은 것"마다 몇 명이 설명했고 몇 명이 못 했는지,
그리고 학생들의 쪽 그림 위 어디였는지.

판정은 교수 판정이 있으면 그것, 없으면 AI 제안. 아직 끝나지 않은 세션의 질문은 `pending`(None).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import AssignmentRepository, SessionRepository
from app.domain.assessment import Verdict
from app.domain.assignment import Assignment
from app.domain.grading import effective_verdict
from app.domain.session import QuestionProgress, Session


@dataclass(frozen=True, slots=True)
class MapEntry:
    session: Session
    item: QuestionProgress
    verdict: Verdict | None  # None = 아직(pending)
    by_professor: bool


@dataclass(frozen=True, slots=True)
class GoalRow:
    index: int
    text: str
    entries: tuple[MapEntry, ...]

    def count(self, verdict: Verdict | None) -> int:
        return sum(1 for e in self.entries if e.verdict is verdict)


@dataclass(frozen=True, slots=True)
class StudentRow:
    session: Session
    entries: tuple[MapEntry, ...]  # 질문 순서대로(goal이 없는 질문도 포함)

    @property
    def needs_check(self) -> bool:
        report = self.session.report
        return report is not None and report.integrity.needs_check


@dataclass(frozen=True, slots=True)
class ClassMap:
    assignment: Assignment
    goals: tuple[GoalRow, ...]
    students: tuple[StudentRow, ...]


def judged(session: Session, item: QuestionProgress) -> MapEntry:
    verdict, by_professor = effective_verdict(session, item)
    return MapEntry(session, item, verdict, by_professor=by_professor)


class GetClassMap:
    def __init__(self, *, assignments: AssignmentRepository, sessions: SessionRepository) -> None:
        self._assignments = assignments
        self._sessions = sessions

    def execute(self, assignment_id: str) -> ClassMap:
        assignment = self._assignments.get(assignment_id)
        sessions = sorted(
            (s for s in self._sessions.list_for_assignment(assignment_id) if not s.preview),
            key=lambda s: s.created_at,
        )
        students = tuple(
            StudentRow(session=s, entries=tuple(judged(s, item) for item in s.questions))
            for s in sessions
        )
        goals = tuple(
            GoalRow(
                index=index,
                text=text,
                entries=tuple(
                    entry
                    for row in students
                    for entry in row.entries
                    if entry.item.question.goal_index == index
                ),
            )
            for index, text in enumerate(assignment.goals)
        )
        return ClassMap(assignment=assignment, goals=goals, students=students)
