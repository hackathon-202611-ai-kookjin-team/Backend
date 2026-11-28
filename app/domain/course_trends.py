"""수업 단위 보기의 계산: 주차별 추이에서 눈여겨볼 학생, 강조한 낱말 찾기, 자주 막힌 곳 모으기.

모두 I/O 없는 순수 함수다. AI 판단은 쓰지 않는다 — 점수는 `grading.score_session`이 낸 값,
낱말 찾기는 글자 그대로 찾기, 막힌 곳은 평가의 `concepts_missing`을 글자가 같은 것끼리 센 것이다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

WATCH_LIMIT = 5
DROP_POINTS = 30.0  # 직전 과제보다 이만큼(만점 대비 %) 넘게 내려가면 dropped
STUCK_MIN_STUDENTS = 2
STUCK_LIMIT = 8


def normalize(text: str) -> str:
    """대소문자를 무시하고 공백을 하나로 정리한 글."""
    return " ".join(text.lower().split())


def keyword_said(transcript: str, keywords: Iterable[str]) -> bool:
    """`keywords` 중 하나라도 `transcript`에 글자 그대로(대소문자 무시, 공백 정리)들어 있나."""
    text = normalize(transcript)
    return any(word and word in text for word in (normalize(k) for k in keywords))


def count_said(transcripts: Mapping[str, str], keywords: Iterable[str]) -> int:
    """학생별 전사본(학생 이름 → 평가에 쓰인 답 전체) 가운데 낱말이 나온 학생 수."""
    words = tuple(keywords)
    return sum(1 for text in transcripts.values() if keyword_said(text, words))


class WatchKind(StrEnum):
    FALLING = "falling"
    DROPPED = "dropped"
    CHECKS = "checks"
    RISING = "rising"


WATCH_LABELS_KO: dict[WatchKind, str] = {
    WatchKind.FALLING: "세 번 이어서 내려갔어요",
    WatchKind.DROPPED: "이번 과제에서 크게 내려갔어요",
    WatchKind.CHECKS: "대면 확인 권장이 두 번 있었어요",
    WatchKind.RISING: "꾸준히 올랐어요",
}
_PRIORITY = (WatchKind.FALLING, WatchKind.DROPPED, WatchKind.CHECKS, WatchKind.RISING)


@dataclass(frozen=True, slots=True)
class StudentTrend:
    """`percents`: 수업의 과제 순서(오래된 순)대로 만점 대비 %, 응시가 끝나지 않았으면 None.
    `needs_check`: 대면 확인 권장이 나온 과제 수."""

    student_name: str
    percents: tuple[float | None, ...]
    needs_check: int = 0


@dataclass(frozen=True, slots=True)
class WatchItem:
    student_name: str
    kind: WatchKind
    percents: tuple[float | None, ...]

    @property
    def label_ko(self) -> str:
        return WATCH_LABELS_KO[self.kind]


def _last_three(percents: Sequence[float | None]) -> tuple[float, float, float] | None:
    if len(percents) < 3:
        return None
    a, b, c = percents[-3:]
    if a is None or b is None or c is None:
        return None
    return a, b, c


def watch_kind(trend: StudentTrend) -> tuple[WatchKind, float] | None:
    """가장 앞선(우선순위 falling → dropped → checks → rising) 표시와 그 안에서의 정렬 값(클수록 먼저)."""
    three = _last_three(trend.percents)
    if three is not None and three[0] > three[1] > three[2]:
        return WatchKind.FALLING, three[0] - three[2]
    if len(trend.percents) >= 2:
        before, now = trend.percents[-2], trend.percents[-1]
        if before is not None and now is not None and before - now > DROP_POINTS:
            return WatchKind.DROPPED, before - now
    if trend.needs_check >= 2:
        return WatchKind.CHECKS, float(trend.needs_check)
    if three is not None and three[0] < three[1] < three[2]:
        return WatchKind.RISING, three[2] - three[0]
    return None


def watch_list(trends: Iterable[StudentTrend], limit: int = WATCH_LIMIT) -> list[WatchItem]:
    """눈여겨볼 학생(한 학생은 한 번만, 최대 `limit`명). 같은 표시 안에서는 변화가 큰 학생부터."""
    found: list[tuple[int, float, int, WatchItem]] = []
    for position, trend in enumerate(trends):
        kind = watch_kind(trend)
        if kind is None:
            continue
        item = WatchItem(student_name=trend.student_name, kind=kind[0], percents=trend.percents)
        found.append((_PRIORITY.index(kind[0]), -kind[1], position, item))
    found.sort(key=lambda row: row[:3])
    return [row[3] for row in found[:limit]]


@dataclass(frozen=True, slots=True)
class MissingAnswer:
    """한 학생이 한 기준에서 설명하지 못한 개념들(평가의 `concepts_missing`)."""

    student_name: str
    criterion_index: int
    concepts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AssignmentStuck:
    """과제 하나의 자료: 응시가 끝난 학생 수와 그 학생들의 빠진 개념."""

    assignment_id: str
    title: str
    total: int
    missing: tuple[MissingAnswer, ...]


@dataclass(frozen=True, slots=True)
class StuckCount:
    assignment_id: str
    title: str
    count: int
    total: int


@dataclass(frozen=True, slots=True)
class StuckConcept:
    concept: str
    items: tuple[StuckCount, ...]  # 과제 순서(오래된 순)


def assignment_stuck(data: AssignmentStuck) -> dict[str, int]:
    """과제 하나에서 자주 막힌 개념 → 학생 수. 기준마다 글자가 같은 개념을 세어 2명 이상인 것만 남기고,
    같은 개념이 여러 기준에서 남으면 그 기준들에서 막힌 학생을 한 번씩 센다."""
    per_criterion: dict[tuple[int, str], set[str]] = {}
    for answer in data.missing:
        for raw in answer.concepts:
            concept = raw.strip()
            if concept:
                per_criterion.setdefault((answer.criterion_index, concept), set()).add(
                    answer.student_name
                )
    students: dict[str, set[str]] = {}
    for (_, concept), names in per_criterion.items():
        if len(names) >= STUCK_MIN_STUDENTS:
            students.setdefault(concept, set()).update(names)
    return {concept: len(names) for concept, names in students.items()}


def course_stuck(
    assignments: Sequence[AssignmentStuck], limit: int = STUCK_LIMIT
) -> list[StuckConcept]:
    """수업 단위로 모은 자주 막힌 곳. 개념 이름이 같은 것끼리 묶고, 가장 최근 과제에서 막힌 학생이 많은
    순(같으면 모든 과제의 합이 많은 순, 그다음 이름 순)으로 `limit`개."""
    counted = [(data, assignment_stuck(data)) for data in assignments]
    concepts = {concept for _, counts in counted for concept in counts}
    latest = counted[-1][1] if counted else {}
    rows: list[StuckConcept] = []
    for concept in concepts:
        items = tuple(
            StuckCount(
                assignment_id=data.assignment_id,
                title=data.title,
                count=counts[concept],
                total=data.total,
            )
            for data, counts in counted
            if concept in counts
        )
        rows.append(StuckConcept(concept=concept, items=items))
    rows.sort(
        key=lambda row: (
            -latest.get(row.concept, 0),
            -sum(i.count for i in row.items),
            row.concept,
        )
    )
    return rows[:limit]
