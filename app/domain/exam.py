"""원격 시험 환경: 시험 방식, 채널(화면 공유·웹캠·측면 카메라), 기기 페어링, 프레임, 관찰.

화면·카메라 프레임과 접속 상태는 2~3초마다 들어오는 고빈도 데이터라 세션 집합 안에 두지 않고
별도 저장소(포트)에 둔다. 그래야 답변 저장과 낙관적 잠금이 서로 부딪히지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from app.domain.errors import InvalidObservationError, PairingTokenInvalidError

PAIR_TOKEN_TTL = timedelta(minutes=10)
CHANNEL_STALE_AFTER = timedelta(seconds=10)
OBSERVATION_DETAIL_MAX = 200


class ExamMode(StrEnum):
    """시험 방식. pc_side_camera는 PC 화면 공유 + 정면 웹캠 + 휴대폰 측면 카메라."""

    CLASSROOM = "classroom"
    PC_SIDE_CAMERA = "pc_side_camera"
    VOICE_ONLY = "voice_only"


class ChannelKind(StrEnum):
    SCREEN = "screen"
    WEBCAM = "webcam"
    SIDE_CAMERA = "side_camera"


class ChannelStatus(StrEnum):
    CONNECTED = "connected"
    MISSING = "missing"


class ScreenSurface(StrEnum):
    """getDisplayMedia가 알려 주는 공유 대상. 전체 화면(monitor)만 인정한다."""

    MONITOR = "monitor"
    WINDOW = "window"
    BROWSER = "browser"


REQUIRED_CHANNELS: dict[ExamMode, frozenset[ChannelKind]] = {
    ExamMode.PC_SIDE_CAMERA: frozenset(ChannelKind),
    ExamMode.CLASSROOM: frozenset(),
    ExamMode.VOICE_ONLY: frozenset(),
}


@dataclass(frozen=True, slots=True)
class ChannelState:
    kind: ChannelKind
    status: ChannelStatus
    required: bool
    last_seen_at: datetime | None


@dataclass(slots=True)
class ChannelPresence:
    """채널별 마지막 수신 시각과 화면 공유 대상."""

    last_seen: dict[ChannelKind, datetime] = field(default_factory=dict)
    screen_surface: ScreenSurface | None = None

    def states(self, mode: ExamMode, now: datetime) -> dict[ChannelKind, ChannelState]:
        required = REQUIRED_CHANNELS[mode]
        result: dict[ChannelKind, ChannelState] = {}
        for kind in ChannelKind:
            seen = self.last_seen.get(kind)
            fresh = seen is not None and now - seen <= CHANNEL_STALE_AFTER
            if kind is ChannelKind.SCREEN and self.screen_surface not in (
                None,
                ScreenSurface.MONITOR,
            ):
                fresh = False  # 창·탭만 공유하면 화면 공유로 인정하지 않는다
            result[kind] = ChannelState(
                kind=kind,
                status=ChannelStatus.CONNECTED if fresh else ChannelStatus.MISSING,
                required=kind in required,
                last_seen_at=seen,
            )
        return result


# ── 페어링 ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PairToken:
    """QR로 휴대폰에 넘기는 일회용 토큰(약 10분)."""

    token: str
    session_id: str
    expires_at: datetime

    def ensure_usable(self, now: datetime) -> None:
        if now > self.expires_at:
            raise PairingTokenInvalidError("페어링 토큰이 만료되었습니다")


@dataclass(frozen=True, slots=True)
class DeviceBinding:
    """페어링된 측면 카메라 기기. upload_token으로 프레임 업로드를 인증한다."""

    device_id: str
    session_id: str
    upload_token: str
    paired_at: datetime


# ── 프레임 ───────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Frame:
    """화면·웹캠·측면 카메라에서 저속(2~3초)으로 올라오는 정지 이미지.

    `captured_at_ms`는 클라이언트 시계(Date.now(), epoch ms). PC와 휴대폰이 각자 시계를 쓰지만
    보통 수백 ms 이내로 맞으므로, 증거 구간(±10초)을 찾는 데는 충분하다.
    """

    id: str
    session_id: str
    channel: ChannelKind
    captured_at_ms: int
    received_at: datetime
    content_type: str
    content: bytes = field(repr=False)


# ── 관찰(클라이언트 온디바이스 감지) ────────────────────────────────────────


class ObservationKind(StrEnum):
    SECOND_DEVICE = "second_device"
    EXTRA_PERSON = "extra_person"
    FACE_MISSING = "face_missing"
    GAZE_OFF_WHILE_SPEAKING = "gaze_off_while_speaking"
    WINDOW_SWITCH = "window_switch"
    OVERLAY_SUSPECT = "overlay_suspect"


@dataclass(frozen=True, slots=True)
class Observation:
    """클라이언트가 기기에서 직접 감지해 보낸 사건. 서버는 해석만 하고 판정하지 않는다."""

    channel: ChannelKind
    at_ms: int
    kind: ObservationKind
    detail: str = ""

    def __post_init__(self) -> None:
        if self.at_ms < 0:
            raise InvalidObservationError("at_ms는 0 이상이어야 합니다")
        if len(self.detail) > OBSERVATION_DETAIL_MAX:
            raise InvalidObservationError("detail이 너무 깁니다")
