"""응시 녹화의 요청·응답 스키마. 과제·세션·리포트 스키마(`schemas.py`)가 설정 모양을 가져다 쓴다."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.recording import DEFAULT_RETENTION_DAYS, MAX_RETENTION_DAYS, MIN_RETENTION_DAYS

RecordingModeValue = Literal["evidence", "full"]
RecordingSourceValue = Literal["camera", "screen"]
RecordingStatusValue = Literal["recording", "processing", "ready", "failed"]
MarkerKindValue = Literal["question", "follow_up", "tap", "signal", "complete"]


class RecordingSettingsIO(BaseModel):
    """과제의 녹화 방식. 기본은 `evidence`(근거 사진 몇 장 — 지금까지와 같다)."""

    mode: RecordingModeValue = Field(
        default="evidence",
        description="evidence: 근거 사진 몇 장(기본). full: 응시 전체를 영상으로 남긴다(학생 동의 뒤에만)",
    )
    sources: list[RecordingSourceValue] = Field(
        default_factory=list,
        max_length=2,
        description="full일 때 녹화할 대상. camera(정면 카메라+마이크)는 어느 응시 방식에서나, "
        "screen(공유 화면)은 pc_side_camera에서만. evidence면 무시하고 []로 돌려준다",
    )
    retention_days: int = Field(
        default=DEFAULT_RETENTION_DAYS,
        ge=MIN_RETENTION_DAYS,
        le=MAX_RETENTION_DAYS,
        description="녹화를 보관하는 날 수. 지나면 서버가 지운다",
    )


class RecordingConsentIn(BaseModel):
    agreed: Literal[True] = Field(description="학생이 녹화 안내를 읽고 동의했다")


class RecordingConsentOut(BaseModel):
    recording_consent_at: datetime


class RecordingChunkOut(BaseModel):
    source: RecordingSourceValue
    next_seq: int = Field(description="다음에 보낼 조각 번호")
    received_bytes: int = Field(description="이 조각까지 이 대상으로 받은 바이트 수")


class RecordingFinishOut(BaseModel):
    source: RecordingSourceValue
    status: Literal["processing", "ready"]


class RecordingItemOut(BaseModel):
    source: RecordingSourceValue
    status: RecordingStatusValue
    mime: str
    duration_ms: int | None = Field(
        description="정리가 끝나야 안다. ffmpeg가 없는 서버에서는 어림값"
    )
    size_bytes: int
    started_at: datetime = Field(description="녹화기를 시작한 시각(학생 기기 시계)")
    url: str = Field(description="`<video src>`에 그대로 넣는다. 파일이 바뀌면 `v`가 바뀐다")


class RecordingMarkerOut(BaseModel):
    at_ms: int = Field(description="가장 먼저 시작한 녹화의 시작부터 흐른 시간")
    source_offset_ms: dict[str, int] = Field(
        description="대상별 영상 안의 위치. 그 영상이 시작되기 전의 순간이면 그 대상은 빠진다"
    )
    kind: MarkerKindValue
    question_id: str | None
    turn_id: str | None
    label: str
    detail: str | None


class RecordingsOut(BaseModel):
    session_id: str
    mode: RecordingModeValue
    consent_at: datetime | None
    retention_until: datetime | None
    items: list[RecordingItemOut]
    markers: list[RecordingMarkerOut]
