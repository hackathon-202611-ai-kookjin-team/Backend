"""원격 시험 채널: 측면 카메라 페어링, 화면·웹캠·측면 프레임 업로드, 화면 공유 대상, 관찰 보고."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, File, Form, Header, Query, UploadFile

from app.api import schemas as s
from app.api.deps import ContainerDep, read_limited
from app.application.errors import InvalidFrameError
from app.application.use_cases.frames import IngestFrameCommand
from app.domain.exam import ChannelKind, Observation, ObservationKind, ScreenSurface

router = APIRouter(prefix="/api", tags=["exam"])

# 설정도 없고 믿을 수 있는 화면 주소도 없을 때(예: 서버끼리 부른 요청) 쓰는 기본값.
FALLBACK_PAIR_URL_BASE = "http://localhost:5173/pair"
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def trusted_origin(origin: str | None, allowed: Iterable[str]) -> str | None:
    """QR에 써도 되는 화면 주소(`scheme://host[:port]`)면 돌려준다.

    휴대폰은 카메라를 https(또는 localhost)에서만 켤 수 있다. 그래서 팀 tailnet의 https 주소
    (`*.ts.net`), 같은 컴퓨터(localhost), CORS에 등록한 주소만 믿는다. 경로·계정이 붙은 값은 버린다.
    """
    if not origin:
        return None
    parts = urlsplit(origin.strip())
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        return None
    base = f"{parts.scheme}://{parts.netloc}"
    host = parts.hostname.lower()
    if base in {a.rstrip("/") for a in allowed}:
        return base
    if parts.scheme == "https" and host.endswith(".ts.net"):
        return base
    if host in _LOCAL_HOSTS:
        return base
    return None


def pair_url_base(configured: str | None, origin: str | None, allowed: Iterable[str]) -> str:
    """측면 휴대폰이 열 주소의 앞부분. 설정 > 요청한 화면의 주소 > 기본값 순."""
    if configured:
        return configured.rstrip("/")
    screen = trusted_origin(origin, allowed)
    return f"{screen}/pair" if screen else FALLBACK_PAIR_URL_BASE


def _bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token else authorization.strip()


async def _ingest(
    *,
    container: ContainerDep,
    session_id: str,
    channel: ChannelKind,
    frame: UploadFile,
    captured_at_ms: int,
    upload_token: str | None = None,
) -> s.FrameOut:
    content = await read_limited(frame, container.settings.max_frame_bytes, InvalidFrameError)
    content_type = (frame.content_type or "").split(";")[0].strip()
    stored = container.ingest_frame.execute(
        IngestFrameCommand(
            session_id=session_id,
            channel=channel,
            captured_at_ms=captured_at_ms,
            content=content,
            content_type=content_type,
            upload_token=upload_token,
        )
    )
    return s.FrameOut(
        frame_id=stored.id, channel=stored.channel.value, captured_at_ms=stored.captured_at_ms
    )


@router.post("/sessions/{session_id}/pairing", response_model=s.PairingOut, status_code=201)
def create_pairing(
    session_id: str,
    container: ContainerDep,
    origin: Annotated[str | None, Header()] = None,
) -> s.PairingOut:
    """PC 화면에 QR로 띄울 측면 카메라 페어링 토큰(약 10분, 일회용).

    QR 주소는 `SEOLMYEONG_PAIR_URL_BASE`가 있으면 그 값, 없으면 이 요청을 보낸 PC 화면의 주소다.
    """
    token = container.create_pairing.execute(session_id)
    settings = container.settings
    base = pair_url_base(settings.pair_url_base, origin, settings.cors_origins)
    return s.PairingOut(
        pair_token=token.token, pair_url=f"{base}/{token.token}", expires_at=token.expires_at
    )


@router.post("/pair/{pair_token}", response_model=s.PairRedeemOut)
def redeem_pairing(pair_token: str, container: ContainerDep) -> s.PairRedeemOut:
    """휴대폰이 QR 주소를 열면 호출: 업로드 토큰을 받는다(토큰은 한 번만 쓸 수 있다)."""
    device = container.redeem_pairing.execute(pair_token)
    return s.PairRedeemOut(
        session_id=device.session_id, device_id=device.device_id, upload_token=device.upload_token
    )


@router.post("/sessions/{session_id}/side-frames", response_model=s.FrameOut, status_code=201)
async def upload_side_frame(
    session_id: str,
    container: ContainerDep,
    frame: Annotated[UploadFile, File(description="jpeg(권장)·png·webp")],
    captured_at_ms: Annotated[int, Form(ge=0)],
    authorization: Annotated[str | None, Header()] = None,
) -> s.FrameOut:
    """측면 카메라(휴대폰) 프레임 — 약 2초마다. `Authorization: Bearer <upload_token>` 필수."""
    return await _ingest(
        container=container,
        session_id=session_id,
        channel=ChannelKind.SIDE_CAMERA,
        frame=frame,
        captured_at_ms=captured_at_ms,
        upload_token=_bearer(authorization),
    )


@router.post("/sessions/{session_id}/frames", response_model=s.FrameOut, status_code=201)
async def upload_frame(
    *,
    session_id: str,
    container: ContainerDep,
    channel: Annotated[
        s.ChannelValue, Query(description="screen(약 3초마다) | webcam(약 2초마다)")
    ],
    frame: Annotated[UploadFile, File()],
    captured_at_ms: Annotated[int, Form(ge=0)],
    screen_surface: Annotated[
        Literal["monitor", "window", "browser"] | None,
        Form(description="화면 채널 첫 프레임에 한 번 같이 보내도 된다"),
    ] = None,
) -> s.FrameOut:
    """PC의 화면 공유·웹캠 프레임. 프레임 업로드가 곧 하트비트다."""
    kind = ChannelKind(channel)
    if kind is ChannelKind.SIDE_CAMERA:
        raise InvalidFrameError("측면 카메라 프레임은 /side-frames로 올려 주세요")
    out = await _ingest(
        container=container,
        session_id=session_id,
        channel=kind,
        frame=frame,
        captured_at_ms=captured_at_ms,
    )
    if kind is ChannelKind.SCREEN and screen_surface is not None:
        container.report_screen_surface.execute(session_id, ScreenSurface(screen_surface))
    return out


@router.post("/sessions/{session_id}/screen-surface", status_code=204)
def report_screen_surface(
    session_id: str, body: s.ScreenSurfaceIn, container: ContainerDep
) -> None:
    """화면 공유 대상 보고(getDisplayMedia의 displaySurface). monitor가 아니면 화면 채널은 missing."""
    container.report_screen_surface.execute(session_id, ScreenSurface(body.surface))


@router.post("/sessions/{session_id}/observations", response_model=s.ObservationsOut)
def report_observations(
    session_id: str, body: list[s.ObservationIn], container: ContainerDep
) -> s.ObservationsOut:
    """클라이언트 온디바이스 감지 결과. 해석은 세션 완료 때 확인 신호로 정리된다."""
    observations = [
        Observation(
            channel=ChannelKind(o.channel),
            at_ms=o.at_ms,
            kind=ObservationKind(o.kind),
            detail=o.detail,
        )
        for o in body[:200]
    ]
    accepted = container.record_observations.execute(session_id, observations)
    return s.ObservationsOut(accepted=accepted)
