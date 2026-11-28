"""성적표 · 과제 한눈에 · 기준별 답 · 여러 답 판단의 요청·응답 모양(API.md §5-3).

기준 번호(`index`·`criterion`)는 0부터. 점수는 AI가 매기지 않는다 — 교수 판정(없으면 AI 제안) ×
교수가 정한 배점을 서버가 더한 값이고, `final: false`면 AI 제안이 섞여 있다.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.api.schemas import (
    AdjustValue,
    GradeCutsIO,
    LevelsIO,
    SessionStatusValue,
    VerdictCountsOut,
    VerdictValue,
)
from app.application.use_cases.assignment_views import MAX_JUDGMENT_ITEMS

GradeValue = Literal["A", "B", "C"]
LookCodeValue = Literal["signals", "rule_based", "between_levels"]
SkipReasonValue = Literal[
    "SESSION_NOT_FOUND", "NOT_IN_ASSIGNMENT", "REPORT_NOT_READY", "QUESTION_NOT_FOUND"
]


class GradeCountsOut(BaseModel):
    A: int
    B: int
    C: int


class GradeSummaryOut(BaseModel):
    count: int = Field(description="응시가 끝난 학생 수(미리 보기 제외)")
    mean: float | None = Field(description="점수 평균(소수 첫째 자리). 끝난 학생이 없으면 null")
    median: float | None
    grades: GradeCountsOut
    final: int = Field(description="교수 판단이 다 끝난 학생 수")


class CriterionWeightOut(BaseModel):
    index: int
    title: str
    weight: int


class GradeAnswerOut(BaseModel):
    criterion: int
    question_id: str
    verdict: VerdictValue = Field(description="교수 판정이 있으면 그것, 없으면 AI 제안")
    ai_verdict: VerdictValue | None
    by_professor: bool
    adjust: AdjustValue
    weight: int
    points: float


class GradeStudentOut(BaseModel):
    session_id: str
    student_name: str
    score: float
    percent: float
    rank: int = Field(description="같은 점수는 같은 등수(1·1·3)")
    grade: GradeValue
    final: bool = Field(description="false면 AI 제안이 포함된 점수")
    needs_check: bool
    answers: list[GradeAnswerOut]


class GradesOut(BaseModel):
    assignment_id: str
    max_score: int
    partial_percent: int
    cuts: GradeCutsIO
    criteria: list[CriterionWeightOut]
    summary: GradeSummaryOut
    students: list[GradeStudentOut]


# ── 한눈에 ──────────────────────────────────────────────────────────────


class OverviewCountsOut(BaseModel):
    students: int
    completed: int
    in_progress: int
    awaiting_review: int
    reviewed: int = Field(description="교수가 한 질문이라도 판정한 학생")
    needs_check: int


class OverviewGradingOut(BaseModel):
    max_score: int
    partial_percent: int
    cuts: GradeCutsIO
    summary: GradeSummaryOut


class LookOut(BaseModel):
    code: LookCodeValue
    label_ko: str


class AttentionReasonOut(BaseModel):
    code: LookCodeValue
    label_ko: str
    count: int


class AnswerRefOut(BaseModel):
    session_id: str
    question_id: str


class AttentionOut(BaseModel):
    answers: int = Field(description="응시가 끝난 학생의 (기준을 겨냥한) 답 수")
    look: int = Field(description="그 가운데 교수가 직접 볼 답 수")
    reasons: list[AttentionReasonOut] = Field(
        description="signals → rule_based → between_levels 순서, 0개인 이유는 뺀다"
    )
    first: AnswerRefOut | None = Field(description="직접 볼 첫 답(등수 순 → 기준 순)")


class StuckOut(BaseModel):
    concept: str = Field(description="평가의 concepts_missing 낱말 그대로")
    count: int
    session_ids: list[str]


class CriterionOverviewOut(BaseModel):
    index: int
    title: str
    weight: int
    asked: int = Field(description="응시가 끝난 학생에게서 이 기준을 겨냥한 답 수")
    judged: int
    counts: VerdictCountsOut
    follow_up_drop: int = Field(description="확인 신호 followup_drop이 난 답 수")
    stuck: list[StuckOut]


class OverviewAnswerOut(BaseModel):
    criterion: int
    question_id: str
    verdict: VerdictValue
    ai_verdict: VerdictValue | None
    by_professor: bool
    adjust: AdjustValue
    look: LookOut | None = Field(description="교수가 직접 볼 이유. 교수 판정이 있으면 null")


class SaidOut(BaseModel):
    criterion: int
    question_id: str
    verdict: VerdictValue
    summary: str = Field(description="평가 요약 그대로")
    quote: str | None = Field(description="evidence_quotes의 첫 구절(없으면 null)")


class OverviewStudentOut(BaseModel):
    session_id: str
    student_name: str
    status: SessionStatusValue
    needs_check: bool
    score: float | None
    percent: float | None
    rank: int | None
    grade: GradeValue | None
    final: bool | None
    answers: list[OverviewAnswerOut]
    said: SaidOut | None


class OverviewOut(BaseModel):
    assignment_id: str
    counts: OverviewCountsOut
    grading: OverviewGradingOut
    attention: AttentionOut
    criteria: list[CriterionOverviewOut]
    students: list[OverviewStudentOut]


# ── 기준별 답 ───────────────────────────────────────────────────────────


class CriterionDetailOut(BaseModel):
    index: int
    title: str
    weight: int
    levels: LevelsIO
    ask: str
    fixed_question: str | None


class CriterionAnswerOut(BaseModel):
    session_id: str
    student_name: str
    question_id: str
    question: str
    verdict: VerdictValue
    ai_verdict: VerdictValue
    by_professor: bool
    adjust: AdjustValue
    comment: str = Field(description="교수의 한마디(professor_comment)")
    summary: str
    quote: str | None
    concepts_explained: list[str]
    concepts_missing: list[str]
    look: LookOut | None
    needs_check: bool
    audio_url: str | None = Field(description="본 답 가운데 평가에 쓰인 시도의 녹음(없으면 null)")
    duration_sec: float | None


class CriterionAnswersOut(BaseModel):
    assignment_id: str
    criterion: CriterionDetailOut
    counts: VerdictCountsOut
    judged: int
    total: int
    answers: list[CriterionAnswerOut]


# ── 여러 답 판단 ─────────────────────────────────────────────────────────


class JudgmentItemIn(BaseModel):
    session_id: str
    question_id: str
    verdict: VerdictValue | None
    adjust: AdjustValue | None = Field(
        default=None, description="세부 조정(-1·0·1). 비우면 판정이 바뀔 때 0, 같으면 그대로"
    )
    comment: str | None = Field(
        default=None, max_length=1_000, description="학생에게 보낼 한마디(300자). 비우면 그대로"
    )


class JudgmentsIn(BaseModel):
    items: list[JudgmentItemIn] = Field(max_length=MAX_JUDGMENT_ITEMS)


class SkippedJudgmentOut(BaseModel):
    session_id: str
    question_id: str
    reason: SkipReasonValue


class JudgmentsOut(BaseModel):
    updated: int
    skipped: list[SkippedJudgmentOut]
