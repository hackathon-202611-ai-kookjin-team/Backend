"""질문과 질문이 확인하려는 개념."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.domain.demo_script import QuestionScript
from app.domain.rubric import Criterion, Lens
from app.domain.submission import Anchor
from app.domain.tap import TapTask

__all__ = ["Concept", "Interjection", "InterjectionDraft", "Lens", "Question", "QuestionDraft"]

TOPIC_MAX_CHARS = 15


def clamp_topic(topic: str) -> str:
    """교수 화면의 표 머리글에 들어갈 짧은 주제. 최대 15자로 자른다."""
    text = " ".join(topic.split())
    return text if len(text) <= TOPIC_MAX_CHARS else text[:TOPIC_MAX_CHARS].rstrip()


@dataclass(frozen=True, slots=True)
class Concept:
    """답변에 들어 있어야 할 개념. `keywords`는 답변에서 그 개념을 알아보는 단서다."""

    label: str
    keywords: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Interjection:
    """답변 도중 끼어드는 짧은 질문. 학생이 `trigger_terms` 중 하나를 말하면 클라이언트가
    (서버 왕복 없이) 바로 띄운다. 미리 만들어 두므로 지연이 없다."""

    id: str
    trigger_terms: tuple[str, ...]
    prompt: str


@dataclass(frozen=True, slots=True)
class InterjectionDraft:
    trigger_terms: tuple[str, ...]
    prompt: str


@dataclass(frozen=True, slots=True)
class QuestionDraft:
    """질문 생성기가 내놓는 결과. id와 순서는 유스케이스가 붙인다."""

    prompt: str
    topic: str
    intent: str
    anchor: Anchor
    concepts: tuple[Concept, ...]
    tap_task: TapTask
    follow_up_hint: str | None = None
    interjections: tuple[InterjectionDraft, ...] = ()
    goal_index: int | None = None
    lens: Lens | None = None
    script: QuestionScript | None = None
    flags: tuple[str, ...] = ()  # 검수 표시: 출제 틀과 맞지 않는 점·지엽적·근거 확인 필요
    evidence: tuple[str, ...] = ()  # 질문이 기대는 앵커 속 원문 인용(결정적으로 확인된 것만)


class QuestionEditKind(StrEnum):
    PROMPT = "prompt"
    REGENERATE = "regenerate"


@dataclass(frozen=True, slots=True)
class QuestionEdit:
    kind: QuestionEditKind
    original_prompt: str
    edited_at: datetime


@dataclass(frozen=True, slots=True)
class Question:
    """세션에 고정된 질문 하나.

    - `prompt`: 학생에게 읽어 줄 질문 문장
    - `topic`: 15자 이내의 짧은 주제(예: "딕셔너리를 쓴 이유") — 교수 화면 표 머리글
    - `intent`: 이 질문으로 확인하려는 것(교수용)
    - `anchor`: 질문이 가리키는 제출물 속 위치
    - `concepts`: 이해했다면 설명할 수 있어야 하는 개념들(평가 근거)
    - `tap_task`: 화면에서 줄·문단을 직접 짚게 하는 과제(노트북 AI가 볼 수 없는 경로)
    - `follow_up_hint`: 학생 말에서 꼬리질문 소재를 못 찾을 때 쓰는 예비 꼬리질문
    - `interjections`: 답변 도중 핵심어를 말하면 바로 띄우는 끼어들기 질문 2~4개
    - `goal_index`: 과제의 "확인하고 싶은 것"(goals) 중 이 질문이 겨냥한 것(없으면 None)
    - `lens`: 묻는 각도(근거·과정·바꿔 보기·연결·대안)
    - `script`: 체험 모드 시연 대본(학생·교수 화면에는 나가지 않는다)
    - `criterion`: 겨냥한 루브릭 기준의 사본(수준 문장·출제 틀). 과제를 나중에 고쳐도 이 세션은 그대로.
    - `flags`: 검수용 표시 — 출제 틀과 맞지 않는 점, "지엽적일 수 있음", "근거 확인 필요"
      (빈 튜플이면 문제 없음)
    - `evidence`: 질문이 기대는 앵커 속 원문 인용(제출물에 그대로 있음이 확인된 것만)
    """

    id: str
    order: int
    prompt: str
    topic: str
    intent: str
    anchor: Anchor
    concepts: tuple[Concept, ...]
    tap_task: TapTask
    follow_up_hint: str | None = None
    interjections: tuple[Interjection, ...] = ()
    goal_index: int | None = None
    lens: Lens | None = None
    script: QuestionScript | None = None
    criterion: Criterion | None = None
    flags: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    # 만든 뒤에 교수가 손본 기록(문장 고치기·다시 만들기), 오래된 순. 교수용 응답에만 보인다.
    edits: tuple[QuestionEdit, ...] = ()

    @classmethod
    def from_draft(
        cls,
        draft: QuestionDraft,
        *,
        question_id: str,
        order: int,
        criterion: Criterion | None = None,
    ) -> Question:
        return cls(
            id=question_id,
            order=order,
            prompt=draft.prompt,
            topic=clamp_topic(draft.topic),
            intent=draft.intent,
            anchor=draft.anchor,
            concepts=draft.concepts,
            tap_task=draft.tap_task,
            follow_up_hint=draft.follow_up_hint,
            interjections=tuple(
                Interjection(
                    id=f"{question_id}-i{n}", trigger_terms=i.trigger_terms, prompt=i.prompt
                )
                for n, i in enumerate(draft.interjections, start=1)
            ),
            goal_index=draft.goal_index,
            lens=draft.lens,
            script=draft.script,
            criterion=criterion,
            flags=draft.flags,
            evidence=draft.evidence,
        )
