"""응시 녹화: 동의 → 조각 올리기 → 마무리 → 교수 재생(표시 포함) → 삭제·보관 기간.

녹화는 과제가 전체 녹화(`full`)이고 학생이 동의했을 때만 받는다. 조각은 디스크에 바로 흘려 적고,
응시가 끝나면(또는 학생이 마무리를 부르면) 재생용 파일 하나로 정리한다. 같은 응시의 조각·마무리·삭제는
한 번에 하나씩만 돈다(응시마다 잠금).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from app.application.errors import AssignmentNotFoundError, SessionNotFoundError
from app.application.ports import AssignmentRepository, Clock, SessionRepository, StartRegistry
from app.application.recording_ports import ChunkWriter, RecordingMedia, RecordingStore
from app.domain.recording import (
    ALLOWED_MIME_TYPES,
    ChunkAction,
    Marker,
    RecordingConsentRequiredError,
    RecordingNotEnabledError,
    RecordingNotFoundError,
    RecordingOutOfOrderError,
    RecordingSettings,
    RecordingSource,
    RecordingStatus,
    RecordingTooLargeError,
    RecordingTrack,
    RecordingUnsupportedTypeError,
    SessionRecording,
    begins_stream,
    session_markers,
)
from app.domain.session import Session, SessionStatus

logger = logging.getLogger(__name__)

PURGE_INTERVAL = timedelta(hours=1)
# 형식을 적지 않은 조각(이어 붙이는 조각)은 그 녹화의 형식으로 본다
UNSPECIFIED_MIME_TYPES = frozenset({"", "application/octet-stream"})
MP4_BOX_NAMES = frozenset({b"ftyp", b"styp", b"moov", b"moof"})


@dataclass(frozen=True, slots=True)
class RecordingLimits:
    max_chunk_bytes: int = 8_000_000
    max_session_bytes: int = 400_000_000
    max_total_bytes: int = 20_000_000_000


@dataclass(frozen=True, slots=True)
class ChunkCommand:
    session_id: str
    source: RecordingSource
    seq: int
    started_at_ms: int | None
    content_type: str
    content_length: int | None = None


@dataclass(frozen=True, slots=True)
class ChunkReceipt:
    source: RecordingSource
    next_seq: int
    received_bytes: int
    duplicate: bool = False  # 이미 받은 조각을 다시 보냈다(붙이지 않았다)


@dataclass(frozen=True, slots=True)
class PlacedMarker:
    marker: Marker
    at_ms: int  # 가장 먼저 시작한 녹화의 시작부터 흐른 시간
    source_offset_ms: dict[RecordingSource, int]


@dataclass(frozen=True, slots=True)
class RecordingOverview:
    session_id: str
    settings: RecordingSettings
    recording: SessionRecording | None
    markers: tuple[PlacedMarker, ...]

    @property
    def tracks(self) -> tuple[RecordingTrack, ...]:
        if self.recording is None:
            return ()
        return tuple(
            self.recording.tracks[s] for s in RecordingSource if s in self.recording.tracks
        )


@dataclass(frozen=True, slots=True)
class _Context:
    settings: RecordingSettings
    session: Session | None  # 아직 질문을 만드는 중인 접수면 None

    @property
    def open(self) -> bool:
        return self.session is None or self.session.status is not SessionStatus.COMPLETED


def base_mime(content_type: str) -> str:
    """`video/webm;codecs=vp9,opus` → `video/webm`."""
    return content_type.split(";", maxsplit=1)[0].strip().lower()


def sniff_mime(head: bytes) -> str:
    """조각의 앞머리로 형식을 가린다: MP4는 5~8번째 바이트가 상자 이름(`ftyp` 등), 그 밖은 WebM."""
    return "video/mp4" if head[4:8] in MP4_BOX_NAMES else "video/webm"


def _epoch_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def _digest() -> Any:
    """조각 내용의 지문(재전송인지 가리는 용도 — 기록 파일이 커지지 않게 짧게)."""
    return hashlib.blake2b(digest_size=12)


async def _same_bytes(
    body: AsyncIterator[bytes], size: int, digest: str | None, content_length: int | None
) -> bool:
    """본문이 저장된 조각과 같은가(길이와 지문). 길이가 다르면 다 읽지 않고 끝낸다."""
    if content_length is not None and content_length != size:
        return False
    seen = 0
    current = _digest()
    async for block in body:
        seen += len(block)
        if seen > size:
            return False
        current.update(block)
    return seen == size and (digest is None or current.hexdigest() == digest)


async def _peek(body: AsyncIterator[bytes]) -> tuple[bytes, AsyncIterator[bytes]]:
    """본문의 앞머리(8바이트 이상)를 미리 읽고, 읽은 것부터 다시 흘려 주는 본문을 돌려준다."""
    head = b""
    async for block in body:
        head += block
        if len(head) >= 8:
            break

    async def replay() -> AsyncIterator[bytes]:
        if head:
            yield head
        async for block in body:
            yield block

    return head, replay()


def pending_recording_settings(
    starts: StartRegistry,
) -> Callable[[str], RecordingSettings | None]:
    """아직 질문을 만드는 중인 접수(비동기 시작)의 녹화 방식을 찾는 함수. 그런 접수가 없으면 None을 준다."""

    def lookup(session_id: str) -> RecordingSettings | None:
        pending = starts.pending(session_id)
        if pending is None:
            return None
        assignment = pending.command.assignment
        return assignment.recording if assignment else RecordingSettings()

    return lookup


def place_markers(recording: SessionRecording, markers: list[Marker]) -> tuple[PlacedMarker, ...]:
    """표시의 시각을 영상 안의 위치로 바꾼다. 녹화가 없으면 둘 자리가 없다."""
    origin = recording.started_at_ms
    if origin is None:
        return ()
    placed: list[PlacedMarker] = []
    for marker in markers:
        offsets: dict[RecordingSource, int] = {}
        for source in RecordingSource:
            track = recording.tracks.get(source)
            offset = track.offset_of(marker.at_epoch_ms) if track and track.segments else None
            if offset is not None:
                offsets[source] = offset
        placed.append(
            PlacedMarker(
                marker=marker, at_ms=max(0, marker.at_epoch_ms - origin), source_offset_ms=offsets
            )
        )
    return tuple(placed)


class RecordingService:
    def __init__(
        self,
        *,
        sessions: SessionRepository,
        assignments: AssignmentRepository,
        store: RecordingStore,
        clock: Clock,
        limits: RecordingLimits | None = None,
        auto_finish_sec: float = 600.0,
        pending_settings: Callable[[str], RecordingSettings | None] | None = None,
    ) -> None:
        """`pending_settings`는 아직 세션이 되지 않은 접수(비동기 시작)의 녹화 설정을 알려 준다
        (그런 접수가 없으면 None) — 질문을 만드는 동안에도 동의하고 녹화를 시작할 수 있게."""
        self._sessions = sessions
        self._assignments = assignments
        self._store = store
        self._clock = clock
        self._limits = limits or RecordingLimits()
        # 마무리(finish)가 끝내 오지 않은 녹화: 조각이 이만큼 오지 않으면 교수가 볼 때 서버가 정리한다
        self._auto_finish = timedelta(seconds=max(0.0, auto_finish_sec))
        self._pending_settings = pending_settings
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._last_purge: datetime | None = None

    # ── 설정·동의 ─────────────────────────────────────────────────────────
    def settings_for(self, assignment_id: str | None) -> RecordingSettings:
        """그 과제의 녹화 방식. 과제 없이 연 세션은 기본(근거 사진 몇 장)."""
        if assignment_id is None:
            return RecordingSettings()
        try:
            return self._assignments.get(assignment_id).recording
        except AssignmentNotFoundError:
            return RecordingSettings()

    def session_state(
        self, session_id: str, assignment_id: str | None
    ) -> tuple[RecordingSettings, datetime | None]:
        """세션 응답에 실을 것: 녹화 방식과 학생이 동의한 시각(전체 녹화가 아니면 기록을 읽지 않는다)."""
        settings = self.settings_for(assignment_id)
        if not settings.is_full:
            return settings, None
        recording = self._store.get(session_id)
        return settings, recording.consent_at if recording else None

    async def consent(self, session_id: str) -> datetime:
        """학생이 녹화에 동의했다. 다시 불러도 처음 동의한 시각을 돌려준다."""
        context = self._context(session_id)
        if not context.settings.is_full:
            raise RecordingNotEnabledError("이 과제는 전체 녹화를 하지 않습니다")
        self._purge_if_due()
        async with self._lock(session_id):
            recording = self._store.get(session_id) or SessionRecording(session_id=session_id)
            if recording.consent_at is None:
                recording.consent_at = self._clock.now()
                recording.retention_days = context.settings.retention_days
                self._store.save(recording)
                logger.info("녹화 동의 session=%s", session_id)
            return recording.consent_at

    # ── 조각 ──────────────────────────────────────────────────────────────
    async def append_chunk(self, command: ChunkCommand, body: AsyncIterator[bytes]) -> ChunkReceipt:
        context = self._context(command.session_id)
        source = command.source
        if not context.settings.records(source):
            raise RecordingNotEnabledError("이 과제는 이 대상을 녹화하지 않습니다")
        self._purge_if_due()
        arrived_ms = _epoch_ms(self._clock.now())
        async with self._lock(command.session_id):
            recording = self._store.get(command.session_id)
            if recording is None or recording.consent_at is None:
                raise RecordingConsentRequiredError("학생이 아직 녹화에 동의하지 않았습니다")
            track = recording.tracks.get(source)
            if track is not None and command.seq < track.next_seq:
                return await self._resent(recording, track, command, body, open_=context.open)
            if track is None and command.seq != 0:
                raise RecordingOutOfOrderError(0)
            head, body = await _peek(body)
            opening = track is None or ChunkAction.NEW_SEGMENT is track.plan(
                command.seq,
                command.started_at_ms,
                begins_stream=begins_stream(head),
                session_open=context.open,
            )
            mime = self._mime(command.content_type, head, track)
            limit = self._room(recording, command.content_length)
            index = len(track.segments) - (0 if opening else 1) if track else 0
            offset = 0 if opening or track is None else track.segments[-1].size_bytes
            written, digest = await self._write(
                self._store.open_chunk(command.session_id, source, index, mime, offset), body, limit
            )
            now = self._clock.now()
            if track is None:
                track = recording.tracks[source] = RecordingTrack(
                    source=source, mime=mime, updated_at=now
                )
            if opening:
                track.open_segment(command.started_at_ms, arrived_ms)
            segment = track.segments[-1]
            segment.chunk_sizes.append(written)
            segment.chunk_digests.append(digest)
            segment.last_chunk_at_ms = _epoch_ms(now)
            track.size_bytes += written
            track.updated_at = now
            self._store.save(recording)
            return ChunkReceipt(
                source=source, next_seq=track.next_seq, received_bytes=track.received_bytes
            )

    async def _resent(
        self,
        recording: SessionRecording,
        track: RecordingTrack,
        command: ChunkCommand,
        body: AsyncIterator[bytes],
        *,
        open_: bool,
    ) -> ChunkReceipt:
        """이미 받은 번호가 또 왔다. 내용이 저장된 것과 같을 때만 재전송으로 보고 그때와 같은 답을 준다.

        내용이 다르면 새 녹화기가 0번부터 다시 세는 것이다(새로 고침): 조용히 버리지 않고, 다음에 보낼
        번호를 알려 준다(`RECORDING_OUT_OF_ORDER` + `expected_seq`). 화면은 같은 조각을 그 번호로 다시 보낸다.
        """
        size, digest = track.stored(command.seq)
        if await _same_bytes(body, size, digest, command.content_length):
            return ChunkReceipt(
                source=track.source,
                next_seq=command.seq + 1,
                received_bytes=track.received_through(command.seq),
                duplicate=True,
            )
        given = command.started_at_ms
        if given is not None and given != track.segments[-1].started_at_ms:
            # 다시 보낼 때는 시작 시각이 붙지 않는다: 새 구간이 쓸 수 있게 적어 둔다
            track.restart_hint_ms = given
            self._store.save(recording)
        raise track.refuse_changed(session_open=open_)

    @staticmethod
    def _mime(content_type: str, head: bytes, track: RecordingTrack | None) -> str:
        """이 녹화의 형식은 첫 조각이 정한다(`;codecs=…`는 무시). 형식을 적지 않았으면 앞머리로 가린다."""
        mime = base_mime(content_type)
        if track is None:
            if mime in UNSPECIFIED_MIME_TYPES:
                return sniff_mime(head)
            if mime not in ALLOWED_MIME_TYPES:
                raise RecordingUnsupportedTypeError(f"지원하지 않는 녹화 형식입니다({mime})")
            return mime
        if mime in ALLOWED_MIME_TYPES and mime != track.mime:  # WebM 녹화에 MP4 조각(또는 반대)
            raise RecordingUnsupportedTypeError(
                f"이 녹화는 {track.mime}인데 {mime} 조각이 왔습니다"
            )
        return track.mime

    def _room(self, recording: SessionRecording, content_length: int | None) -> int:
        """이번 조각에 쓸 수 있는 바이트 수. 남은 자리가 없으면 `RecordingTooLargeError`."""
        limits = self._limits
        session_left = limits.max_session_bytes - recording.size_bytes
        total_left = limits.max_total_bytes - self._store.total_bytes()
        if total_left <= 0:
            logger.warning(
                "녹화 저장 공간 한도(%d바이트)에 닿아 새 조각을 받지 않습니다 session=%s",
                limits.max_total_bytes,
                recording.session_id,
            )
            raise RecordingTooLargeError("서버의 녹화 저장 공간이 가득 찼습니다")
        if session_left <= 0:
            raise RecordingTooLargeError("이 응시의 녹화 용량 한도를 넘었습니다")
        room = min(limits.max_chunk_bytes, session_left, total_left)
        if content_length is not None and content_length > room:
            raise RecordingTooLargeError(f"조각이 너무 큽니다(남은 자리 {room}바이트)")
        return room

    @staticmethod
    async def _write(
        writer: ChunkWriter, body: AsyncIterator[bytes], limit: int
    ) -> tuple[int, str]:
        """본문을 흘려 적는다. 적은 바이트 수와 내용의 지문을 돌려준다."""
        written = 0
        digest = _digest()
        try:
            async for block in body:
                written += len(block)
                if written > limit:
                    raise RecordingTooLargeError(f"조각이 너무 큽니다(남은 자리 {limit}바이트)")
                writer.write(block)
                digest.update(block)
        except BaseException:
            writer.abort()
            raise
        return writer.commit(), digest.hexdigest()

    # ── 마무리 ────────────────────────────────────────────────────────────
    async def finish(self, session_id: str, source: RecordingSource) -> RecordingStatus:
        """학생 화면이 녹화기를 멈추고 부른다. 정리가 오래 걸리면 뒤에서 하고 `processing`을 돌려준다."""
        context = self._context(session_id)
        if not context.settings.records(source):
            raise RecordingNotEnabledError("이 과제는 이 대상을 녹화하지 않습니다")
        async with self._lock(session_id):
            recording = self._store.get(session_id)
            track = recording.tracks.get(source) if recording else None
            if recording is None or track is None:
                raise RecordingNotFoundError("올라온 녹화가 없습니다")
            if not self._needs_finalizing(track):
                return RecordingStatus.READY
            if self._store.remux_available:
                track.status = RecordingStatus.PROCESSING
                self._store.save(recording)
            else:  # 다시 정리하지 않으면 이름만 바꾸면 된다: 바로 끝낸다
                done = await asyncio.to_thread(
                    self._store.finalize, session_id, source, self._clock.now()
                )
                if done.status is not RecordingStatus.READY:
                    raise RuntimeError(f"녹화를 정리하지 못했습니다 session={session_id}")
                return RecordingStatus.READY
        self._spawn(self._finalize, session_id, source)
        return RecordingStatus.PROCESSING

    async def _finalize_all(self, session_id: str) -> None:
        """정리하다 멈췄거나 오래 멈춘 대상을 정리한다(아직 조각이 오는 대상은 건드리지 않는다)."""
        recording = self._store.get(session_id)
        for track in list(recording.tracks.values()) if recording else []:
            if self._due(track):
                await self._finalize(session_id, track.source)

    def _due(self, track: RecordingTrack) -> bool:
        """켤 때 정리할 녹화: 정리하다 멈췄거나, 오래 멈췄거나, 잇지 못한 구간이 남았다(ffmpeg가 생겼을 수 있다)."""
        unjoined = track.status is RecordingStatus.READY and track.has_pending_segments
        return (
            track.status is RecordingStatus.PROCESSING
            or self._abandoned(track)
            or (unjoined and self._store.remux_available)
        )

    async def _finalize(self, session_id: str, source: RecordingSource) -> None:
        async with self._lock(session_id):
            recording = self._store.get(session_id)
            track = recording.tracks.get(source) if recording else None
            if track is None or not self._needs_finalizing(track):
                return
            began = time.perf_counter()
            done = await asyncio.to_thread(
                self._store.finalize, session_id, source, self._clock.now()
            )
            logger.info(
                "녹화 정리 session=%s source=%s status=%s size=%d duration_ms=%s 걸린 시간=%.2f초",
                session_id,
                source.value,
                done.status.value,
                done.size_bytes,
                done.duration_ms,
                time.perf_counter() - began,
            )

    @staticmethod
    def _needs_finalizing(track: RecordingTrack) -> bool:
        return track.status is not RecordingStatus.READY or track.has_pending_segments

    def _abandoned(self, track: RecordingTrack) -> bool:
        """마무리를 부르지 않은 채 조각이 오래(`auto_finish_sec`) 오지 않았나.

        응시 완료는 녹화를 닫지 않는다 — 마지막 조각과 마무리 요청은 완료 뒤에 온다. 학생이 창을 닫아
        마무리가 끝내 오지 않으면 이때 서버가 스스로 정리한다.
        """
        unfinished = track.status in (RecordingStatus.RECORDING, RecordingStatus.PROCESSING)
        return unfinished and self._clock.now() - track.updated_at >= self._auto_finish

    async def _finalize_due(self, session_id: str, recording: SessionRecording) -> None:
        """교수가 볼 때: 오래 멈춘 녹화가 아직 정리되지 않았으면 지금 정리한다."""
        for track in list(recording.tracks.values()):
            if self._abandoned(track):
                await self._finalize(session_id, track.source)

    # ── 교수: 목록·재생·삭제 ────────────────────────────────────────────────
    async def overview(self, session_id: str) -> RecordingOverview:
        session = self._sessions.get(session_id)
        settings = self.settings_for(session.assignment_id)
        self._purge_if_due()
        recording = self._store.get(session_id)
        if recording is not None and recording.tracks:
            await self._finalize_due(session.id, recording)
            recording = self._store.get(session_id)
        markers = place_markers(recording, session_markers(session)) if recording else ()
        return RecordingOverview(
            session_id=session.id, settings=settings, recording=recording, markers=markers
        )

    def available(self, session_id: str) -> bool:
        """리포트에 "녹화 보기"를 띄울지: 재생할 영상이 하나라도 있나."""
        recording = self._store.get(session_id)
        return recording is not None and recording.has_media

    def media(self, session_id: str, source: RecordingSource) -> RecordingMedia:
        session = self._sessions.get(session_id)
        self._purge_if_due()
        found = self._store.media(session.id, source)
        if found is None:
            raise RecordingNotFoundError("저장된 녹화가 없습니다")
        return found

    async def delete(self, session_id: str) -> None:
        """교수가 지운다: 파일과 기록(동의 시각 포함) 모두. 이미 없어도 그대로 끝난다."""
        session = self._sessions.get(session_id)
        async with self._lock(session.id):
            self._store.delete(session.id)
        logger.info("녹화 삭제 session=%s", session.id)

    # ── 보관 기간·시작할 때 ────────────────────────────────────────────────
    def purge_expired(self) -> int:
        """보관 기간이 지난 녹화를 지운다. 지운 응시 수를 돌려준다."""
        now = self._clock.now()
        self._last_purge = now
        expired = [r.session_id for r in self._store.list_all() if r.is_expired(now)]
        for session_id in expired:
            self._store.delete(session_id)
        if expired:
            logger.info("보관 기간이 지난 녹화 %d건을 지웠습니다", len(expired))
        return len(expired)

    def _purge_if_due(self) -> None:
        """한 시간에 한 번만(요청이 올 때) 돈다 — 따로 도는 예약 작업이 없다."""
        now = self._clock.now()
        if self._last_purge is None or now - self._last_purge >= PURGE_INTERVAL:
            self.purge_expired()

    async def startup(self) -> None:
        """서버를 켤 때: 기간이 지났거나 응시가 사라진 녹화를 지우고, 정리하다 멈춘 녹화와
        오래 열린 채 남은 녹화를 정리한다. 방금까지 조각이 오던 녹화는 그대로 이어 받는다."""
        self.purge_expired()
        for recording in self._store.list_all():
            session_id = recording.session_id
            try:
                self._sessions.get(session_id)
            except SessionNotFoundError:
                if self._pending_settings is None or self._pending_settings(session_id) is None:
                    self._store.delete(session_id)
                    logger.warning("응시가 없는 녹화 %s을(를) 지웠습니다", session_id)
                continue
            if any(map(self._due, recording.tracks.values())):
                self._spawn(self._finalize_all, session_id)

    async def aclose(self) -> None:
        """뒤에서 돌던 정리를 멈춘다. 끝내지 못한 것은 다음에 켤 때 다시 한다."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── 내부 ─────────────────────────────────────────────────────────────
    def _context(self, session_id: str) -> _Context:
        try:
            session = self._sessions.get(session_id)
        except SessionNotFoundError:
            pending = self._pending_settings(session_id) if self._pending_settings else None
            if pending is None:
                raise
            return _Context(settings=pending, session=None)
        return _Context(settings=self.settings_for(session.assignment_id), session=session)

    def _lock(self, session_id: str) -> asyncio.Lock:
        return self._locks.setdefault(session_id, asyncio.Lock())

    def _spawn(self, work: Callable[..., Coroutine[Any, Any, None]], *args: Any) -> None:
        """뒤에서 돌린다. 실패해도 조각은 남아 있어 다음에 다시 정리할 수 있다."""

        async def guarded() -> None:
            try:
                await work(*args)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("녹화 정리 중 오류")

        task = asyncio.create_task(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
