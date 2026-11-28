"""응시 녹화: 스키마 ↔ 도메인."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.exceptions import RequestValidationError

from app.api import recording_schemas as rs
from app.api import schemas as s
from app.application.use_cases.recordings import PlacedMarker, RecordingOverview
from app.domain.exam import ExamMode
from app.domain.recording import (
    SCREEN_SHARING_MODES,
    RecordingMode,
    RecordingSettings,
    RecordingSource,
    RecordingTrack,
)


def recording_settings_out(settings: RecordingSettings) -> rs.RecordingSettingsIO:
    return rs.RecordingSettingsIO(
        mode=settings.mode.value,
        sources=[source.value for source in settings.sources],
        retention_days=settings.retention_days,
    )


def session_with_recording(
    out: s.SessionOut, settings: RecordingSettings, consent_at: datetime | None
) -> s.SessionOut:
    """세션 응답에 녹화 방식과 동의 시각을 싣는다(학생 화면이 안내·동의·녹화 시작에 쓴다)."""
    return out.model_copy(
        update={
            "recording": recording_settings_out(settings),
            "recording_consent_at": consent_at,
        }
    )


def _field_error(field: str, message: str) -> RequestValidationError:
    return RequestValidationError(
        [{"loc": ["body", "recording", field], "msg": message, "type": "value_error"}]
    )


def recording_settings_in(body: rs.RecordingSettingsIO, exam_mode: ExamMode) -> RecordingSettings:
    """요청의 녹화 설정. 응시 방식과 맞지 않으면 다른 입력 오류처럼 422(필드 위치와 함께)."""
    sources = tuple(RecordingSource(value) for value in body.sources)
    if body.mode == "full" and not sources:
        raise _field_error(
            "sources", "전체 녹화를 켜려면 녹화할 대상(카메라·화면)을 하나 이상 골라 주세요."
        )
    if (
        body.mode == "full"
        and RecordingSource.SCREEN in sources
        and exam_mode not in SCREEN_SHARING_MODES
    ):
        raise _field_error(
            "sources", "화면 녹화는 화면을 공유하는 응시 방식(pc_side_camera)에서만 쓸 수 있어요."
        )
    return RecordingSettings(
        mode=RecordingMode(body.mode), sources=sources, retention_days=body.retention_days
    ).checked(exam_mode)


def media_url(session_id: str, track: RecordingTrack) -> str:
    version = f"{track.revision}-{track.size_bytes}"
    return f"/api/sessions/{session_id}/recordings/{track.source.value}/media?v={version}"


def _item_out(session_id: str, track: RecordingTrack) -> rs.RecordingItemOut:
    return rs.RecordingItemOut(
        source=track.source.value,
        status=track.status.value,
        mime=track.mime,
        duration_ms=track.duration_ms,
        size_bytes=track.size_bytes,
        started_at=datetime.fromtimestamp(track.started_at_ms / 1000, tz=UTC),
        url=media_url(session_id, track),
    )


def _marker_out(placed: PlacedMarker) -> rs.RecordingMarkerOut:
    marker = placed.marker
    return rs.RecordingMarkerOut(
        at_ms=placed.at_ms,
        source_offset_ms={
            source.value: offset for source, offset in placed.source_offset_ms.items()
        },
        kind=marker.kind.value,
        question_id=marker.question_id,
        turn_id=marker.turn_id,
        label=marker.label,
        detail=marker.detail,
    )


def recordings_out(overview: RecordingOverview) -> rs.RecordingsOut:
    recording = overview.recording
    tracks = [track for track in overview.tracks if track.segments]
    return rs.RecordingsOut(
        session_id=overview.session_id,
        mode=overview.settings.mode.value,
        consent_at=recording.consent_at if recording else None,
        retention_until=recording.retention_until if recording else None,
        items=[_item_out(overview.session_id, track) for track in tracks],
        markers=[_marker_out(placed) for placed in overview.markers],
    )
