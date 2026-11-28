"""평가 결과와 교수용 리포트.

점수는 없다. 질문별 판정(이해함/부분 이해/설명 못함)과 그 근거만 남기고,
최종 판단은 교수가 한다.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.domain.integrity import IntegrityReport

REPORT_DISCLAIMER = "AI는 근거만 제시합니다. 최종 판단은 교수님이 합니다."


class Verdict(StrEnum):
    UNDERSTOOD = "understood"
    PARTIAL = "partial"
    NOT_EXPLAINED = "not_explained"


# 판정 이름(화면·요약에 쓰는 말). 평가 요약이 "'부분 이해' 문장에 가까움"처럼 따옴표로 옮겨도
# 지어낸 사실이 아니다(근거 검사의 허용 목록에 넣는다).
VERDICT_LABELS_KO: dict[Verdict, str] = {
    Verdict.UNDERSTOOD: "이해함",
    Verdict.PARTIAL: "부분 이해",
    Verdict.NOT_EXPLAINED: "설명 못함",
}


@dataclass(frozen=True, slots=True)
class QuestionAssessment:
    """질문 하나에 대한 AI의 제안 판정과 근거.

    - `evidence_quotes`: 학생 전사본에서 그대로 따온 문장 조각
    - `main_coverage` / `follow_up_coverage`: 본 답변·꼬리 답변이 기대 개념을 얼마나
      설명했는지(0~1). 꼬리질문에서 설명이 무너지는지 보는 신호에 쓰인다.
    - `flags`: 결정적 사후 검사에 걸린 점(요약을 보수적으로 고쳐 썼다는 표시 등)
    - `concepts_missing`: **물었는데** 설명하지 못한 것만. 본 질문·꼬리질문·끼어들기(루브릭이 있으면
      수준 문장)가 실제로 물은 것이어야 한다.
    - `concepts_unasked`: 기대 개념이나 원문에는 있지만 아무도 묻지 않은 것(참고). 빠진 것으로 세지 않고
      판정·설명 비율을 낮추는 데 쓰지 않는다.
    - `missing_asked`: 빠진 것마다 평가가 댄, 그것을 물은 질문 구절(질문 문장과 대조를 통과한 것)
    """

    verdict: Verdict
    summary: str
    evidence_quotes: tuple[str, ...]
    concepts_explained: tuple[str, ...]
    concepts_missing: tuple[str, ...]
    main_coverage: float
    follow_up_coverage: float | None
    flags: tuple[
        str, ...
    ] = ()  # 예: "요약 근거 확인 필요"(요약이 답변·제출물에 없는 사실을 말해 고쳐 씀)
    concepts_unasked: tuple[str, ...] = ()
    # (빠진 개념, 그것을 물은 질문 구절) — `concepts_missing`과 같은 개념만. 규칙 기반·대본 평가와
    # 이 칸이 생기기 전 저장분은 비어 있다(리포트의 basis가 구절을 null로 보인다)
    missing_asked: tuple[tuple[str, str], ...] = ()


SUMMARY_FLAG = "요약 근거 확인 필요"
# AI가 "빠졌다"고 적은 것 가운데 어느 질문도 묻지 않은 것이 있어 참고(`concepts_unasked`)로 옮겼다.
# 제안 판정이 그것 때문에 낮아졌을 수 있으니 교수가 확인한다.
SCOPE_FLAG = "질문 범위 확인 필요"
# AI 평가 호출이 실패해 낱말 맞추기(규칙)로 대신한 평가. 교수가 다시 평가를 돌릴 수 있다.
RULE_BASED_FLAG = "규칙 기반 평가"


@dataclass(frozen=True, slots=True)
class VerdictCounts:
    understood: int = 0
    partial: int = 0
    not_explained: int = 0

    @classmethod
    def tally(cls, verdicts: Iterable[Verdict]) -> VerdictCounts:
        items = list(verdicts)
        return cls(
            understood=items.count(Verdict.UNDERSTOOD),
            partial=items.count(Verdict.PARTIAL),
            not_explained=items.count(Verdict.NOT_EXPLAINED),
        )


@dataclass(frozen=True, slots=True)
class QuestionEvaluation:
    question_id: str
    assessment: QuestionAssessment


@dataclass(frozen=True, slots=True)
class Report:
    """세션 완료 시점에 고정되는 AI 평가 결과와 확인 신호."""

    created_at: datetime
    evaluations: tuple[QuestionEvaluation, ...]
    integrity: IntegrityReport
    disclaimer: str = REPORT_DISCLAIMER

    @property
    def overall(self) -> VerdictCounts:
        return VerdictCounts.tally(e.assessment.verdict for e in self.evaluations)

    @property
    def rule_based_question_ids(self) -> tuple[str, ...]:
        return tuple(
            e.question_id for e in self.evaluations if RULE_BASED_FLAG in e.assessment.flags
        )

    def assessment_for(self, question_id: str) -> QuestionAssessment | None:
        return next((e.assessment for e in self.evaluations if e.question_id == question_id), None)
