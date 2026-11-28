"""탭 과제: 화면에서 직접 줄·문단을 짚게 하는 짧은 과제.

노트북에 띄운 AI는 학생 휴대폰 화면을 볼 수 없으므로, 말로는 잘 설명했는데
코드 속 위치를 못 짚는다면 교수가 확인해 볼 근거가 된다.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.domain.errors import InvalidTapSelectionError
from app.domain.submission import Box

TAP_GRACE_MS = 1_000


class TapChoiceKind(StrEnum):
    LINE = "line"  # 코드: id는 줄 번호 문자열 ("25")
    PARAGRAPH = "paragraph"  # 글: id는 "쪽-문단" ("1-3")
    REGION = "region"  # 쪽 그림: id는 "쪽-블록" ("1-3"), 보기에 page·box가 함께 간다


@dataclass(frozen=True, slots=True)
class TapChoice:
    """보기 하나. `page`·`box`는 쪽 그림 위의 상자(region)일 때만 채운다."""

    id: str
    label: str
    text: str
    page: int | None = None
    box: Box | None = None


@dataclass(frozen=True, slots=True)
class TapTask:
    prompt: str
    time_limit_sec: int
    choice_kind: TapChoiceKind
    choices: tuple[TapChoice, ...]
    correct: frozenset[str]

    def __post_init__(self) -> None:
        ids = {choice.id for choice in self.choices}
        if not self.correct or not self.correct <= ids:
            raise InvalidTapSelectionError("정답은 보기 안에 있어야 합니다")

    def grade(self, selected: tuple[str, ...], elapsed_ms: int) -> TapResult:
        ids = {choice.id for choice in self.choices}
        unknown = [s for s in selected if s not in ids]
        if unknown:
            raise InvalidTapSelectionError(f"보기에 없는 항목입니다: {', '.join(unknown)}")
        if elapsed_ms < 0:
            raise InvalidTapSelectionError("elapsed_ms는 0 이상이어야 합니다")
        timed_out = elapsed_ms > self.time_limit_sec * 1000 + TAP_GRACE_MS
        is_correct = not timed_out and set(selected) == set(self.correct)
        return TapResult(
            selected=tuple(selected),
            elapsed_ms=elapsed_ms,
            is_correct=is_correct,
            timed_out=timed_out,
        )


@dataclass(frozen=True, slots=True)
class TapResult:
    selected: tuple[str, ...]
    elapsed_ms: int
    is_correct: bool
    timed_out: bool
