"""라우터가 쓰는 의존성과 입력 해석 도우미."""

from __future__ import annotations

import json
import secrets
from typing import Annotated, Any

from fastapi import Depends, Request, UploadFile
from pydantic import TypeAdapter, ValidationError
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.errors import ProfessorUnauthorizedError
from app.application.errors import (
    InvalidAnswerInputError,
    SessionForbiddenError,
    SessionUnauthorizedError,
)
from app.application.ports import AudioClip
from app.container import Container
from app.domain.answer import ClientTelemetry, InterjectionShown, VisibilityEvent
from app.domain.errors import InvalidTelemetryError

ALLOWED_AUDIO_TYPES = frozenset(
    {
        "audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/mp3", "audio/wav",
        "audio/x-wav", "audio/wave", "audio/m4a", "audio/x-m4a", "audio/aac", "video/webm",
        "video/mp4", "application/octet-stream",
    }
)  # fmt: skip

_SEGMENTS = TypeAdapter(list[tuple[int, int]])
_EVENTS = TypeAdapter(list[dict[str, Any]])


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


async def read_limited(
    upload: StarletteUploadFile, max_bytes: int, error: type[Exception] = InvalidAnswerInputError
) -> bytes:
    """업로드를 최대 `max_bytes`까지만 읽는다. 넘으면 `error`를 던진다."""
    data = await upload.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise error(f"파일이 너무 커요(최대 {max_bytes // 1_000_000}MB).")
    return data


async def read_audio(upload: UploadFile | None, max_bytes: int) -> AudioClip | None:
    if upload is None:
        return None
    content_type = (upload.content_type or "application/octet-stream").split(";")[0].strip()
    if content_type not in ALLOWED_AUDIO_TYPES:
        raise InvalidAnswerInputError(f"지원하지 않는 녹음 형식이에요({content_type}).")
    content = await read_limited(upload, max_bytes)
    if not content:
        raise InvalidAnswerInputError("녹음 파일이 비어 있어요.")
    return AudioClip(
        content=content, filename=upload.filename or "answer.webm", content_type=content_type
    )


def parse_telemetry(
    *,
    shown_at_ms: int | None,
    record_started_ms: int | None,
    speech_onset_ms: int | None,
    speech_segments: str | None,
    visibility_events: str | None,
    interjections_shown: str | None = None,
) -> ClientTelemetry:
    try:
        segments = _SEGMENTS.validate_python(json.loads(speech_segments)) if speech_segments else []
        raw_events = (
            _EVENTS.validate_python(json.loads(visibility_events)) if visibility_events else []
        )
        events = tuple(
            VisibilityEvent(type=str(e["type"]), at_ms=int(e["at_ms"])) for e in raw_events
        )
        raw_shown = (
            _EVENTS.validate_python(json.loads(interjections_shown)) if interjections_shown else []
        )
        shown = tuple(InterjectionShown(id=str(e["id"]), at_ms=int(e["at_ms"])) for e in raw_shown)
    except (json.JSONDecodeError, ValidationError, KeyError, TypeError, ValueError) as exc:
        raise InvalidTelemetryError(
            "speech_segments / visibility_events / interjections_shown JSON 형식 오류"
        ) from exc
    return ClientTelemetry(
        shown_at_ms=shown_at_ms,
        record_started_ms=record_started_ms,
        speech_onset_ms=speech_onset_ms,
        speech_segments=tuple((int(a), int(b)) for a, b in segments),
        visibility_events=events,
        interjections_shown=shown,
    )


# ── 접근 제어 ────────────────────────────────────────────────────────────
# 교수: `Authorization: Bearer <SEOLMYEONG_PROFESSOR_TOKEN>`(그림·소리처럼 헤더를 못 싣는 요청은 `?professor_token=`).
# 교수 화면의 녹음·프레임: 세션 토큰 강제를 켰을 때만 교수 토큰을 본다(require_media_access).
# 학생: 세션을 만들 때 받은 `session_token`을 `X-Session-Token`(또는 `?session_token=`)으로.

SESSION_TOKEN_HEADER = "X-Session-Token"
SESSION_TOKEN_QUERY = "session_token"
PROFESSOR_TOKEN_QUERY = "professor_token"
_UPLOAD_TOKEN_PATHS = ("/side-frames",)  # 휴대폰은 업로드 토큰으로 따로 인증한다


