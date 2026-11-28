"""학생에게 결과 보내기: 과제의 공개 설정과 "공개하면 바로 볼 수 있는" 응시인지.

학생에게 나가는 것은 교수가 판단한 것뿐이다. AI 제안·요약·근거, 확인 신호, 대면 확인 권장, 다른 학생의
이름·답은 어떤 설정에서도 나가지 않는다(응답은 API 계층이 허용 목록으로 만든다).
I/O 없는 순수 값과 함수만 둔다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.domain.session import Session


@dataclass(frozen=True, slots=True)
class ResultsSettings:
    """과제의 결과 공개 설정. `show_*`: 학생 결과에 무엇을 보일지(점수는 기본으로 숨긴다)."""

    released: bool = False
    released_at: datetime | None = None
    show_comment: bool = True
    show_answers: bool = True
    show_review_points: bool = True
    show_score: bool = False

    def changed(
        self,
        *,
        now: datetime,
        released: bool | None = None,
        show_comment: bool | None = None,
        show_answers: bool | None = None,
        show_review_points: bool | None = None,
        show_score: bool | None = None,
    ) -> ResultsSettings:
        """뺀 값(None)은 그대로. 처음 공개할 때 `released_at`을 지금으로, 닫으면 None으로."""
        is_released = self.released if released is None else released
        if not is_released:
            released_at = None
        elif self.released and self.released_at is not None:
            released_at = self.released_at  # 이미 공개된 것을 다시 공개해도 처음 시각을 지킨다
        else:
            released_at = now
        return replace(
            self,
            released=is_released,
            released_at=released_at,
            show_comment=self.show_comment if show_comment is None else show_comment,
            show_answers=self.show_answers if show_answers is None else show_answers,
            show_review_points=(
                self.show_review_points if show_review_points is None else show_review_points
            ),
            show_score=self.show_score if show_score is None else show_score,
        )


def judged_completely(session: Session) -> bool:
    """응시가 끝났고(리포트 있음) 모든 질문에 교수 판정이 있나. 미리 보기는 늘 False."""
    if session.preview or session.report is None:
        return False
    return all(item.professor_verdict is not None for item in session.questions)


def ready_count(sessions: list[Session]) -> int:
    """공개하면 바로 결과를 볼 수 있는 학생 수."""
    return sum(1 for s in sessions if judged_completely(s))
