"""라우터가 쓰는 의존성과 입력 해석 도우미."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request, UploadFile
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.application.errors import InvalidAnswerInputError
from app.application.ports import AudioClip
from app.container import Container

ALLOWED_AUDIO_TYPES = frozenset(
    {
        "audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/mp3", "audio/wav",
        "audio/x-wav", "audio/wave", "audio/m4a", "audio/x-m4a", "audio/aac", "video/webm",
        "video/mp4", "application/octet-stream",
    }
)  # fmt: skip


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
