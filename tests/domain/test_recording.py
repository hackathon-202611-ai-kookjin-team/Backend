"""응시 녹화 규칙: 과제 설정, 조각 순서, 영상 안의 위치, 재생 화면의 표시, 보관 기간."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.answer import AnswerChannel, ClientTelemetry
from app.domain.assessment import Report
from app.domain.assignment import Assignment
from app.domain.errors import InvalidAssignmentError
from app.domain.exam import ExamMode
from app.domain.integrity import IntegrityReport, IntegritySignal, QuestionSignals, SignalCode
from app.domain.recording import (
    ChunkAction,
    MarkerKind,
    RecordingClosedError,
    RecordingMode,
    RecordingOutOfOrderError,
    RecordingSegment,
    RecordingSettings,
    RecordingSource,
    RecordingStatus,
    RecordingTrack,
    SessionRecording,
    begins_stream,
    session_markers,
)
from app.domain.rubric import Criterion
from app.domain.session import SessionMode
from tests.conftest import make_session

NOW = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
CAMERA, SCREEN = RecordingSource.CAMERA, RecordingSource.SCREEN


def full(*sources: RecordingSource, days: int = 30) -> RecordingSettings:
    return RecordingSettings(mode=RecordingMode.FULL, sources=sources, retention_days=days)


def track(*segments: RecordingSegment, status: RecordingStatus = RecordingStatus.RECORDING):
    return RecordingTrack(
        source=CAMERA, mime="video/webm", updated_at=NOW, segments=list(segments), status=status
    )


# ── 과제 설정 ────────────────────────────────────────────────────────────


def test_default_is_evidence_and_evidence_drops_sources() -> None:
    default = RecordingSettings()
    assert (default.mode, default.sources, default.retention_days) == (
        RecordingMode.EVIDENCE,
        (),
        30,
    )
    assert not default.is_full and not default.records(CAMERA)
    ignored = RecordingSettings(sources=(CAMERA, SCREEN), retention_days=7)
    assert ignored.checked(ExamMode.VOICE_ONLY) == RecordingSettings(retention_days=7)


def test_full_needs_a_source_and_screen_needs_a_shared_screen() -> None:
    with pytest.raises(InvalidAssignmentError, match="하나 이상"):
        full().checked(ExamMode.PC_SIDE_CAMERA)
    for mode in (ExamMode.VOICE_ONLY, ExamMode.CLASSROOM):
        assert full(CAMERA).checked(mode).records(CAMERA)  # 카메라는 어느 방식에서나
        with pytest.raises(InvalidAssignmentError, match="화면을 공유하는"):
            full(CAMERA, SCREEN).checked(mode)
    both = full(SCREEN, CAMERA, SCREEN).checked(ExamMode.PC_SIDE_CAMERA)
    assert both.sources == (CAMERA, SCREEN)  # 순서를 맞추고 겹친 값은 하나로
    for days in (0, 181):
        with pytest.raises(InvalidAssignmentError, match="1~180일"):
            full(CAMERA, days=days).checked(ExamMode.VOICE_ONLY)
    assert full(CAMERA, days=180).checked(ExamMode.VOICE_ONLY).retention_days == 180


def test_assignment_keeps_recording_when_revised_without_it() -> None:
    made = Assignment.create(
        assignment_id="a1",
        course="c",
        title="t",
        instructions="i",
        criteria=(Criterion.of(0, "기준"),),
        exam_mode=ExamMode.PC_SIDE_CAMERA,
        mode=SessionMode.DEMO,
        created_at=NOW,
        recording=full(CAMERA, SCREEN, days=14),
    )
    assert made.recording == full(CAMERA, SCREEN, days=14)
    same = dict(course="c", title="t2", instructions="i", criteria=made.criteria)
    kept = made.revised(**same, exam_mode=ExamMode.PC_SIDE_CAMERA, review_mode=made.review_mode)
    assert kept.recording == made.recording
    off = made.revised(
        **same,
        exam_mode=ExamMode.VOICE_ONLY,
        review_mode=made.review_mode,
        recording=RecordingSettings(),
    )
    assert off.recording == RecordingSettings()
    with pytest.raises(InvalidAssignmentError):  # 화면 녹화를 둔 채 화면 공유가 없는 방식으로
        made.revised(**same, exam_mode=ExamMode.VOICE_ONLY, review_mode=made.review_mode)


# ── 조각 순서 ────────────────────────────────────────────────────────────


def plan(t: RecordingTrack, seq: int, started_at_ms: int | None = None, **kw: bool) -> ChunkAction:
    options = {"begins_stream": False, "session_open": True} | kw
    return t.plan(seq, started_at_ms, **options)


def test_chunks_append_in_order_and_gaps_name_the_expected_number() -> None:
    t = track(RecordingSegment(started_at_ms=1_000, chunk_sizes=[10, 20], chunk_digests=["a", "b"]))
    assert t.next_seq == 2 and plan(t, 2) is ChunkAction.APPEND
    assert plan(t, 2, 1_000) is ChunkAction.APPEND  # 같은 시작 시각을 또 붙여도 이어 붙인다
    assert plan(t, 1) is ChunkAction.DUPLICATE and plan(t, 0, 1_000) is ChunkAction.DUPLICATE
    assert plan(t, 0, 9_000, begins_stream=True) is ChunkAction.DUPLICATE  # 내용은 부른 쪽이 견준다
    assert t.stored(0) == (10, "a") and t.stored(1) == (20, "b")
    assert t.received_through(0) == 10 and t.received_through(1) == 30
    with pytest.raises(RecordingOutOfOrderError) as gap:
        plan(t, 4)
    assert gap.value.expected_seq == 2
    changed = t.refuse_changed(session_open=True)  # 이미 받은 번호에 다른 내용
    assert isinstance(changed, RecordingOutOfOrderError) and changed.expected_seq == 2


def test_a_new_recorder_continues_the_numbers_in_a_new_segment() -> None:
    t = track(RecordingSegment(started_at_ms=1_000, chunk_sizes=[10, 5]))
    # 새 녹화기의 첫 조각: 새 스트림의 머리로 시작하거나, 다른 시작 시각이 붙어 온다
    assert plan(t, 2, begins_stream=True) is ChunkAction.NEW_SEGMENT
    assert plan(t, 2, 9_000) is ChunkAction.NEW_SEGMENT
    t.restart_hint_ms = 9_000  # 0번으로 왔다가 돌려보낸 조각에 붙어 있던 시각
    opened = t.open_segment(None, arrived_ms=13_000)
    assert (opened.started_at_ms, opened.started_at_estimated) == (9_000, False)
    assert t.restart_hint_ms is None and t.is_open
    opened.chunk_sizes.append(7)
    assert t.next_seq == 3 and t.stored(2) == (7, None)  # 번호는 구간을 넘어 이어진다
    assert t.received_through(1) == 15 and t.received_through(2) == 22 and t.received_bytes == 22
    assert plan(t, 3) is ChunkAction.APPEND and plan(t, 3, 9_000) is ChunkAction.APPEND
    with pytest.raises(IndexError):
        t.stored(3)
    given = t.open_segment(20_000, arrived_ms=24_000)
    assert (given.started_at_ms, given.started_at_estimated) == (20_000, False)
    guessed = t.open_segment(None, arrived_ms=34_000)  # 아무 시각도 없으면 도착한 때로 어림
    assert (guessed.started_at_ms, guessed.started_at_estimated) == (34_000, True)


def test_a_finished_recording_reopens_only_for_a_new_recorder_while_the_exam_is_open() -> None:
    done = track(
        RecordingSegment(started_at_ms=1_000, chunk_sizes=[10], merged=True),
        status=RecordingStatus.READY,
    )
    assert plan(done, 0, session_open=False) is ChunkAction.DUPLICATE
    with pytest.raises(RecordingClosedError):
        plan(done, 1)  # 정리한 구간에는 더 붙이지 못한다
    assert plan(done, 1, begins_stream=True) is ChunkAction.NEW_SEGMENT  # 응시 중이면 새 구간으로
    for options in ({}, {"begins_stream": True}):
        with pytest.raises(RecordingClosedError):  # 응시도 끝났다
            plan(done, 1, session_open=False, **options)
    with pytest.raises(RecordingClosedError):
        plan(done, 5, session_open=False)
    with pytest.raises(RecordingOutOfOrderError):
        plan(done, 5)
    assert isinstance(done.refuse_changed(session_open=False), RecordingClosedError)
    assert isinstance(done.refuse_changed(session_open=True), RecordingOutOfOrderError)
    # 응시가 끝나도 마무리 전이면 계속 받는다
    still = track(RecordingSegment(started_at_ms=1_000, chunk_sizes=[10]))
    assert plan(still, 1, session_open=False) is ChunkAction.APPEND
    assert plan(still, 1, session_open=False, begins_stream=True) is ChunkAction.NEW_SEGMENT


def test_a_chunk_that_starts_with_a_stream_header_is_a_new_recorder() -> None:
    assert begins_stream(b"\x1aE\xdf\xa3\x9fB\x86\x81\x01")  # WebM(EBML 머리)
    assert begins_stream(b"\x00\x00\x00\x1cftypiso5")  # MP4
    assert not begins_stream(b"\x1fC\xb6u\x01\xff\xff\xff")  # WebM의 이어지는 조각(Cluster)
    assert not begins_stream(b"\x00\x00\x02\x10moof\x00")  # 조각난 MP4의 이어지는 조각
    assert not begins_stream(b"") and not begins_stream(b"ftyp")


def test_an_estimated_start_is_corrected_once_the_duration_is_known() -> None:
    # 0번 조각은 녹화기를 시작하고 5초 뒤에 왔고(그때로 어림), 마지막 조각은 20.4초에 왔다
    segment = RecordingSegment(
        started_at_ms=105_000, chunk_sizes=[1], started_at_estimated=True, last_chunk_at_ms=120_400
    )
    segment.settle_start()
    assert segment.started_at_ms == 105_000  # 길이를 모르면 그대로
    segment.duration_ms = 20_000
    segment.settle_start()
    assert segment.started_at_ms == 100_400  # 마지막 조각을 받은 때 − 길이
    segment.duration_ms = 5_000
    segment.settle_start()
    assert segment.started_at_ms == 100_400  # 더 늦은 쪽으로는 옮기지 않는다
    sent = RecordingSegment(
        started_at_ms=100_000, chunk_sizes=[1], duration_ms=20_000, last_chunk_at_ms=150_000
    )
    sent.settle_start()
    assert sent.started_at_ms == 100_000  # 화면이 보낸 시각은 건드리지 않는다


def test_offsets_follow_the_segments_that_are_in_the_playback_file() -> None:
    one = track(RecordingSegment(started_at_ms=1_000, chunk_sizes=[1]))
    assert one.offset_of(999) is None  # 녹화를 시작하기 전
    assert one.offset_of(1_000) == 0 and one.offset_of(13_000) == 12_000
    two = track(
        RecordingSegment(started_at_ms=1_000, chunk_sizes=[1], duration_ms=5_000, merged=True),
        RecordingSegment(started_at_ms=20_000, chunk_sizes=[1], duration_ms=4_000, merged=True),
    )
    assert two.offset_of(3_000) == 2_000
    assert two.offset_of(12_000) == 5_000  # 끊긴 사이의 순간은 앞 구간의 끝
    assert two.offset_of(21_000) == 6_000  # 앞 구간 5초 + 1초
    assert two.offset_of(99_000) == 9_000  # 구간 길이를 넘지 않는다
    # 뒤 구간을 잇지 못했다(또는 아직 정리 전): 재생용 파일에는 앞 구간만 있다
    first_only = track(
        RecordingSegment(started_at_ms=1_000, chunk_sizes=[1], duration_ms=5_000, merged=True),
        RecordingSegment(started_at_ms=20_000, chunk_sizes=[1], duration_ms=4_000),
    )
    assert first_only.offset_of(3_000) == 2_000 and first_only.offset_of(12_000) == 5_000
    assert first_only.offset_of(21_000) is None
    recording = track(
        RecordingSegment(started_at_ms=1_000, chunk_sizes=[1]),
        RecordingSegment(started_at_ms=20_000, chunk_sizes=[1]),
    )
    assert recording.offset_of(3_000) == 2_000 and recording.offset_of(21_000) is None
    unknown = track(
        RecordingSegment(started_at_ms=1_000, chunk_sizes=[1], merged=True),
        RecordingSegment(started_at_ms=20_000, chunk_sizes=[1], merged=True),
    )
    assert unknown.offset_of(3_000) == 2_000 and unknown.offset_of(21_000) is None


def test_an_offset_never_passes_the_end_of_the_playback_file() -> None:
    """이슈 #18: 구간 길이는 구간마다 따로 잰 값(10ms 단위 반올림)이라 합(60250 + 348150 = 408400)이
    이은 파일의 길이(408390)보다 길 수 있다 — "응시 완료" 표시가 영상 끝을 10ms 넘었다."""
    joined = track(
        RecordingSegment(
            started_at_ms=1_795_693_332_146, chunk_sizes=[1], duration_ms=60_250, merged=True
        ),
        RecordingSegment(
            started_at_ms=1_795_693_806_086, chunk_sizes=[1], duration_ms=348_150, merged=True
        ),
        status=RecordingStatus.READY,
    )
    joined.duration_ms = 408_390
    completed = 1_795_694_155_600  # 마지막 조각 뒤에 응시를 마쳤다
    assert joined.offset_of(completed) == 408_390
    assert joined.offset_of(1_795_693_806_086 + 1_000) == 61_250  # 파일 안의 순간은 그대로
    # 길이를 아직 모르면(정리 전) 구간 길이로만 맞춘다
    joined.duration_ms = None
    assert joined.offset_of(completed) == 408_400


# ── 보관 기간 ────────────────────────────────────────────────────────────


def test_retention_counts_from_the_last_chunk_or_the_consent() -> None:
    only_consent = SessionRecording(session_id="s1", consent_at=NOW, retention_days=3)
    assert only_consent.retention_until == NOW + timedelta(days=3)
    assert not only_consent.has_media and only_consent.started_at_ms is None
    later = track(RecordingSegment(started_at_ms=1_000, chunk_sizes=[5]))
    later.updated_at = NOW + timedelta(hours=2)
    recorded = SessionRecording(
        session_id="s1", consent_at=NOW, retention_days=3, tracks={CAMERA: later}
    )
    assert recorded.retention_until == NOW + timedelta(days=3, hours=2)
    assert not recorded.is_expired(NOW + timedelta(days=3))
    assert recorded.is_expired(NOW + timedelta(days=3, hours=2))
    assert recorded.has_media and recorded.started_at_ms == 1_000
    assert SessionRecording(session_id="s2").retention_until is None


# ── 표시(마커) ────────────────────────────────────────────────────────────

T0 = 1_780_000_000_000  # 학생 기기 시계(epoch ms)


def scripted_session():
    """질문 1: 본 답(다시 녹음 포함) → 꼬리 1 → 손으로 답하기. 질문 2: 본 답 뒤 꼬리질문에서 나감."""
    session = make_session()
    q1, q2, _ = (item.question.id for item in session.questions)
    at = datetime.fromtimestamp(T0 / 1000, tz=UTC)

    def say(qid: str, turn_id: str, shown: int | None, seconds: float, received: float, **kw):
        telemetry = None
        if shown is not None:
            telemetry = ClientTelemetry(
                shown_at_ms=shown, record_started_ms=shown + 40, speech_onset_ms=shown + 2_500
            )
        return session.record_turn_answer(
            qid,
            turn_id,
            transcript="딕셔너리는 해시라서 키로 바로 찾아요",
            duration_sec=seconds,
            channel=AnswerChannel.VOICE,
            recorded_at=at + timedelta(seconds=received),
            telemetry=telemetry,
            **kw,
        )

    say(q1, f"{q1}-t1", T0 + 10_000, 30, 42, next_follow_up_prompt="왜 그렇게 했나요?")
    _, follow = say(q1, f"{q1}-t1", T0 + 50_000, 20, 72, next_follow_up_prompt="다시, 왜요?")
    assert follow is not None
    say(q1, follow.id, T0 + 75_000, 15, 92)
    session.record_tap(q1, (session.progress(q1).question.tap_task.choices[0].id,), 4_200)
    # 화면이 시각을 보내지 않은 답: 서버가 받은 시각에서 답변 길이를 뺀다
    say(q2, f"{q2}-t1", None, 25, 140, next_follow_up_prompt="조금 더 구체적으로?")
    return session, q1, q2


def test_markers_come_from_the_real_times_of_the_session() -> None:
    session, q1, q2 = scripted_session()
    markers = session_markers(session)
    assert [m.at_epoch_ms for m in markers] == sorted(m.at_epoch_ms for m in markers)
    seen = [(m.kind, m.label, m.at_epoch_ms - T0, m.turn_id) for m in markers]
    assert seen == [
        (MarkerKind.QUESTION, "질문 1", 10_000, f"{q1}-t1"),
        (MarkerKind.QUESTION, "질문 1 (다시 녹음)", 50_000, f"{q1}-t1"),
        (MarkerKind.FOLLOW_UP, "꼬리질문 1-1", 75_000, f"{q1}-t3"),
        (MarkerKind.TAP, "손으로 답하기 1", 92_000, None),
        (MarkerKind.QUESTION, "질문 2", 115_000, f"{q2}-t1"),
        (MarkerKind.FOLLOW_UP, "꼬리질문 2-1", 140_000, f"{q2}-t2"),  # 답하지 않고 나간 꼬리질문
    ]
    first, tap = markers[0], markers[3]
    assert first.question_id == q1 and first.detail == "말 시작까지 2.5초 · 답변 30초"
    assert tap.question_id == q1 and tap.detail == "4.2초 걸림"
    assert markers[4].detail == "답변 25초"  # 말 시작 시각을 모르면 적지 않는다
    assert all("부정" not in f"{m.label}{m.detail}" for m in markers)


def test_signals_and_completion_become_markers() -> None:
    session, q1, _ = scripted_session()
    done_at = datetime.fromtimestamp(T0 / 1000, tz=UTC) + timedelta(seconds=300)
    session.report = Report(
        created_at=done_at,
        evaluations=(),
        integrity=IntegrityReport(
            questions=(
                QuestionSignals(
                    question_id=q1,
                    signals=(
                        IntegritySignal(
                            SignalCode.LEFT_APP,
                            "3초 동안 벗어남",
                            1.0,
                            f"{q1}-t3",
                            at_ms=T0 + 80_000,
                        ),
                        # 근거 시각이 없는 신호는 그 답변이 시작된 자리(평가에 쓰는 마지막 시도)에
                        IntegritySignal(SignalCode.SLOW_ONSET, "9초 뒤 시작", 1.0, f"{q1}-t1"),
                        IntegritySignal(SignalCode.WRITTEN_STYLE, "문어체", 1.0, "없는-턴"),
                    ),
                ),
            ),
            session_signals=(
                IntegritySignal(SignalCode.SECOND_DEVICE, "화면 밖 기기", 1.0, at_ms=T0 + 5_000),
            ),
        ),
    )
    session.completed_at = done_at
    signals = [m for m in session_markers(session) if m.kind is MarkerKind.SIGNAL]
    assert [(m.label, m.at_epoch_ms - T0, m.question_id, m.detail) for m in signals] == [
        ("다른 기기 화면이 보임", 5_000, None, "화면 밖 기기"),
        ("답변 시작까지 긴 침묵", 50_000, q1, "9초 뒤 시작"),
        ("답변 중 화면 이탈", 80_000, q1, "3초 동안 벗어남"),
    ]
    last = session_markers(session)[-1]
    assert (last.kind, last.label, last.at_epoch_ms - T0) == (
        MarkerKind.COMPLETE,
        "응시 완료",
        300_000,
    )
