"""읽기 전용 유스케이스들."""

from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import (
    Clock,
    PresenceTracker,
    SampleCatalog,
    SampleInfo,
    SessionRepository,
)
from app.domain.exam import ChannelKind, ChannelState, ExamMode, ScreenSurface
from app.domain.session import Session


@dataclass(frozen=True, slots=True)
class SessionView:
    session: Session
    channels: dict[ChannelKind, ChannelState]
    screen_surface: ScreenSurface | None


class GetSession:
    """새로고침 후에도 이어서 진행할 수 있도록 세션 전체 상태와 채널 접속 상태를 돌려준다."""

    def __init__(
        self, *, repository: SessionRepository, presence: PresenceTracker, clock: Clock
    ) -> None:
        self._repository = repository
        self._presence = presence
        self._clock = clock

    def execute(self, session_id: str) -> SessionView:
        session = self._repository.get(session_id)
        return self.view(session)

    def view(self, session: Session) -> SessionView:
        channels, surface = self.channels(session.id, session.exam_mode)
        return SessionView(session=session, channels=channels, screen_surface=surface)

    def channels(
        self, session_id: str, exam_mode: ExamMode
    ) -> tuple[dict[ChannelKind, ChannelState], ScreenSurface | None]:
        presence = self._presence.snapshot(session_id)
        return presence.states(exam_mode, self._clock.now()), presence.screen_surface


class GetReport:
    """완료된 세션(리포트 + 교수 판정 + 오디오 정보)을 돌려준다. 미완료면 `ReportNotReadyError`."""

    def __init__(self, *, repository: SessionRepository) -> None:
        self._repository = repository

    def execute(self, session_id: str) -> Session:
        session = self._repository.get(session_id)
        session.require_report()
        return session


class ListSessions:
    """교수 목록 화면용. 최근 세션이 먼저 온다."""

    def __init__(self, *, repository: SessionRepository) -> None:
        self._repository = repository

    def execute(self, assignment_id: str | None = None) -> list[Session]:
        found = (
            self._repository.list_all()
            if assignment_id is None
            else self._repository.list_for_assignment(assignment_id)
        )
        sessions = [s for s in found if not s.preview]  # 미리 보기 제외
        return sorted(sessions, key=lambda s: s.created_at, reverse=True)


class ListSamples:
    def __init__(self, *, catalog: SampleCatalog) -> None:
        self._catalog = catalog

    def execute(self) -> list[SampleInfo]:
        return self._catalog.list_samples()
