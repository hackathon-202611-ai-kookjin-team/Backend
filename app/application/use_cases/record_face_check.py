from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import Clock, SessionRepository
from app.domain.integrity import FaceCheck, FaceCheckStatus


@dataclass(frozen=True, slots=True)
class RecordFaceCheckCommand:
    session_id: str
    status: FaceCheckStatus
    note: str = ""


class RecordFaceCheck:
    """교수의 3분 대면 확인 일정·결과 메모를 기록한다."""

    def __init__(self, *, repository: SessionRepository, clock: Clock) -> None:
        self._repository = repository
        self._clock = clock

    def execute(self, command: RecordFaceCheckCommand) -> FaceCheck:
        session = self._repository.get(command.session_id)
        check = session.record_face_check(command.status, command.note, self._clock.now())
        self._repository.save(session)
        return check
