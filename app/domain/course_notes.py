"""수업 노트: 교수가 수업(과제의 `course`)마다 남기는 기록.

- 강조한 내용(`EmphasisNote`): 강의에서 강조한 문장과, 학생 답에 나왔는지 찾아볼 낱말들.
  낱말 찾기는 AI 판단이 아니라 글자 그대로 찾기라 결과가 늘 같다(`course_trends.keyword_said`).
- 자주 막힌 곳의 계획(`stuck_plans`): 개념 이름 → "next"(다음 수업에서 다루기) | "done"(다뤘어요).

수업 이름은 과제의 `course`와 글자 그대로 같은 것끼리 묶는다(앞뒤 공백만 정리한다).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from app.domain.errors import DomainError

TEXT_MAX_CHARS = 200
KEYWORDS_MAX = 5
KEYWORD_MAX_CHARS = 20
SOURCE_MAX_CHARS = 60
CONCEPT_MAX_CHARS = 100


class InvalidCourseNoteError(DomainError):
    """수업 노트 입력이 허용 범위 밖이다. 메시지는 사용자용 문장."""


class StuckPlan(StrEnum):
    NEXT = "next"  # 다음 수업에서 다루기
    DONE = "done"  # 다뤘어요


def course_key(course: str) -> str:
    """수업 이름 비교에 쓰는 값(앞뒤 공백만 정리 — 글자 그대로 같은 것끼리 묶는다)."""
    return course.strip()


@dataclass(frozen=True, slots=True)
class EmphasisNote:
    id: str
    text: str
    keywords: tuple[str, ...]
    source: str
    created_at: datetime
    demo_seed: bool = False  # 시연 데이터가 깐 노트(다시 불러올 때 바꿔 끼운다)

    @classmethod
    def create(
        cls,
        *,
        note_id: str,
        text: str,
        keywords: tuple[str, ...] | list[str],
        source: str,
        created_at: datetime,
        demo_seed: bool = False,
    ) -> EmphasisNote:
        clean_text = text.strip()
        if not 1 <= len(clean_text) <= TEXT_MAX_CHARS:
            raise InvalidCourseNoteError(f"강조한 내용은 1~{TEXT_MAX_CHARS}자로 적어 주세요.")
        clean_keywords: list[str] = []
        for raw in keywords:
            word = " ".join(raw.split())
            if not 1 <= len(word) <= KEYWORD_MAX_CHARS:
                raise InvalidCourseNoteError(
                    f"낱말은 하나에 1~{KEYWORD_MAX_CHARS}자로 적어 주세요."
                )
            if word not in clean_keywords:
                clean_keywords.append(word)
        if not 1 <= len(clean_keywords) <= KEYWORDS_MAX:
            raise InvalidCourseNoteError(f"찾아볼 낱말은 1~{KEYWORDS_MAX}개로 적어 주세요.")
        clean_source = source.strip()
        if len(clean_source) > SOURCE_MAX_CHARS:
            raise InvalidCourseNoteError(f"출처는 {SOURCE_MAX_CHARS}자 이내로 적어 주세요.")
        return cls(
            id=note_id,
            text=clean_text,
            keywords=tuple(clean_keywords),
            source=clean_source,
            created_at=created_at,
            demo_seed=demo_seed,
        )


@dataclass(frozen=True, slots=True)
class CourseNotes:
    """한 수업의 노트. 강조한 내용은 더한 순서대로."""

    course: str
    emphasis: tuple[EmphasisNote, ...] = ()
    stuck_plans: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def empty(cls, course: str) -> CourseNotes:
        return cls(course=course_key(course))

    def note(self, note_id: str) -> EmphasisNote | None:
        return next((n for n in self.emphasis if n.id == note_id), None)

    def with_emphasis(self, note: EmphasisNote) -> CourseNotes:
        return replace(self, emphasis=(*self.emphasis, note))

    def without_emphasis(self, note_id: str) -> CourseNotes:
        return replace(self, emphasis=tuple(n for n in self.emphasis if n.id != note_id))

    def plan_for(self, concept: str) -> StuckPlan | None:
        value = self.stuck_plans.get(concept.strip())
        return StuckPlan(value) if value in {p.value for p in StuckPlan} else None

    def with_plan(self, concept: str, plan: StuckPlan | None) -> CourseNotes:
        """개념의 계획을 정한다. `None`이면 지운다."""
        name = concept.strip()
        if not 1 <= len(name) <= CONCEPT_MAX_CHARS:
            raise InvalidCourseNoteError(f"개념 이름은 1~{CONCEPT_MAX_CHARS}자로 적어 주세요.")
        plans = dict(self.stuck_plans)
        if plan is None:
            plans.pop(name, None)
        else:
            plans[name] = plan.value
        return replace(self, stuck_plans=plans)

    def reseeded(self, demo: CourseNotes) -> CourseNotes:
        """시연 노트를 깐 새 값: 앞서 시드가 깐 강조한 내용(`demo_seed`)은 바꿔 끼우고, 교수가 더한 것은
        그대로 둔다. 계획은 시연 노트에 적힌 개념만 덮어쓴다."""
        kept = tuple(n for n in self.emphasis if not n.demo_seed)
        return replace(
            self,
            emphasis=(*kept, *demo.emphasis),
            stuck_plans={**self.stuck_plans, **demo.stuck_plans},
        )
