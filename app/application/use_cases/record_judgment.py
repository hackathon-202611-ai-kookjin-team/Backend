from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import SessionRepository
from app.domain.assessment import Verdict
from app.domain.session import QuestionProgress


@dataclass(frozen=True, slots=True)
class RecordJudgmentCommand:
    session_id: str
    question_id: str
    verdict: Verdict | None  # None이면 판정·세부 조정·한마디를 지운다
    adjust: int | None = None  # -1·0·1. None이면 판정이 바뀔 때 0, 같으면 그대로
    comment: str | None = None  # 학생에게 보낼 한마디. None이면 그대로


class RecordJudgment:
    """교수의 최종 판정을 질문별로 기록한다. AI가 제안한 판정은 리포트에 그대로 남는다."""

    def __init__(self, *, repository: SessionRepository) -> None:
        self._repository = repository

    def execute(self, command: RecordJudgmentCommand) -> QuestionProgress:
        session = self._repository.get(command.session_id)
        item = session.record_judgment(
            command.question_id, command.verdict, command.adjust, command.comment
        )
        self._repository.save(session)
        return item
