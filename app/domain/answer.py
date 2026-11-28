"""턴(본 질문 1개 + 꼬리질문 최대 2개)과 녹음 시도, 클라이언트 타이밍 정보."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from statistics import pstdev

from app.domain.errors import (
    AnswerTooLongError,
    EmptyAnswerError,
    InvalidTelemetryError,
)

RERECORD_LABEL = "질문을 이미 본 뒤 다시 녹음"
# 전사본이 서버 음성 인식이 아니라 학생 기기(브라우저)의 받아쓰기에서 왔다(서버 인식이 없거나 실패함).
DEVICE_TRANSCRIPT_LABEL = "기기 받아쓰기 사용"
MAX_SEGMENTS = 600
MAX_VISIBILITY_EVENTS = 200


class AnswerChannel(StrEnum):
    """답변이 들어온 경로. 실서비스는 음성만 허용하고, 타이핑은 체험·대체 모드 전용이다."""

    VOICE = "voice"
    TYPED = "typed"


class TurnKind(StrEnum):
    MAIN = "main"
    FOLLOW_UP = "follow_up"


@dataclass(frozen=True, slots=True)
class AnswerRules:
    """질문마다 적용되는 규칙.

    - 본 질문 90초, 꼬리질문 60초(+짧은 유예), 손으로 답하기 20초
    - 꼬리질문은 최소 1개(항상), 첫 꼬리 답이 모호·불일치하거나 질문의 핵심이 아직 안 나왔으면
      1개 더 — 최대 2개
    - 재녹음은 질문당 1번(기술 문제 대비). 두 시도 모두 남고 리포트에 표시된다.
    """

    main_time_limit_sec: int = 90
    follow_up_time_limit_sec: int = 60
    grace_sec: float = 3.0
    max_rerecords_per_question: int = 1
    min_follow_ups: int = 1
    max_follow_ups: int = 2
    tap_time_limit_sec: int = 20

    def time_limit(self, kind: TurnKind) -> int:
        return self.main_time_limit_sec if kind is TurnKind.MAIN else self.follow_up_time_limit_sec

    def check_duration(self, kind: TurnKind, duration_sec: float) -> None:
        limit = self.time_limit(kind)
        if duration_sec < 0:
            raise AnswerTooLongError("답변 길이는 음수일 수 없습니다")
        if duration_sec > limit + self.grace_sec:
            raise AnswerTooLongError(
                f"답변 길이 {duration_sec:.1f}초가 제한 {limit}초를 넘었습니다"
            )


@dataclass(frozen=True, slots=True)
class VisibilityEvent:
    type: str  # "hidden" | "visible"
    at_ms: int


@dataclass(frozen=True, slots=True)
class InterjectionShown:
    """클라이언트가 끼어들기 질문을 띄운 시각."""

    id: str
    at_ms: int


@dataclass(frozen=True, slots=True)
class ClientTelemetry:
    """클라이언트가 보낸 타이밍. 모든 *_ms 값은 같은 클라이언트 시계(epoch ms) 기준이다.

    질문이 보이는 순간 녹음이 바로 시작되므로(읽기 시간 없음), `speech_onset_ms - shown_at_ms`가
    곧 '질문을 보고 말을 시작하기까지 걸린 시간'이다.
    """

    shown_at_ms: int | None = None
    record_started_ms: int | None = None
    speech_onset_ms: int | None = None
    speech_segments: tuple[tuple[int, int], ...] = ()
    visibility_events: tuple[VisibilityEvent, ...] = ()
    interjections_shown: tuple[InterjectionShown, ...] = ()

    def __post_init__(self) -> None:
        for name in ("shown_at_ms", "record_started_ms", "speech_onset_ms"):
            value = getattr(self, name)
            if value is not None and value < 0:
                raise InvalidTelemetryError(f"{name}는 0 이상이어야 합니다")
        if len(self.speech_segments) > MAX_SEGMENTS:
            raise InvalidTelemetryError("speech_segments가 너무 많습니다")
        previous_end = -1
        for start, end in self.speech_segments:
            if start < 0 or end < start:
                raise InvalidTelemetryError("speech_segments는 [시작, 끝] 순서여야 합니다")
            if start < previous_end:
                raise InvalidTelemetryError("speech_segments는 시간 순으로 겹치지 않아야 합니다")
            previous_end = end
        if len(self.visibility_events) > MAX_VISIBILITY_EVENTS:
            raise InvalidTelemetryError("visibility_events가 너무 많습니다")
        for event in self.visibility_events:
            if event.type not in ("hidden", "visible") or event.at_ms < 0:
                raise InvalidTelemetryError("visibility_events 형식이 잘못되었습니다")
        if len(self.interjections_shown) > 10:
            raise InvalidTelemetryError("interjections_shown이 너무 많습니다")
        for shown in self.interjections_shown:
            if shown.at_ms < 0 or not shown.id:
                raise InvalidTelemetryError("interjections_shown 형식이 잘못되었습니다")

    @property
    def is_empty(self) -> bool:
        return (
            self.shown_at_ms is None
            and self.record_started_ms is None
            and self.speech_onset_ms is None
            and not self.speech_segments
            and not self.visibility_events
            and not self.interjections_shown
        )

    @property
    def has_speech_timing(self) -> bool:
        return self.speech_onset_ms is not None or bool(self.speech_segments)

    @property
    def origin_ms(self) -> int | None:
        """타임라인의 0점(질문이 보인 순간, 없으면 녹음 시작)."""
        return self.shown_at_ms if self.shown_at_ms is not None else self.record_started_ms

    @property
    def onset_latency_ms(self) -> int | None:
        """질문을 보고 첫 발화까지 걸린 시간."""
        onset = self.speech_onset_ms
        if onset is None and self.speech_segments:
            onset = self.speech_segments[0][0]
        origin = self.origin_ms
        if onset is None or origin is None:
            return None
        return max(0, onset - origin)

    @property
    def speech_ms(self) -> int:
        return sum(end - start for start, end in self.speech_segments)

    @property
    def internal_pauses_ms(self) -> list[int]:
        """발화 구간 사이의 쉼(첫 발화 전 침묵은 제외)."""
        segs = self.speech_segments
        return [segs[i + 1][0] - segs[i][1] for i in range(len(segs) - 1)]

    @property
    def pause_ratio(self) -> float | None:
        """발화 구간 전체(첫 발화~마지막 발화) 중 쉼이 차지하는 비율. 낭독일수록 낮다."""
        if len(self.speech_segments) < 1:
            return None
        span = self.speech_segments[-1][1] - self.speech_segments[0][0]
        if span <= 0:
            return None
        return sum(self.internal_pauses_ms) / span

    @property
    def segment_uniformity(self) -> float | None:
        """발화 구간 길이의 변동계수(낮을수록 고르게 읽음)."""
        lengths = [end - start for start, end in self.speech_segments]
        if len(lengths) < 3:
            return None
        mean = sum(lengths) / len(lengths)
        return pstdev(lengths) / mean if mean else None

    @property
    def end_ms(self) -> int | None:
        """마지막 발화가 끝난 시각(클라이언트 시계)."""
        return self.speech_segments[-1][1] if self.speech_segments else None

    def hidden_intervals(self, until_ms: int | None = None) -> list[tuple[int, int]]:
        """화면을 벗어나 있던 구간들(hidden → visible)."""
        intervals: list[tuple[int, int]] = []
        hidden_at: int | None = None
        for event in sorted(self.visibility_events, key=lambda e: e.at_ms):
            if event.type == "hidden" and hidden_at is None:
                hidden_at = event.at_ms
            elif event.type == "visible" and hidden_at is not None:
                intervals.append((hidden_at, event.at_ms))
                hidden_at = None
        if hidden_at is not None:
            intervals.append((hidden_at, until_ms if until_ms is not None else hidden_at))
        return intervals


@dataclass(frozen=True, slots=True)
class Attempt:
    """한 번의 녹음(또는 타이핑). 재녹음해도 두 시도가 모두 남고, 평가는 마지막 시도로 한다."""

    number: int
    transcript: str
    duration_sec: float
    channel: AnswerChannel
    recorded_at: datetime
    telemetry: ClientTelemetry = field(default_factory=ClientTelemetry)
    audio_id: str | None = None  # 음성으로 답한 경우 원본 오디오 저장 키(교수 재생용)
    # 전사본이 학생 기기의 받아쓰기에서 왔나(서버 음성 인식이 없거나 실패). 녹음은 그대로 보관한다.
    from_device_transcript: bool = False
    # 클라이언트가 녹음마다 붙인 id. 같은 id가 다시 오면 같은 답의 재전송이다(재녹음으로 세지 않는다).
    client_attempt_id: str | None = None

    def __post_init__(self) -> None:
        if not self.transcript.strip():
            raise EmptyAnswerError("답변 내용이 비어 있습니다")

    @property
    def is_rerecord(self) -> bool:
        return self.number > 1

    @property
    def label(self) -> str | None:
        """교수에게 보일 표시: 재녹음, 기기 받아쓰기(둘 다면 " · "로 잇는다)."""
        marks = [
            *([RERECORD_LABEL] if self.is_rerecord else []),
            *([DEVICE_TRANSCRIPT_LABEL] if self.from_device_transcript else []),
        ]
        return " · ".join(marks) or None


@dataclass(slots=True)
class Turn:
    """질문 안의 한 차례 문답. 꼬리질문은 학생이 방금 한 말에서 만들어진다."""

    id: str
    kind: TurnKind
    prompt: str
    time_limit_sec: int
    created_at: datetime
    attempts: list[Attempt] = field(default_factory=list)
    reason: str | None = None  # 꼬리질문이면 왜 이어 물었나(한 줄, 교수용)

    @property
    def latest(self) -> Attempt | None:
        return self.attempts[-1] if self.attempts else None

    @property
    def is_answered(self) -> bool:
        return bool(self.attempts)
