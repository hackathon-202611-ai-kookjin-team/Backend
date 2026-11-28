"""녹화 유스케이스: 보관 기간이 지나면 지우기, 주인 없는 녹화, 오래 멈춘 녹화 정리, 질문 생성 중의 동의."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.application.errors import SessionNotFoundError
from app.application.sources import SampleSource
from app.application.use_cases.recordings import (
    ChunkCommand,
    RecordingLimits,
    RecordingService,
    pending_recording_settings,
)
from app.application.use_cases.session_start import PendingStart
from app.application.use_cases.start_session import StartSessionCommand
from app.domain.assignment import Assignment
from app.domain.exam import ExamMode
from app.domain.recording import (
    RecordingClosedError,
    RecordingConsentRequiredError,
    RecordingMode,
    RecordingNotEnabledError,
    RecordingOutOfOrderError,
    RecordingSettings,
    RecordingSource,
    RecordingStatus,
    RecordingTooLargeError,
)
from app.domain.rubric import Criterion
from app.domain.session import Session, SessionMode, SessionStatus
from app.infrastructure.file_stores import _restore
from app.infrastructure.persistence import (
    InMemoryAssignmentRepository,
    InMemorySessionRepository,
    InMemoryStartRegistry,
)
from app.infrastructure.recording_store import FileRecordingStore
from tests.conftest import make_session
from tests.infrastructure.test_recording_store import FakeRemuxer

CAMERA = RecordingSource.CAMERA
START = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
FULL = RecordingSettings(mode=RecordingMode.FULL, sources=(CAMERA,), retention_days=30)
HEAD = b"\x1aE\xdf\xa3"  # 녹화기가 처음 내놓는 조각의 첫 4바이트


class Clock:
    """손으로 돌리는 시계."""

    def __init__(self) -> None:
        self.current = START

    def now(self) -> datetime:
        return self.current

    def advance(self, **delta: float) -> None:
        self.current += timedelta(**delta)


class World:
    def __init__(self, root: Path, *, recording: RecordingSettings = FULL, **options: object):
        self.clock = Clock()
        self.sessions = InMemorySessionRepository()
        self.assignments = InMemoryAssignmentRepository()
        self.store = FileRecordingStore(root)
        self.assignments.add(
            Assignment.create(
                assignment_id="a1",
                course="c",
                title="t",
                instructions="i",
                criteria=(Criterion.of(0, "기준"),),
                exam_mode=ExamMode.VOICE_ONLY,
                mode=SessionMode.DEMO,
                created_at=START,
                recording=recording,
            )
        )
        self.service = RecordingService(
            sessions=self.sessions,
            assignments=self.assignments,
            store=self.store,
            clock=self.clock,
            **options,  # type: ignore[arg-type]
        )

    def session(self, session_id: str = "s1") -> Session:
        session = make_session()
        session.id = session_id
        session.assignment_id = "a1"
        self.sessions.add(session)
        return session

    async def record(self, session_id: str, *chunks: bytes, started_at_ms: int = 1_000) -> None:
        await self.service.consent(session_id)
        for seq, data in enumerate(chunks):
            await self.service.append_chunk(
                ChunkCommand(
                    session_id=session_id,
                    source=CAMERA,
                    seq=seq,
                    started_at_ms=started_at_ms,
                    content_type="video/webm",
                ),
                body(data),
            )


async def body(*blocks: bytes) -> AsyncIterator[bytes]:
    for block in blocks:
        yield block


def test_an_assignment_stored_before_recording_existed_loads_as_evidence() -> None:
    old = Assignment.create(
        assignment_id="a1",
        course="c",
        title="t",
        instructions="i",
        criteria=(Criterion.of(0, "기준"),),
        exam_mode=ExamMode.PC_SIDE_CAMERA,
        mode=SessionMode.DEMO,
        created_at=START,
    )
    names = tuple(name for name in Assignment.__dataclass_fields__ if name != "recording")
    loaded = _restore(Assignment, names, tuple(getattr(old, name) for name in names))
    assert loaded.recording == RecordingSettings() and loaded == old


async def test_expired_recordings_are_deleted_at_startup_and_hourly_on_access(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    world.session("s1")
    world.session("s2")
    await world.record("s1", b"old")
    world.clock.advance(days=10)
    await world.record("s2", b"newer")
    assert await world.service.consent("s1") == START  # 처음 동의한 시각 그대로
    overview = await world.service.overview("s1")
    assert overview.recording is not None
    assert overview.recording.retention_until == START + timedelta(days=30)

    world.clock.advance(days=20, minutes=-1)  # s1: 보관 기간이 끝나기 1분 전
    assert world.service.purge_expired() == 0 and world.service.available("s1")
    world.clock.advance(minutes=30)  # 기간은 지났지만 지난 정리로부터 한 시간이 안 됐다
    assert (await world.service.overview("s2")).recording is not None
    assert world.service.available("s1")
    world.clock.advance(minutes=31)  # 한 시간이 지난 뒤의 첫 요청에서 지운다
    await world.service.overview("s2")
    assert not world.service.available("s1") and world.store.get("s1") is None
    assert not (tmp_path / "s1").exists()
    assert world.service.available("s2") and world.store.total_bytes() == 5
    assert (await world.service.overview("s1")).recording is None

    world.clock.advance(days=11)
    restarted = RecordingService(
        sessions=world.sessions,
        assignments=world.assignments,
        store=FileRecordingStore(tmp_path),
        clock=world.clock,
    )
    await restarted.startup()  # 켤 때도 지운다
    assert world.store.get("s2") is None and world.store.list_all() == []


async def test_retention_follows_the_assignment_and_counts_from_the_last_chunk(
    tmp_path: Path,
) -> None:
    short = RecordingSettings(mode=RecordingMode.FULL, sources=(CAMERA,), retention_days=1)
    world = World(tmp_path, recording=short)
    world.session("s1")
    await world.service.consent("s1")
    world.clock.advance(hours=20)
    await world.record("s1", b"late chunk")
    world.clock.advance(hours=20)  # 동의로부터는 40시간, 마지막 조각으로부터는 20시간
    assert world.service.purge_expired() == 0
    world.clock.advance(hours=5)
    assert world.service.purge_expired() == 1 and world.store.get("s1") is None


async def test_startup_removes_orphans_and_finishes_interrupted_or_abandoned_recordings(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    for session_id in ("gone", "old", "interrupted", "fresh"):
        world.session(session_id)
    for session_id in ("gone", "old", "interrupted"):
        await world.record(session_id, b"abc", b"de")
    world.sessions.remove("gone")
    world.clock.advance(minutes=11)  # old: 조각이 10분 넘게 오지 않았다
    await world.record("fresh", b"abc")
    halted = world.store.get("interrupted")  # 정리하다 서버가 꺼졌다
    assert halted is not None
    halted.tracks[CAMERA].status = RecordingStatus.PROCESSING
    halted.tracks[CAMERA].updated_at = world.clock.now()
    world.store.save(halted)

    again = RecordingService(
        sessions=world.sessions,
        assignments=world.assignments,
        store=world.store,
        clock=world.clock,
        pending_settings=lambda session_id: None,
    )
    await again.startup()
    for task in list(again._tasks):
        await task
    assert world.store.get("gone") is None  # 응시가 사라진 녹화
    statuses = {
        name: recording.tracks[CAMERA].status
        for name in ("old", "interrupted", "fresh")
        if (recording := world.store.get(name)) is not None
    }
    assert statuses == {
        "old": RecordingStatus.READY,
        "interrupted": RecordingStatus.READY,
        "fresh": RecordingStatus.RECORDING,  # 방금까지 조각이 오던 녹화는 그대로 이어 받는다
    }


async def test_segments_left_unjoined_are_joined_at_startup_once_ffmpeg_is_there(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)  # ffmpeg가 없는 서버
    world.session("s1")
    await world.record("s1", HEAD + b"one", b"more")
    restart = ChunkCommand("s1", CAMERA, 2, 60_000, "video/webm")
    await world.service.append_chunk(restart, body(HEAD + b"two"))  # 새 녹화기(새로 고침)
    assert await world.service.finish("s1", CAMERA) is RecordingStatus.READY
    kept = world.store.get("s1")
    assert kept is not None and [s.merged for s in kept.tracks[CAMERA].segments] == [True, False]
    media = world.store.media("s1", CAMERA)
    assert media is not None and b"".join(media.chunks(0, 99)) == HEAD + b"onemore"

    with_ffmpeg = RecordingService(
        sessions=world.sessions,
        assignments=world.assignments,
        store=FileRecordingStore(tmp_path, remuxer=FakeRemuxer()),
        clock=world.clock,
    )
    await with_ffmpeg.startup()
    for task in list(with_ffmpeg._tasks):
        await task
    joined = world.store.get("s1")
    assert joined is not None and not joined.tracks[CAMERA].has_pending_segments
    media = world.store.media("s1", CAMERA)
    assert media is not None
    assert b"".join(media.chunks(0, 99)) == b"J:" + HEAD + b"onemore|R:" + HEAD + b"two"


async def test_resends_are_recognised_by_their_bytes_even_after_the_recording_is_finished(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    session = world.session("s1")
    await world.record("s1", b"abc", b"defg")

    def resend(seq: int, *blocks: bytes, length: int | None = None, start: int | None = None):
        command = ChunkCommand("s1", CAMERA, seq, start, "video/webm", content_length=length)
        return world.service.append_chunk(command, body(*blocks))

    same = await resend(1, b"de", b"fg")  # 같은 내용이 다른 덩어리로 흘러와도 같다
    assert (same.duplicate, same.next_seq, same.received_bytes) == (True, 2, 7)
    for blocks, length in (
        ((b"defX",), 4),
        ((b"def",), None),
        ((b"defgh",), None),
        ((b"defg",), 9),
    ):
        with pytest.raises(RecordingOutOfOrderError) as changed:
            await resend(1, *blocks, length=length)
        assert changed.value.expected_seq == 2
    recording = world.store.get("s1")
    assert recording is not None and recording.tracks[CAMERA].received_bytes == 7  # 붙지 않았다
    assert recording.tracks[CAMERA].restart_hint_ms is None
    # 새 녹화기가 0번으로 보낸 조각의 시작 시각은 적어 둔다(그 조각이 맞는 번호로 다시 올 때 쓴다)
    with pytest.raises(RecordingOutOfOrderError):
        await resend(0, b"new", start=77_000)
    recording = world.store.get("s1")
    assert recording is not None and recording.tracks[CAMERA].restart_hint_ms == 77_000

    assert await world.service.finish("s1", CAMERA) is RecordingStatus.READY
    session.status = SessionStatus.COMPLETED  # 응시도 끝났다
    world.sessions.save(session)
    after = await resend(0, b"abc")  # 조각 파일을 정리한 뒤에도 지문으로 가린다
    assert (after.duplicate, after.next_seq, after.received_bytes) == (True, 1, 3)
    with pytest.raises(RecordingClosedError):
        await resend(0, b"xyz")


async def test_a_recording_that_stopped_long_ago_is_finished_when_the_professor_looks(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    world.session("s1")
    await world.record("s1", b"abc")
    world.clock.advance(minutes=9)
    early = await world.service.overview("s1")
    assert early.tracks[0].status is RecordingStatus.RECORDING  # 아직 올리는 중일 수 있다
    world.clock.advance(minutes=2)  # 학생이 응시를 끝내지 않고 나갔다
    late = await world.service.overview("s1")
    assert late.tracks[0].status is RecordingStatus.READY
    assert late.tracks[0].updated_at == START  # 정리는 보관 기간을 늘리지 않는다
    assert late.recording is not None
    assert late.recording.retention_until == START + timedelta(days=30)


async def test_consent_and_chunks_work_while_questions_are_still_being_generated(
    tmp_path: Path,
) -> None:
    pending = {"p1": FULL, "p2": RecordingSettings()}
    world = World(tmp_path, pending_settings=pending.get)
    assert await world.service.consent("p1") == START
    await world.record("p1", b"warming up")
    assert world.store.total_bytes() == 10
    with pytest.raises(RecordingNotEnabledError):
        await world.service.consent("p2")  # 접수는 있지만 전체 녹화 과제가 아니다
    with pytest.raises(SessionNotFoundError):
        await world.service.consent("nobody")
    world.session("s1")
    with pytest.raises(RecordingConsentRequiredError):
        await world.service.append_chunk(ChunkCommand("s1", CAMERA, 0, 1, "video/webm"), body(b"x"))


def test_pending_starts_tell_their_assignments_recording_settings(tmp_path: Path) -> None:
    world = World(tmp_path)
    starts = InMemoryStartRegistry()
    lookup = pending_recording_settings(starts)
    assert lookup("p1") is None  # 그런 접수가 없다
    source = SampleSource(sample_id="word-count")
    with_assignment = StartSessionCommand(
        student_name="김하늘",
        source=source,
        assignment=world.assignments.get("a1"),
        session_id="p1",
    )
    starts.save_pending(PendingStart(command=with_assignment, created_at=START))
    alone = StartSessionCommand(student_name="혼자", source=source, session_id="p2")
    starts.save_pending(PendingStart(command=alone, created_at=START))
    assert lookup("p1") == FULL
    assert lookup("p2") == RecordingSettings()  # 과제 없이 연 접수: 근거 사진 몇 장


async def test_a_chunk_over_the_limit_is_rolled_back_even_without_content_length(
    tmp_path: Path,
) -> None:
    world = World(tmp_path, limits=RecordingLimits(max_chunk_bytes=8))
    world.session("s1")
    await world.record("s1", b"12345678")
    with pytest.raises(RecordingTooLargeError):  # 길이를 알리지 않고 흘려 보낸 큰 조각
        await world.service.append_chunk(
            ChunkCommand("s1", CAMERA, 1, None, "video/webm"), body(b"1234", b"5678", b"9")
        )
    recording = world.store.get("s1")
    assert recording is not None and recording.tracks[CAMERA].segments[0].chunk_sizes == [8]
    assert (tmp_path / "s1" / "camera.seg0.webm").read_bytes() == b"12345678"
    assert world.store.total_bytes() == 8
    with pytest.raises(RecordingTooLargeError):  # 길이를 알렸으면 받기 전에 거절한다
        await world.service.append_chunk(
            ChunkCommand("s1", CAMERA, 1, None, "video/webm", content_length=9), body(b"never read")
        )

    async def broken() -> AsyncIterator[bytes]:
        yield b"abc"
        raise ConnectionError("학생의 연결이 끊겼다")

    with pytest.raises(ConnectionError):
        await world.service.append_chunk(
            ChunkCommand("s1", CAMERA, 1, None, "video/webm"), broken()
        )
    assert (tmp_path / "s1" / "camera.seg0.webm").read_bytes() == b"12345678"
    await world.service.append_chunk(ChunkCommand("s1", CAMERA, 1, None, "video/webm"), body(b"ok"))
    assert (tmp_path / "s1" / "camera.seg0.webm").read_bytes() == b"12345678ok"
