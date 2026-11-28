"""응시 녹화: 학생(동의 · 조각 올리기 · 마무리)과 교수(목록·표시 · 재생 · 삭제).

녹화는 과제가 전체 녹화(`recording.mode: full`)이고 학생이 동의한 뒤에만 받는다. 읽기는 교수만 한다.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from app.api import recording_schemas as rs
from app.api.deps import ContainerDep, require_professor, require_session_access
from app.api.errors import problem
from app.api.recording_mappers import recordings_out
from app.application.errors import ApplicationError
from app.application.use_cases.recordings import ChunkCommand
from app.domain.recording import RecordingError, RecordingSource

# 학생: 그 세션의 토큰(강제를 켰을 때). 교수: 교수 토큰 — 재생 주소는 `<video>`가 헤더를 못 실으므로
# `?professor_token=`도 받는다(require_professor가 둘 다 본다).
student_router = APIRouter(
    prefix="/api/sessions", tags=["recordings"], dependencies=[Depends(require_session_access)]
)
professor_router = APIRouter(
    prefix="/api/sessions", tags=["recordings"], dependencies=[Depends(require_professor)]
)

_RANGE = re.compile(r"bytes=(\d*)-(\d*)")
_CHUNK_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "description": "MediaRecorder가 내놓은 조각 그대로(바이트)",
        "content": {
            "video/webm": {"schema": {"type": "string", "format": "binary"}},
            "video/mp4": {"schema": {"type": "string", "format": "binary"}},
        },
    }
}


# ── 학생 ────────────────────────────────────────────────────────────────


@student_router.post("/{session_id}/recordings/consent", response_model=rs.RecordingConsentOut)
async def consent(
    session_id: str, body: rs.RecordingConsentIn, container: ContainerDep
) -> rs.RecordingConsentOut:
    """녹화 안내를 읽고 동의했다(다시 보내도 처음 시각 그대로). 전체 녹화 과제가 아니면 409."""
    return rs.RecordingConsentOut(
        recording_consent_at=await container.recordings.consent(session_id)
    )


async def _drain(body: AsyncIterator[bytes], limit: int) -> None:
    """거절한 요청의 남은 본문을 받아 버린다(읽지 않고 답하면 브라우저가 응답 대신 연결 오류를 본다)."""
    seen = 0
    with contextlib.suppress(Exception):  # 이미 끊긴 연결이면 그만둔다
        async for block in body:
            seen += len(block)
            if seen > limit:
                return


@student_router.post(
    "/{session_id}/recordings/{source}/chunks",
    response_model=rs.RecordingChunkOut,
    status_code=201,
    openapi_extra=_CHUNK_OPENAPI,
)
async def upload_chunk(
    *,
    session_id: str,
    source: RecordingSource,
    request: Request,
    response: Response,
    container: ContainerDep,
    seq: Annotated[int, Query(ge=0, description="녹화기 안에서 0부터 차례로")],
    started_at_ms: Annotated[
        int | None,
        Query(
            ge=0,
            description="녹화기를 시작한 시각(epoch ms). 0번 조각에 보낸다 — 없으면 서버가 어림한다",
        ),
    ] = None,
) -> rs.RecordingChunkOut:
    """녹화 조각 하나(본문 = 바이트 그대로). 이미 받은 번호를 다시 보내면 200(붙이지 않는다)."""
    length = request.headers.get("content-length")
    body = request.stream()
    try:
        receipt = await container.recordings.append_chunk(
            ChunkCommand(
                session_id=session_id,
                source=source,
                seq=seq,
                started_at_ms=started_at_ms,
                content_type=request.headers.get("content-type", ""),
                content_length=int(length) if length and length.isdigit() else None,
            ),
            body,
        )
    except (RecordingError, ApplicationError):
        await _drain(body, container.settings.max_recording_chunk_bytes)
        raise
    if receipt.duplicate:
        await _drain(body, container.settings.max_recording_chunk_bytes)
        response.status_code = 200
    return rs.RecordingChunkOut(
        source=receipt.source.value,
        next_seq=receipt.next_seq,
        received_bytes=receipt.received_bytes,
    )


@student_router.post(
    "/{session_id}/recordings/{source}/finish", response_model=rs.RecordingFinishOut
)
async def finish(
    session_id: str, source: RecordingSource, container: ContainerDep
) -> rs.RecordingFinishOut:
    """녹화기를 멈췄다: 재생용 파일로 정리한다. 응시를 완료하면 부르지 않아도 정리된다."""
    status = await container.recordings.finish(session_id, source)
    return rs.RecordingFinishOut(
        source=source.value, status="ready" if status.value == "ready" else "processing"
    )


# ── 교수 ────────────────────────────────────────────────────────────────


@professor_router.get("/{session_id}/recordings", response_model=rs.RecordingsOut)
async def list_recordings(session_id: str, container: ContainerDep) -> rs.RecordingsOut:
    """이 응시의 녹화와, 영상 위에 찍을 표시(질문·꼬리질문·손으로 답하기·확인 신호·완료)."""
    return recordings_out(await container.recordings.overview(session_id))


def _byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """`Range` 헤더 → (시작, 끝) 바이트(둘 다 포함). 헤더가 없거나 여러 구간이면 None(전체를 준다).

    맞출 수 없는 구간이면 `ValueError`(416).
    """
    if not header or "," in header:
        return None
    match = _RANGE.fullmatch(header.strip())
    if match is None or not (match[1] or match[2]):
        raise ValueError(header)
    if not match[1]:  # bytes=-N: 끝에서 N바이트
        tail = int(match[2])
        if tail == 0:
            raise ValueError(header)
        return max(0, size - tail), size - 1
    start = int(match[1])
    end = min(int(match[2]), size - 1) if match[2] else size - 1
    if start >= size or end < start:
        raise ValueError(header)
    return start, end


@professor_router.get(
    "/{session_id}/recordings/{source}/media",
    response_class=Response,
    responses={
        200: {"content": {"video/webm": {}, "video/mp4": {}}, "description": "녹화 영상"},
        206: {"description": "요청한 구간(Range)"},
        416: {"description": "맞출 수 없는 Range"},
    },
)
def get_media(
    session_id: str, source: RecordingSource, request: Request, container: ContainerDep
) -> Response:
    """녹화 영상. `Range` 요청을 받아 `<video>`가 원하는 자리로 바로 갈 수 있다."""
    media = container.recordings.media(session_id, source)
    size = media.size_bytes
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "private, no-store"}
    try:
        span = _byte_range(request.headers.get("range"), size)
    except ValueError:
        failure: JSONResponse = problem(
            request,
            status=416,
            code="RANGE_NOT_SATISFIABLE",
            message="영상의 그 구간은 없어요.",
            detail=request.headers.get("range"),
        )
        failure.headers["Content-Range"] = f"bytes */{size}"
        failure.headers["Accept-Ranges"] = "bytes"
        return failure
    start, end = span if span is not None else (0, size - 1)
    length = end - start + 1
    headers["Content-Length"] = str(length)
    if span is not None:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return StreamingResponse(
        media.chunks(start, length),
        status_code=206 if span is not None else 200,
        media_type=media.mime,
        headers=headers,
    )


@professor_router.delete("/{session_id}/recordings", status_code=204)
async def delete_recordings(session_id: str, container: ContainerDep) -> Response:
    """이 응시의 녹화 파일과 기록을 지운다(이미 없어도 204)."""
    await container.recordings.delete(session_id)
    return Response(status_code=204)
