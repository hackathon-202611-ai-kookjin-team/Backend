"""화면·웹캠·측면 카메라 프레임 수집과 조회, 화면 공유 대상 기록."""

from __future__ import annotations

from dataclasses import dataclass

from app.application.errors import (
    FrameNotFoundError,
    InvalidFrameError,
    SessionNotFoundError,
    UploadUnauthorizedError,
)
from app.application.ports import (
    Clock,
    FrameStore,
    IdGenerator,
    PairingStore,
    PresenceTracker,
    SessionRepository,
)
from app.domain.exam import ChannelKind, Frame, ScreenSurface

ALLOWED_IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})


@dataclass(frozen=True, slots=True)
class IngestFrameCommand:
    session_id: str
    channel: ChannelKind
    captured_at_ms: int
    content: bytes
    content_type: str
    upload_token: str | None = None  # 측면 카메라는 필수


class IngestFrame:
    """프레임 한 장을 받아 보관하고 채널 접속 시각을 갱신한다(하트비트 겸용)."""

    def __init__(
        self,
        *,
        repository: SessionRepository,
        frames: FrameStore,
        presence: PresenceTracker,
        pairing: PairingStore,
        ids: IdGenerator,
        clock: Clock,
    ) -> None:
        self._repository = repository
        self._frames = frames
        self._presence = presence
        self._pairing = pairing
        self._ids = ids
        self._clock = clock

    def execute(self, command: IngestFrameCommand) -> Frame:
        if command.channel is ChannelKind.SIDE_CAMERA:
            device = self._pairing.find_device(command.upload_token or "")
            if device is None or device.session_id != command.session_id:
                raise UploadUnauthorizedError("측면 카메라 업로드 토큰이 올바르지 않습니다")
        elif not self._repository.exists(command.session_id):
            raise SessionNotFoundError(f"세션 {command.session_id}을(를) 찾을 수 없습니다")
        if command.content_type not in ALLOWED_IMAGE_TYPES or not command.content:
            raise InvalidFrameError("jpeg·png·webp 이미지가 필요합니다")
        if command.captured_at_ms < 0:
            raise InvalidFrameError("captured_at_ms는 0 이상이어야 합니다")
        now = self._clock.now()
        frame = Frame(
            id=self._ids.new_id(),
            session_id=command.session_id,
            channel=command.channel,
            captured_at_ms=command.captured_at_ms,
            received_at=now,
            content_type=command.content_type,
            content=command.content,
        )
        self._frames.put(frame)
        self._presence.touch(command.session_id, command.channel, now)
        return frame


class ReportScreenSurface:
    """클라이언트가 화면 공유를 시작할 때 공유 대상(monitor/window/browser)을 알린다."""

    def __init__(self, *, repository: SessionRepository, presence: PresenceTracker) -> None:
        self._repository = repository
        self._presence = presence

    def execute(self, session_id: str, surface: ScreenSurface) -> None:
        if not self._repository.exists(session_id):
            raise SessionNotFoundError(f"세션 {session_id}을(를) 찾을 수 없습니다")
        self._presence.set_screen_surface(session_id, surface)


class GetFrame:
    def __init__(self, *, frames: FrameStore) -> None:
        self._frames = frames

    def execute(self, frame_id: str) -> Frame:
        frame = self._frames.get(frame_id)
        if frame is None:
            raise FrameNotFoundError("프레임을 찾을 수 없습니다(보관 기간이 지났을 수 있어요)")
        return frame
