"""점수 계산: 교수 판정(없으면 AI 제안) × 교수가 정한 배점.

AI는 채점하지 않는다. 여기 있는 것은 교수가 정한 배점·부분 이해 비율·등급 경계로 서버가 하는
산술뿐이다. 점수는 늘 **과제의 현재 기준**(`assignment.criterion(goal_index)`)의 배점으로 계산하므로,
교수가 배점을 고치면 모든 학생의 점수가 따라 바뀐다. I/O 없는 순수 함수만 둔다.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.domain.assessment import Verdict
from app.domain.errors import InvalidAssignmentError

if TYPE_CHECKING:
    from app.domain.assignment import Assignment
    from app.domain.session import QuestionProgress, Session

ADJUST_STEP = 0.1  # 세부 조정 한 칸이 바꾸는 비율


@dataclass(frozen=True, slots=True)
class GradingSettings:
    """과제의 채점 설정. `partial_percent`: 부분 이해가 받는 배점 비율(%).
    `cut_a`·`cut_b`: 등급 경계(백분율) — cut_a 이상 A, cut_b 이상 B, 그 밑은 C."""

    partial_percent: int = 50
    cut_a: int = 80
    cut_b: int = 50

    @classmethod
    def of(cls, partial_percent: int = 50, cut_a: int = 80, cut_b: int = 50) -> GradingSettings:
        return cls(partial_percent=partial_percent, cut_a=cut_a, cut_b=cut_b).checked()

    def checked(self) -> GradingSettings:
        if not 1 <= self.partial_percent <= 99:
            raise InvalidAssignmentError("부분 이해 비율은 1~99% 사이로 정해 주세요.")
        if not 0 < self.cut_b < self.cut_a <= 100:
            raise InvalidAssignmentError(
                "등급 경계는 0 < B < A ≤ 100이어야 해요(A가 B보다 높아야 해요)."
            )
        return self


@dataclass(frozen=True, slots=True)
class AnswerScore:
    criterion_index: int
    question_id: str
    verdict: Verdict  # 교수 판정이 있으면 그것, 없으면 AI 제안
    ai_verdict: Verdict | None  # AI 제안(리포트의 assessment)
    by_professor: bool
    adjust: int  # 교수 판정이 없으면 0
    weight: int
    points: float  # 소수 첫째 자리까지


@dataclass(frozen=True, slots=True)
class SessionScore:
    value: float  # 소수 첫째 자리
    max: int  # 과제 기준 weight 합
    percent: float  # value / max * 100, 소수 첫째 자리 (max가 0이면 0.0)
    final: bool  # 기준을 겨냥한 모든 질문에 교수 판정이 있으면 True
    answers: tuple[AnswerScore, ...]  # 기준 순서


def ratio(verdict: Verdict, adjust: int, settings: GradingSettings) -> float:
    """이해함 1.0 / 부분 이해 partial_percent/100 / 설명 못함 0.0. adjust 한 칸 = ±0.1, 0~1로 자름."""
    base = {
        Verdict.UNDERSTOOD: 1.0,
        Verdict.PARTIAL: settings.partial_percent / 100,
        Verdict.NOT_EXPLAINED: 0.0,
    }[verdict]
    return min(1.0, max(0.0, round(base + adjust * ADJUST_STEP, 6)))


def effective_verdict(session: Session, item: QuestionProgress) -> tuple[Verdict | None, bool]:
    """(판정, by_professor). 교수 판정 우선, 없으면 리포트의 AI 제안, 리포트가 없으면 (None, False)."""
    if item.professor_verdict is not None:
        return item.professor_verdict, True
    if session.report is None:
        return None, False
    assessment = session.report.assessment_for(item.question.id)
    return (assessment.verdict if assessment else None), False


def score_session(assignment: Assignment, session: Session) -> SessionScore | None:
    """세션 점수. 끝나지 않은(리포트가 없는) 세션·미리 보기 세션은 None.

    과제 기준 범위 안의 `goal_index`를 가진 질문만 센다. 한 기준에 질문이 여럿이면 points를 평균한다.
    그 기준을 겨냥한 질문이 없으면 그 기준은 0점(max에서는 빼지 않는다)."""
    if session.report is None or session.preview:
        return None
    settings = assignment.grading
    report = session.report
    answers: list[AnswerScore] = []
    per_criterion: dict[int, list[float]] = {}
    final = True
    for item in session.questions:
        criterion = assignment.criterion(item.question.goal_index)
        if criterion is None:
            continue
        verdict, by_professor = effective_verdict(session, item)
        if not by_professor:
            final = False
        if verdict is None:
            continue
        adjust = item.professor_adjust if by_professor else 0
        points = round(criterion.weight * ratio(verdict, adjust, settings), 1)
        assessment = report.assessment_for(item.question.id)
        answers.append(
            AnswerScore(
                criterion_index=criterion.index,
                question_id=item.question.id,
                verdict=verdict,
                ai_verdict=assessment.verdict if assessment else None,
                by_professor=by_professor,
                adjust=adjust,
                weight=criterion.weight,
                points=points,
            )
        )
        per_criterion.setdefault(criterion.index, []).append(points)
    answers.sort(key=lambda a: a.criterion_index)
    value = round(sum(sum(p) / len(p) for p in per_criterion.values()), 1)
    total = sum(c.weight for c in assignment.criteria)
    percent = round(value / total * 100, 1) if total else 0.0
    return SessionScore(
        value=value, max=total, percent=percent, final=final, answers=tuple(answers)
    )


def competition_ranks(values: Sequence[float]) -> list[int]:
    """높은 점수가 1등, 같은 점수는 같은 등수(1, 1, 3 …). 입력 순서대로 등수를 돌려준다."""
    return [1 + sum(1 for other in values if other > value) for value in values]


def grade_for(percent: float, settings: GradingSettings) -> str:
    """백분율 → "A" | "B" | "C". 경계값은 위 등급(80.0이면 A)."""
    if percent >= settings.cut_a:
        return "A"
    if percent >= settings.cut_b:
        return "B"
    return "C"
