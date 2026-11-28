from __future__ import annotations

from app.application.errors import SessionNotFoundError
from app.application.ports import ObservationLog, SessionRepository
from app.domain.exam import Observation


class RecordObservations:
    """클라이언트가 기기에서 감지한 사건(다른 기기, 시선 이탈 등)을 쌓아 둔다.

    해석은 세션 완료 때 확인 신호 분석기가 한다.
    """

    def __init__(self, *, repository: SessionRepository, log: ObservationLog) -> None:
        self._repository = repository
        self._log = log

    def execute(self, session_id: str, observations: list[Observation]) -> int:
        if not self._repository.exists(session_id):
            raise SessionNotFoundError(f"세션 {session_id}을(를) 찾을 수 없습니다")
        return self._log.append(session_id, observations)