def _same(given: bytes | None, expected: bytes | None) -> bool:
    """시간 차로 값이 새지 않게 비교한다."""
    if not given or not expected:
        return False
    return secrets.compare_digest(given, expected)


def _bearer(request: Request) -> bytes | None:
    """`Authorization: Bearer <토큰>`의 토큰. 스킴은 대소문자를 가리지 않고 공백은 여러 칸이어도 된다.

    Starlette가 Latin-1로 읽은 헤더에서 원래 바이트를 복원한다(비ASCII 토큰도 UTF-8 바이트로 비교).
    """
    raw = request.headers.get("authorization") or ""
    parts = raw.encode("latin-1", "replace").strip().split(maxsplit=1)
    if len(parts) != 2 or parts[0].lower() != b"bearer":
        return None
    return parts[1]


def _query(request: Request, name: str) -> bytes | None:
    value = request.query_params.get(name)
    return value.encode("utf-8", "replace") if value else None


def _professor_secret(container: Container) -> bytes | None:
    secret = container.settings.professor_token
    return secret.get_secret_value().encode("utf-8") if secret else None


def has_professor_token(request: Request, container: Container) -> bool:
    """교수 토큰이 설정돼 있고 요청이 그 토큰을 들고 왔나."""
    expected = _professor_secret(container)
    return _same(_bearer(request), expected) or _same(
        _query(request, PROFESSOR_TOKEN_QUERY), expected
    )


def require_professor(request: Request, container: ContainerDep) -> None:
    """교수 전용 경로. 토큰을 설정하지 않았으면 열려 있다(개발 편의 — 켤 때 경고를 남긴다)."""
    if container.settings.professor_token is None:
        return
    if not has_professor_token(request, container):
        raise ProfessorUnauthorizedError("교수 토큰이 없거나 일치하지 않습니다")


def require_media_access(request: Request, container: ContainerDep) -> None:
    """교수 화면이 `<audio>`·`<img>`로 여는 녹음·증거 프레임.

    교수 토큰만 켠 서버에서는 열려 있다: 태그는 헤더를 실을 수 없고, 주소는 추측할 수 없는 id로만
    열리며, 그 id가 나가는 목록·리포트·증거 구간은 교수 전용이다(프런트엔드와의 약속 — 교수 토큰만으로는
    그림·소리 주소를 바꾸지 않아도 된다). 세션 토큰 강제(`SEOLMYEONG_REQUIRE_SESSION_TOKEN`)를 켜면
    여기도 교수 토큰을 본다(헤더 또는 `?professor_token=`).
    """
    if container.settings.require_session_token:
        require_professor(request, container)


def require_session_access(request: Request, container: ContainerDep) -> None:
    """주소에 `session_id`가 있는 학생 API: 그 세션의 토큰(또는 교수 토큰)이 있어야 한다.

    `SEOLMYEONG_REQUIRE_SESSION_TOKEN`이 꺼져 있으면 지금까지처럼 열려 있다.
    """
    session_id = request.path_params.get("session_id")
    if session_id is None or not container.settings.require_session_token:
        return
    if request.url.path.endswith(_UPLOAD_TOKEN_PATHS) or has_professor_token(request, container):
        return
    given = request.headers.get(SESSION_TOKEN_HEADER) or request.query_params.get(
        SESSION_TOKEN_QUERY
    )
    if not given:
        raise SessionUnauthorizedError("세션 토큰이 없습니다")
    pending = container.session_start.pending(session_id)
    expected = (
        pending.command.session_token
        if pending is not None
        else container.get_session.execute(session_id).session.access_token
    )
    if not _same(given.encode("utf-8", "replace"), (expected or "").encode("utf-8")):
        raise SessionForbiddenError("이 응시의 토큰이 아닙니다")


def require_usage_access(request: Request, container: ContainerDep) -> None:
    """AI 사용량은 기본으로 보이지 않는다. 설정으로 켰을 때만, 그리고 교수 토큰이 있을 때만 연다
    (교수 토큰을 설정하지 않은 서버에서는 켜도 열리지 않는다)."""
    if not container.settings.usage_api_enabled:
        raise StarletteHTTPException(status_code=404, detail="Not Found")
    if not has_professor_token(request, container):
        raise ProfessorUnauthorizedError("사용량은 교수 토큰이 있어야 볼 수 있습니다")
