"""교수가 직접 볼 답과 반 전체가 자주 막힌 곳.

판단이 아니라 교수가 먼저 열어 볼 곳을 알려 주는 표시다. 새 AI 호출 없이 이미 있는 평가 결과와
확인 신호만 본다. I/O 없는 순수 함수만 둔다.

직접 볼 답(`look_for`) — 교수 판정이 아직 없는 답 가운데, 위에서부터 먼저 맞는 것 하나:
1. `signals`: 그 응시가 대면 확인 권장이고 이 답에 확인 신호(재녹음 제외)가 있다
2. `rule_based`: 평가 사후 검사 표시(`summary_flags`)가 있다
3. `between_levels`: AI 제안이 부분 이해다
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from app.domain.assessment import Verdict
from app.domain.integrity import INFORMATIONAL_SIGNALS
from app.domain.session import QuestionProgress, Session

STUCK_MIN_STUDENTS = 2  # 이 수 이상의 학생이 같은 개념을 놓쳤을 때만 "자주 막힌 곳"
STUCK_LIMIT = 3


class LookCode(StrEnum):
    SIGNALS = "signals"
    RULE_BASED = "rule_based"
    BETWEEN_LEVELS = "between_levels"


LOOK_ORDER: tuple[LookCode, ...] = (LookCode.SIGNALS, LookCode.RULE_BASED, LookCode.BETWEEN_LEVELS)

# 답 하나에 붙는 이유
LOOK_LABELS: dict[LookCode, str] = {
    LookCode.SIGNALS: "확인 신호가 있어요",
    LookCode.RULE_BASED: "AI 평가를 다시 확인해야 해요",
    LookCode.BETWEEN_LEVELS: "두 수준 사이에 걸쳐 있어요",
}

# 반 전체 묶음(몇 개인지 셀 때)의 이름
LOOK_REASON_LABELS: dict[LookCode, str] = {
    LookCode.SIGNALS: "확인 신호가 있는 답",
    LookCode.RULE_BASED: "AI 평가를 다시 확인할 답",
    LookCode.BETWEEN_LEVELS: "두 수준 사이에 걸친 답",
}


def look_for(session: Session, item: QuestionProgress) -> LookCode | None:
    """교수가 직접 볼 이유. 교수 판정이 있거나 끝나지 않은 응시면 None."""
    if item.professor_verdict is not None or session.report is None:
        return None
    report = session.report
    assessment = report.assessment_for(item.question.id)
    if assessment is None:
        return None
    integrity = report.integrity
    if integrity.needs_check and any(
        signal.code not in INFORMATIONAL_SIGNALS
        for signal in integrity.for_question(item.question.id)
    ):
        return LookCode.SIGNALS
    if assessment.flags:
        return LookCode.RULE_BASED
    if assessment.verdict is Verdict.PARTIAL:
        return LookCode.BETWEEN_LEVELS
    return None


@dataclass(frozen=True, slots=True)
class StuckConcept:
    concept: str
    count: int  # 그 개념을 놓친 학생 수
    session_ids: tuple[str, ...]  # 처음 나온 순서


def stuck_concepts(missing: Iterable[tuple[str, Iterable[str]]]) -> tuple[StuckConcept, ...]:
    """(session_id, 그 답의 `concepts_missing`) 목록 → 자주 막힌 곳.

    글자가 같은 개념만 센다(AI로 묶지 않는다 — 원칙 5). 한 학생은 한 번만 센다.
    2명 이상인 것만, 많은 순(같으면 가나다 순)으로 3개."""
    who: dict[str, list[str]] = {}
    for session_id, concepts in missing:
        for concept in concepts:
            text = concept.strip()
            if not text:
                continue
            ids = who.setdefault(text, [])
            if session_id not in ids:
                ids.append(session_id)
    ranked = sorted(
        ((concept, ids) for concept, ids in who.items() if len(ids) >= STUCK_MIN_STUDENTS),
        key=lambda pair: (-len(pair[1]), pair[0]),
    )
    return tuple(
        StuckConcept(concept=concept, count=len(ids), session_ids=tuple(ids))
        for concept, ids in ranked[:STUCK_LIMIT]
    )
