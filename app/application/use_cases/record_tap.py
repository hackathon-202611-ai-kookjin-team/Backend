from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import SessionRepository
from app.domain.tap import TapResult


@dataclass(frozen=True, slots=True)
class RecordTapCommand:
    session_id: str
    question_id: str
    selected: tuple[str, ...]
    elapsed_ms: int


class RecordTap:
    """탭 과제 결과(고른 줄·문단, 걸린 시간)를 채점해 저장한다. 질문당 한 번."""

    def __init__(self, *, repository: SessionRepository) -> None:
        self._repository = repository

    def execute(self, command: RecordTapCommand) -> TapResult:
        session = self._repository.get(command.session_id)
        result = session.record_tap(command.question_id, command.selected, command.elapsed_ms)
        self._repository.save(session)
        return result
