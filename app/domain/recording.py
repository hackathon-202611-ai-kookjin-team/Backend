"""응시 녹화: 과제 설정, 학생 동의, 녹화 트랙(조각을 이어 붙인 영상), 재생 화면의 표시(마커).

기본은 지금까지처럼 근거 사진 몇 장(`evidence`)이다. 교수가 과제에서 전체 녹화(`full`)를 켠 경우에만,
그리고 학생이 동의한 뒤에만 브라우저가 카메라(+마이크)·공유 화면을 녹화해 조각으로 올린다.
녹화는 교수만 보고, 보관 기간이 지나면 지운다. AI는 녹화를 보지 않는다 — 교수가 직접 보고 판단한다.

녹화 한 줄(트랙)은 구간(segment)으로 이루어진다. 구간 하나 = 브라우저 녹화기(MediaRecorder) 한 번.
조각은 구간 안에서 0번부터 순서대로만 붙는다. 학생이 새로고침해 녹화기가 다시 시작되면(0번 조각이
다른 시작 시각으로 온다) 새 구간이 열리고, 마무리할 때 한 파일로 합친다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from app.domain.answer import Attempt, Turn, TurnKind
from app.domain.errors import DomainError, InvalidAssignmentError
from app.domain.exam import ExamMode
from app.domain.session import QuestionProgress, Session

DEFAULT_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 180
ALLOWED_MIME_TYPES = ("video/webm", "video/mp4")


class RecordingMode(StrEnum):
    """evidence: 근거 사진 몇 장(기본, 새로 저장하는 것 없음). full: 응시 전체를 영상으로 남긴다."""

    EVIDENCE = "evidence"
    FULL = "full"


class RecordingSource(StrEnum):
    CAMERA = "camera"  # 정면 카메라 + 마이크
    SCREEN = "screen"  # 공유한 화면


class RecordingStatus(StrEnum):
    RECORDING = "recording"
    PROCESSING = "processing"  # 조각을 한 파일로 정리하는 중
    READY = "ready"
    FAILED = "failed"  # 정리하지 못했다(올라온 조각은 그대로 남아 있다)


# 화면을 공유하는 응시 방식에서만 화면을 녹화할 수 있다. 카메라는 어느 방식에서나 된다.
SCREEN_SHARING_MODES = frozenset({ExamMode.PC_SIDE_CAMERA})


# ── 오류 ────────────────────────────────────────────────────────────────


class RecordingError(DomainError):
    """녹화 규칙 위반의 기반 클래스."""


class RecordingNotEnabledError(RecordingError):
    """이 과제는 전체 녹화를 하지 않거나, 이 대상(카메라·화면)을 녹화하도록 정하지 않았다."""


class RecordingConsentRequiredError(RecordingError):
    """학생이 아직 녹화에 동의하지 않았다."""


class RecordingOutOfOrderError(RecordingError):
    """조각이 건너뛰어 왔다. `expected_seq`부터 다시 보내야 한다."""

    def __init__(self, expected_seq: int) -> None:
        super().__init__(f"{expected_seq}번 조각을 먼저 보내야 합니다")
        self.expected_seq = expected_seq


class RecordingTooLargeError(RecordingError):
    """조각 하나·응시 하나·서버 전체의 녹화 용량 한도를 넘었다."""


class RecordingClosedError(RecordingError):
    """이미 마무리한 녹화에는 조각을 더 붙일 수 없다."""


class RecordingNotFoundError(RecordingError):
    """저장된 녹화가 없다."""


class RecordingUnsupportedTypeError(RecordingError):
    """`video/webm`·`video/mp4`가 아닌 형식이다."""


# ── 과제 설정 ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RecordingSettings:
    """과제마다 교수가 정하는 녹화 방식. 기본은 `evidence`(지금까지와 같다)."""

    mode: RecordingMode = RecordingMode.EVIDENCE
    sources: tuple[RecordingSource, ...] = ()
    retention_days: int = DEFAULT_RETENTION_DAYS

    @property
    def is_full(self) -> bool:
        return self.mode is RecordingMode.FULL

    def records(self, source: RecordingSource) -> bool:
        return self.is_full and source in self.sources

    def checked(self, exam_mode: ExamMode) -> RecordingSettings:
        """규칙에 맞게 다듬은 값. 맞지 않으면 `InvalidAssignmentError`(사용자용 문장)."""
        if not MIN_RETENTION_DAYS <= self.retention_days <= MAX_RETENTION_DAYS:
            raise InvalidAssignmentError(
                f"녹화 보관 기간은 {MIN_RETENTION_DAYS}~{MAX_RETENTION_DAYS}일로 정해 주세요."
            )
        if not self.is_full:
            return RecordingSettings(retention_days=self.retention_days)
        # 순서는 늘 카메라 → 화면, 겹친 값은 하나로
        sources = tuple(source for source in RecordingSource if source in self.sources)
        if not sources:
            raise InvalidAssignmentError(
                "전체 녹화를 켜려면 녹화할 대상(카메라·화면)을 하나 이상 골라 주세요."
            )
        if RecordingSource.SCREEN in sources and exam_mode not in SCREEN_SHARING_MODES:
            raise InvalidAssignmentError(
                "화면 녹화는 화면을 공유하는 응시 방식(PC + 측면 휴대폰)에서만 쓸 수 있어요."
            )
        return RecordingSettings(
            mode=RecordingMode.FULL, sources=sources, retention_days=self.retention_days
        )


# ── 녹화 트랙 ────────────────────────────────────────────────────────────


WEBM_HEAD = b"\x1a\x45\xdf\xa3"  # EBML 머리: WebM 스트림의 첫 4바이트
MP4_HEAD = b"ftyp"  # MP4 파일의 첫 상자 이름(5~8번째 바이트)


def begins_stream(head: bytes) -> bool:
    """조각이 새 영상 스트림의 머리로 시작하나 — 녹화기가 처음 내놓는 조각만 그렇다.

    이런 조각을 앞 조각 뒤에 그대로 붙이면 파일이 깨진다(머리가 중간에 또 나온다). 새 구간으로 받는다.
    """
    return head[:4] == WEBM_HEAD or head[4:8] == MP4_HEAD


@dataclass(slots=True)
class RecordingSegment:
    """녹화기 한 번이 만든 구간. `started_at_ms`는 녹화기를 시작한 시각(클라이언트 시계 epoch ms).

    화면이 시작 시각을 보내지 않았으면(`started_at_estimated`) 서버가 첫 조각을 받기 시작한 시각으로
    어림해 두고, 길이를 알게 되면 "마지막 조각을 받은 때 − 길이"로 고친다(`settle_start`).
    """

    started_at_ms: int
    chunk_sizes: list[int] = field(default_factory=list)  # 받은 조각의 크기(순서대로)
    duration_ms: int | None = None  # 마무리한 뒤에 안다
    merged: bool = False  # 재생용 파일에 이미 합쳤나
    started_at_estimated: bool = False
    last_chunk_at_ms: int | None = None  # 마지막 조각을 받은 시각(서버 시계)
    chunk_digests: list[str] = field(default_factory=list)  # 조각 내용의 지문(재전송인지 가린다)

    @property
    def size_bytes(self) -> int:
        return sum(self.chunk_sizes)

    def settle_start(self) -> None:
        """어림한 시작 시각을 길이로 고친다: 첫 조각은 녹화기를 시작하고 한 조각 간격 뒤에야 온다."""
        if self.started_at_estimated and self.duration_ms and self.last_chunk_at_ms is not None:
            self.started_at_ms = min(self.started_at_ms, self.last_chunk_at_ms - self.duration_ms)


class ChunkAction(StrEnum):
    APPEND = "append"  # 지금 구간 끝에 붙인다
    NEW_SEGMENT = "new_segment"  # 녹화기가 다시 시작됐다: 새 구간을 연다
    DUPLICATE = "duplicate"  # 이미 받은 번호: 내용이 같으면 재전송이다(부른 쪽이 견준다)


@dataclass(slots=True)
class RecordingTrack:
    """한 대상(카메라 또는 화면)의 녹화. 조각 번호(`seq`)는 구간을 넘어 대상 전체에서 0부터 센다."""

    source: RecordingSource
    mime: str
    updated_at: datetime  # 마지막 조각을 받은 시각(보관 기간의 기준)
    segments: list[RecordingSegment] = field(default_factory=list)
    status: RecordingStatus = RecordingStatus.RECORDING
    size_bytes: int = 0  # 지금 디스크에 있는 이 트랙의 크기
    duration_ms: int | None = None
    finished_at: datetime | None = None
    revision: int = 0  # 재생용 파일이 바뀔 때마다 오른다(주소의 캐시 키)
    # 새 녹화기가 0번으로 보냈다가 번호가 맞지 않아 돌려보낸 조각의 시작 시각. 그 조각이 맞는 번호로
    # 다시 올 때는 시각이 붙지 않으므로, 새 구간을 열 때 이 값을 쓴다.
    restart_hint_ms: int | None = None

    @property
    def started_at_ms(self) -> int:
        return self.segments[0].started_at_ms

    @property
    def next_seq(self) -> int:
        return sum(len(segment.chunk_sizes) for segment in self.segments)

    @property
    def received_bytes(self) -> int:
        return sum(segment.size_bytes for segment in self.segments)

    @property
    def is_open(self) -> bool:
        return self.status is RecordingStatus.RECORDING

    @property
    def has_pending_segments(self) -> bool:
        return any(not segment.merged for segment in self.segments)

    def stored(self, seq: int) -> tuple[int, str | None]:
        """이미 받은 `seq`번 조각의 크기와 지문(지문을 남기기 전의 기록이면 None)."""
        for segment in self.segments:
            if seq < len(segment.chunk_sizes):
                digest = segment.chunk_digests[seq] if seq < len(segment.chunk_digests) else None
                return segment.chunk_sizes[seq], digest
            seq -= len(segment.chunk_sizes)
        raise IndexError(seq)

    def plan(
        self,
        seq: int,
        started_at_ms: int | None,
        *,
        begins_stream: bool,
        session_open: bool,
    ) -> ChunkAction:
        """이 조각을 어떻게 할지 정한다. 붙일 수 없으면 왜 안 되는지 예외로 알린다.

        새 구간을 여는 경우: 조각이 새 스트림의 머리로 시작하거나(`begins_stream`), 지금 구간과 다른
        시작 시각이 붙어 왔을 때 — 녹화기가 다시 시작됐다(새로 고침·화면 공유 다시 잡기).
        """
        expected = self.next_seq
        if seq < expected:
            return ChunkAction.DUPLICATE
        # 마무리했고 응시도 끝난 녹화는 다시 열지 않는다
        sealed = not self.is_open and not session_open
        if seq > expected:
            if sealed:
                raise RecordingClosedError("이미 마무리한 녹화입니다")
            raise RecordingOutOfOrderError(expected)
        current = self.segments[-1]
        restarted = begins_stream or (
            started_at_ms is not None and started_at_ms != current.started_at_ms
        )
        if restarted and not sealed:
            return ChunkAction.NEW_SEGMENT
        if not self.is_open:
            raise RecordingClosedError("이미 마무리한 녹화입니다")
        return ChunkAction.APPEND

    def refuse_changed(self, *, session_open: bool) -> RecordingError:
        """이미 받은 번호에 다른 내용이 왔다(새 녹화기가 0번부터 다시 센다): 다음 번호를 알려 준다."""
        if not self.is_open and not session_open:
            return RecordingClosedError("이미 마무리한 녹화입니다")
        return RecordingOutOfOrderError(self.next_seq)

    def open_segment(self, started_at_ms: int | None, arrived_ms: int) -> RecordingSegment:
        """새 구간을 연다. 시작 시각은 화면이 보낸 값 → 돌려보낸 조각에 붙어 있던 값 → 어림(도착 시각)."""
        given = started_at_ms if started_at_ms is not None else self.restart_hint_ms
        segment = RecordingSegment(
            started_at_ms=arrived_ms if given is None else given,
            started_at_estimated=given is None,
        )
        self.segments.append(segment)
        self.restart_hint_ms = None
        self.status = RecordingStatus.RECORDING
        return segment

    def received_through(self, seq: int) -> int:
        """`seq`번 조각까지 받은 바이트 수 — 그 조각에 돌려준 응답과 같다."""
        sizes = [size for segment in self.segments for size in segment.chunk_sizes]
        return sum(sizes[: seq + 1])

    def offset_of(self, at_ms: int) -> int | None:
        """그 시각이 재생용 파일의 몇 ms 지점인가. 그 파일에 없는 순간이면 None.

        재생용 파일에는 합친 구간만 있다(아직 정리 전이면 첫 구간). 구간이 여럿이면 앞 구간들의 길이를
        더한다 — 구간 사이에 녹화가 끊긴 시간은 파일에 없다. 파일이 끝난 뒤의 순간은 파일 끝(`duration_ms`)에
        맞춘다: 구간 길이는 구간마다 따로 잰 값(10ms 단위로 반올림)이라 그 합이 이은 파일의 길이보다
        조금 길 수 있다.
        """
        offset = self._offset_in_segments(at_ms)
        if offset is None or self.duration_ms is None:
            return offset
        return min(offset, self.duration_ms)

    def _offset_in_segments(self, at_ms: int) -> int | None:
        playable = [segment for segment in self.segments if segment.merged] or self.segments[:1]
        if not playable or at_ms < playable[0].started_at_ms:
            return None
        elapsed = 0
        for index, segment in enumerate(self.segments):
            following = self.segments[index + 1] if index + 1 < len(self.segments) else None
            here = following is None or at_ms < following.started_at_ms
            if not any(segment is item for item in playable):
                if here:
                    return None  # 아직 재생용 파일에 합치지 못한 구간
                continue
            if here:
                inside = max(0, at_ms - segment.started_at_ms)
                if segment.duration_ms is not None:
                    inside = min(inside, segment.duration_ms)
                return elapsed + inside
            if segment.duration_ms is None:
                return None  # 앞 구간의 길이를 몰라 뒤 구간의 자리를 정할 수 없다
            elapsed += segment.duration_ms
        return None


@dataclass(slots=True)
class SessionRecording:
    """응시 하나의 녹화 기록: 동의 시각과 대상별 트랙."""

    session_id: str
    consent_at: datetime | None = None
    retention_days: int = DEFAULT_RETENTION_DAYS
    tracks: dict[RecordingSource, RecordingTrack] = field(default_factory=dict)

    @property
    def has_media(self) -> bool:
        return any(track.received_bytes > 0 for track in self.tracks.values())

    @property
    def size_bytes(self) -> int:
        return sum(track.size_bytes for track in self.tracks.values())

    @property
    def started_at_ms(self) -> int | None:
        """가장 먼저 시작한 녹화의 시작 시각 — 재생 화면 시간축의 0점."""
        starts = [track.started_at_ms for track in self.tracks.values() if track.segments]
        return min(starts) if starts else None

    @property
    def retention_until(self) -> datetime | None:
        """이때가 지나면 지운다: 마지막 조각을 받은 때(없으면 동의한 때)부터 `retention_days`일."""
        moments = [track.updated_at for track in self.tracks.values()]
        if self.consent_at is not None:
            moments.append(self.consent_at)
        if not moments:
            return None
        return max(moments) + timedelta(days=self.retention_days)

    def is_expired(self, now: datetime) -> bool:
        until = self.retention_until
        return until is not None and now >= until


# ── 재생 화면의 표시(마커) ────────────────────────────────────────────────


class MarkerKind(StrEnum):
    QUESTION = "question"
    FOLLOW_UP = "follow_up"
    TAP = "tap"
    SIGNAL = "signal"
    COMPLETE = "complete"


RERECORD_SUFFIX = " (다시 녹음)"
COMPLETE_LABEL = "응시 완료"


@dataclass(frozen=True, slots=True)
class Marker:
    """응시 중 한 순간. `at_epoch_ms`는 클라이언트 시계(epoch ms) — 녹화 시작 시각과 같은 시계다."""

    at_epoch_ms: int
    kind: MarkerKind
    label: str
    question_id: str | None = None
    turn_id: str | None = None
    detail: str | None = None


def _epoch_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _attempt_start_ms(attempt: Attempt) -> int:
    """질문이 보인 순간. 화면이 보낸 시각이 없으면 서버가 답을 받은 시각에서 답변 길이를 뺀다."""
    origin = attempt.telemetry.origin_ms
    if origin is not None:
        return origin
    return _epoch_ms(attempt.recorded_at) - int(attempt.duration_sec * 1000)


def _attempt_detail(attempt: Attempt) -> str:
    parts: list[str] = []
    latency = attempt.telemetry.onset_latency_ms
    if latency is not None:
        parts.append(f"말 시작까지 {latency / 1000:.1f}초")
    parts.append(f"답변 {attempt.duration_sec:.0f}초")
    return " · ".join(parts)


def _turn_label(item: QuestionProgress, turn: Turn) -> str:
    order = item.question.order
    if turn.kind is TurnKind.MAIN:
        return f"질문 {order}"
    return f"꼬리질문 {order}-{item.turns.index(turn)}"


def _turn_markers(item: QuestionProgress, turn: Turn) -> list[Marker]:
    kind = MarkerKind.QUESTION if turn.kind is TurnKind.MAIN else MarkerKind.FOLLOW_UP
    label = _turn_label(item, turn)
    if not turn.attempts:
        if turn.kind is TurnKind.MAIN:
            return []  # 아직 보지 않았을 수 있는 질문: 언제 보였는지 모른다
        # 꼬리질문은 만들어지자마자 보인다(답하지 않고 나간 경우)
        return [Marker(_epoch_ms(turn.created_at), kind, label, item.question.id, turn.id)]
    return [
        Marker(
            at_epoch_ms=_attempt_start_ms(attempt),
            kind=kind,
            label=label + (RERECORD_SUFFIX if attempt.is_rerecord else ""),
            question_id=item.question.id,
            turn_id=turn.id,
            detail=_attempt_detail(attempt),
        )
        for attempt in turn.attempts
    ]


def _tap_marker(item: QuestionProgress) -> Marker | None:
    """손으로 답하기는 그 질문의 마지막 답을 받은 직후에 뜬다(뜬 시각은 따로 남기지 않는다)."""
    result = item.tap_result
    answered = [turn.latest for turn in item.turns if turn.latest is not None]
    if result is None or not answered:
        return None
    detail = f"{result.elapsed_ms / 1000:.1f}초 걸림" + (" · 시간 초과" if result.timed_out else "")
    return Marker(
        at_epoch_ms=_epoch_ms(max(attempt.recorded_at for attempt in answered)),
        kind=MarkerKind.TAP,
        label=f"손으로 답하기 {item.question.order}",
        question_id=item.question.id,
        detail=detail,
    )


def _signal_markers(session: Session, turn_starts: dict[str, int]) -> list[Marker]:
    if session.report is None:
        return []
    integrity = session.report.integrity
    owned = [(q.question_id, signal) for q in integrity.questions for signal in q.signals]
    markers: list[Marker] = []
    for question_id, signal in [*owned, *((None, s) for s in integrity.session_signals)]:
        # 근거 시각이 없는 신호는 그 답변이 시작된 자리에 둔다
        at_ms = signal.at_ms if signal.at_ms is not None else turn_starts.get(signal.turn_id or "")
        if at_ms is None:
            continue
        markers.append(
            Marker(
                at_epoch_ms=at_ms,
                kind=MarkerKind.SIGNAL,
                label=signal.label_ko,
                question_id=question_id,
                turn_id=signal.turn_id,
                detail=signal.detail_ko,
            )
        )
    return markers


def session_markers(session: Session) -> list[Marker]:
    """응시의 실제 시각으로 만든 표시(시간순): 질문·꼬리질문·손으로 답하기·확인 신호·완료."""
    markers: list[Marker] = []
    turn_starts: dict[str, int] = {}
    for item in session.questions:
        for turn in item.turns:
            found = _turn_markers(item, turn)
            if found:
                turn_starts[turn.id] = found[-1].at_epoch_ms  # 평가에 쓰는 마지막 시도
            markers.extend(found)
        tap = _tap_marker(item)
        if tap is not None:
            markers.append(tap)
    markers.extend(_signal_markers(session, turn_starts))
    if session.completed_at is not None:
        markers.append(Marker(_epoch_ms(session.completed_at), MarkerKind.COMPLETE, COMPLETE_LABEL))
    return sorted(markers, key=lambda marker: marker.at_epoch_ms)
