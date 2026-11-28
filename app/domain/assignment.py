"""과제: 교수가 반 전체에 내는 구술 확인 한 건.

교수는 과제 하나를 만들고 링크(QR) 하나를 반 전체에 보낸다. 학생은 이름을 적고 자기 파일을
올려 응시하며, 그렇게 생긴 세션들이 `Session.assignment_id`로 과제에 묶인다.
`goals`("확인하고 싶은 것")는 질문 생성의 겨냥점이자 반 전체 이해도 지도의 행이다.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime

from app.domain.errors import InvalidAssignmentError
from app.domain.exam import ExamMode
from app.domain.grading import GradingSettings
from app.domain.recording import RecordingSettings
from app.domain.results import ResultsSettings
from app.domain.rubric import (
    TITLE_MAX_CHARS,
    Criterion,
    ReviewMode,
    check_criteria,
)
from app.domain.session import SessionMode

GOAL_MAX_CHARS = TITLE_MAX_CHARS
MIN_GOALS = 2  # 초안기가 내놓는 "확인하고 싶은 것" 수(과제 자체는 기준 1~4개)
MAX_GOALS = 4


@dataclass(frozen=True, slots=True)
class Assignment:
    """`criteria`(루브릭 기준 1~4개)가 질문 수와 겨냥점을 정한다. `goals`는 기준 제목 목록(하위 호환)."""

    id: str
    course: str
    title: str
    instructions: str
    criteria: tuple[Criterion, ...]
    exam_mode: ExamMode
    mode: SessionMode
    created_at: datetime
    sample_id: str | None = None
    review_mode: ReviewMode = ReviewMode.AUTO
    demo_seed: bool = False  # 시연 데이터가 만든 과제(다시 불러올 때 바꿔 끼운다)
    # 응시 녹화 방식. 기본은 근거 사진 몇 장(예전 과제도 이 값으로 읽힌다)
    recording: RecordingSettings = field(default_factory=RecordingSettings)
    # 채점 설정(부분 이해 비율·등급 경계). 예전 과제도 기본값으로 읽힌다
    grading: GradingSettings = field(default_factory=GradingSettings)
    # 학생에게 결과 보내기(공개 여부·보일 것). 예전 과제도 기본값(공개 전)으로 읽힌다
    results: ResultsSettings = field(default_factory=ResultsSettings)

    @property
    def goals(self) -> tuple[str, ...]:
        return tuple(c.title for c in self.criteria)

    @classmethod
    def create(
        cls,
        *,
        assignment_id: str,
        course: str,
        title: str,
        instructions: str,
        exam_mode: ExamMode,
        mode: SessionMode,
        created_at: datetime,
        criteria: tuple[Criterion, ...] | list[Criterion] = (),
        goals: tuple[str, ...] | list[str] = (),
        sample_id: str | None = None,
        review_mode: ReviewMode = ReviewMode.AUTO,
        demo_seed: bool = False,
        recording: RecordingSettings | None = None,
        grading: GradingSettings | None = None,
    ) -> Assignment:
        """`criteria`가 없으면 `goals` 문장마다 수준·출제 틀이 빈 기준을 만든다(예전 요청)."""
        if not title.strip():
            raise InvalidAssignmentError("과제 제목이 비어 있어요.")
        if not criteria:
            criteria = [
                Criterion.of(i, g) for i, g in enumerate(g for g in goals if g and g.strip())
            ]
        return cls(
            id=assignment_id,
            course=course.strip(),
            title=title.strip(),
            instructions=instructions.strip(),
            criteria=check_criteria(tuple(criteria)),
            exam_mode=exam_mode,
            mode=mode,
            created_at=created_at,
            sample_id=sample_id,
            review_mode=review_mode,
            demo_seed=demo_seed,
            recording=(recording or RecordingSettings()).checked(exam_mode),
            grading=(grading or GradingSettings()).checked(),
        )

    def revised(
        self,
        *,
        course: str,
        title: str,
        instructions: str,
        criteria: tuple[Criterion, ...],
        exam_mode: ExamMode,
        review_mode: ReviewMode,
        recording: RecordingSettings | None = None,
    ) -> Assignment:
        """교수가 과제를 고친 새 값. 이미 만든 세션은 질문에 기준 사본을 들고 있어 그대로다.

        `recording`을 비우면 지금 녹화 설정을 그대로 둔다(새 응시 방식에 맞지 않으면 오류).
        채점 설정(`grading`)·결과 공개(`results`)는 그대로 둔다(`with_grading`·`with_results`로만)."""
        revised = Assignment.create(
            assignment_id=self.id,
            course=course,
            title=title,
            instructions=instructions,
            criteria=criteria,
            exam_mode=exam_mode,
            mode=self.mode,
            created_at=self.created_at,
            sample_id=self.sample_id,
            review_mode=review_mode,
            demo_seed=self.demo_seed,
            recording=recording or self.recording,
            grading=self.grading,
        )
        return replace(revised, results=self.results)

    def with_grading(self, settings: GradingSettings) -> Assignment:
        """채점 설정만 바꾼 새 값(값이 틀리면 `InvalidAssignmentError`)."""
        return replace(self, grading=settings.checked())

    def with_results(self, settings: ResultsSettings) -> Assignment:
        """결과 공개 설정만 바꾼 새 값."""
        return replace(self, results=settings)

    def with_weights_filled(self) -> Assignment:
        """배점이 비어 있는(0) 예전 저장분이면 고르게 나눠 채운 새 값, 아니면 그대로."""
        if all(c.weight for c in self.criteria):
            return self
        return replace(self, criteria=check_criteria(self.criteria))

    @property
    def max_score(self) -> int:
        """기준 배점의 합."""
        return sum(c.weight for c in self.criteria)

    def criterion(self, index: int | None) -> Criterion | None:
        if index is None or not 0 <= index < len(self.criteria):
            return None
        return self.criteria[index]

    def goal(self, index: int | None) -> str | None:
        found = self.criterion(index)
        return found.title if found else None
