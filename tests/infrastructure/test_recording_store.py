"""녹화 저장소: 조각 이어 붙이기·되돌리기, 마무리(옮겨 담기·잇기·실패해도 잃지 않기), 재생, 삭제."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.domain.recording import (
    RecordingSegment,
    RecordingSource,
    RecordingStatus,
    RecordingTrack,
    SessionRecording,
)
from app.infrastructure.recording_store import (
    FfmpegRemuxer,
    FileRecordingStore,
    RemuxError,
    copy_join_blocker,
    parse_media_info,
)

NOW = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
CAMERA, SCREEN = RecordingSource.CAMERA, RecordingSource.SCREEN
WEBM = "video/webm"
FFMPEG = shutil.which("ffmpeg")


class FakeRemuxer:
    """옮겨 담기를 흉내 낸다: 앞에 표시를 붙여 복사하고, 정한 길이를 돌려준다.

    잇기: 스트림 복사(`J:`) → 확인 → (실패하면) 다시 인코딩(`E:`) → 확인. `fail_verify`번까지는 확인에 실패한다.
    """

    def __init__(
        self,
        *,
        fail_remux: bool = False,
        fail_concat: bool = False,
        fail_reencode: bool = False,
        fail_verify: int = 0,
    ) -> None:
        self.fail_remux = fail_remux
        self.fail_concat = fail_concat
        self.fail_reencode = fail_reencode
        self.fail_verify = fail_verify
        self.calls: list[tuple[str, list[str]]] = []

    def remux(self, source: Path, target: Path, mime: str) -> int | None:
        self.calls.append(("remux", [source.name]))
        if self.fail_remux:
            raise RemuxError("깨진 파일")
        target.write_bytes(b"R:" + source.read_bytes())
        return 1_000 * len(source.read_bytes())

    def concat(self, parts: Sequence[Path], target: Path, mime: str) -> int | None:
        self.calls.append(("concat", [part.name for part in parts]))
        if self.fail_concat:
            raise RemuxError("이을 수 없음")
        target.write_bytes(b"J:" + b"|".join(part.read_bytes() for part in parts))
        return 99_777

    def reencode(self, parts: Sequence[Path], target: Path, mime: str) -> int | None:
        self.calls.append(("reencode", [part.name for part in parts]))
        if self.fail_reencode:
            raise RemuxError("다시 인코딩하지 못함")
        target.write_bytes(b"E:" + b"|".join(part.read_bytes() for part in parts))
        return 99_888

    def verify(self, joined: Path, parts: Sequence[Path]) -> None:
        self.calls.append(("verify", [joined.name, *(part.name for part in parts)]))
        assert joined.exists() and all(part.exists() for part in parts)  # 원본은 아직 있다
        if self.fail_verify > 0:
            self.fail_verify -= 1
            raise RemuxError("이은 파일의 둘째 구간이 풀리지 않음")

    @property
    def steps(self) -> list[str]:
        return [name for name, _ in self.calls]


def put(
    store: FileRecordingStore,
    recording: SessionRecording,
    data: bytes,
    *,
    source: RecordingSource = CAMERA,
    new_segment_at: int | None = None,
) -> None:
    """유스케이스가 하는 것처럼 조각 하나를 적고 기록을 고친다."""
    track = recording.tracks.get(source)
    if track is None:
        track = recording.tracks[source] = RecordingTrack(source=source, mime=WEBM, updated_at=NOW)
        new_segment_at = new_segment_at or 1_000
    if new_segment_at is not None:
        track.segments.append(RecordingSegment(started_at_ms=new_segment_at))
        track.status = RecordingStatus.RECORDING
    index = len(track.segments) - 1
    offset = track.segments[-1].size_bytes
    writer = store.open_chunk(recording.session_id, source, index, WEBM, offset)
    writer.write(data)
    track.segments[-1].chunk_sizes.append(writer.commit())
    track.size_bytes += len(data)
    store.save(recording)


def read_all(store: FileRecordingStore, source: RecordingSource = CAMERA) -> bytes:
    media = store.media("s1", source)
    assert media is not None
    return b"".join(media.chunks(0, media.size_bytes))


def test_metadata_round_trips_and_chunks_append_to_one_file(tmp_path: Path) -> None:
    store = FileRecordingStore(tmp_path / "recordings")
    assert store.get("s1") is None and store.list_all() == [] and store.media("s1", CAMERA) is None
    recording = SessionRecording(session_id="s1", consent_at=NOW, retention_days=7)
    store.save(recording)
    put(store, recording, b"aaaa")
    put(store, recording, b"bb")
    put(store, recording, b"S", source=SCREEN)
    assert (tmp_path / "recordings" / "s1" / "camera.seg0.webm").read_bytes() == b"aaaabb"
    assert store.total_bytes() == 7
    back = FileRecordingStore(tmp_path / "recordings").get("s1")  # 서버를 다시 켠 뒤
    assert back is not None and back.consent_at == NOW and back.retention_days == 7
    assert back.tracks[CAMERA].segments[0].chunk_sizes == [4, 2]
    assert back.tracks[CAMERA].status is RecordingStatus.RECORDING
    assert FileRecordingStore(tmp_path / "recordings").total_bytes() == 7
    media = store.media("s1", CAMERA)  # 정리 전에도 지금까지 받은 것을 준다
    assert media is not None and (media.mime, media.size_bytes) == (WEBM, 6)
    assert b"".join(media.chunks(1, 4)) == b"aaab" and b"".join(media.chunks(4, 99)) == b"bb"


def test_an_aborted_or_torn_chunk_leaves_no_bytes_behind(tmp_path: Path) -> None:
    store = FileRecordingStore(tmp_path)
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"good")
    writer = store.open_chunk("s1", CAMERA, 0, WEBM, 4)
    writer.write(b"half of a chunk")
    writer.abort()  # 한도 초과·연결 끊김
    seg = tmp_path / "s1" / "camera.seg0.webm"
    assert seg.read_bytes() == b"good" and store.total_bytes() == 4
    with seg.open("ab") as torn:  # 기록을 고치기 전에 서버가 죽었다: 파일이 기록보다 길다
        torn.write(b"orphan")
    fresh = FileRecordingStore(tmp_path)
    assert fresh.total_bytes() == 10
    put(fresh, recording, b"next")
    assert seg.read_bytes() == b"goodnext" and fresh.total_bytes() == 8


def test_finalize_remuxes_one_segment_into_the_playback_file(tmp_path: Path) -> None:
    remuxer = FakeRemuxer()
    store = FileRecordingStore(tmp_path, remuxer=remuxer)
    assert store.remux_available
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"abc")
    put(store, recording, b"de")
    track = store.finalize("s1", CAMERA, NOW)
    assert (track.status, track.duration_ms, track.size_bytes) == (RecordingStatus.READY, 5_000, 7)
    assert track.finished_at == NOW and track.revision == 1 and not track.has_pending_segments
    assert sorted(p.name for p in (tmp_path / "s1").iterdir()) == ["camera.webm", "meta.json"]
    assert read_all(store) == b"R:abcde" and store.total_bytes() == 7
    saved = store.get("s1")
    assert saved is not None and saved.tracks[CAMERA].segments[0].duration_ms == 5_000
    again = store.finalize("s1", CAMERA, NOW + timedelta(minutes=1))  # 다시 불러도 그대로
    assert again.duration_ms == 5_000 and read_all(store) == b"R:abcde"
    assert [name for name, _ in remuxer.calls] == ["remux"]


def test_finalize_corrects_an_estimated_start_and_the_record_survives_a_restart(
    tmp_path: Path,
) -> None:
    store = FileRecordingStore(tmp_path, remuxer=FakeRemuxer())
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"abcde", new_segment_at=105_000)  # 0번 조각이 온 때로 어림한 시작
    segment = recording.tracks[CAMERA].segments[0]
    segment.started_at_estimated, segment.last_chunk_at_ms = True, 108_000
    store.save(recording)
    reloaded = FileRecordingStore(tmp_path).get("s1")
    assert reloaded is not None
    kept = reloaded.tracks[CAMERA].segments[0]
    assert (kept.started_at_ms, kept.started_at_estimated, kept.last_chunk_at_ms) == (
        105_000,
        True,
        108_000,
    )
    track = store.finalize("s1", CAMERA, NOW)  # FakeRemuxer: 5바이트 → 길이 5초
    assert track.started_at_ms == 103_000  # 마지막 조각을 받은 때 − 길이
    saved = FileRecordingStore(tmp_path).get("s1")
    assert saved is not None and saved.tracks[CAMERA].started_at_ms == 103_000


def test_without_ffmpeg_or_when_it_fails_the_raw_recording_is_kept(tmp_path: Path) -> None:
    for name, remuxer in (("none", None), ("broken", FakeRemuxer(fail_remux=True))):
        store = FileRecordingStore(tmp_path / name, remuxer=remuxer)
        recording = SessionRecording(session_id="s1", consent_at=NOW)
        put(store, recording, b"raw-bytes", new_segment_at=1_000)
        recording.tracks[CAMERA].updated_at = datetime.fromtimestamp(21.5, tz=UTC)
        store.save(recording)
        track = store.finalize("s1", CAMERA, NOW)
        assert track.status is RecordingStatus.READY, name
        assert read_all(store) == b"raw-bytes", name  # 받은 그대로
        # 길이는 어림값: 녹화기를 시작한 때부터 마지막 조각을 받은 때까지
        assert track.duration_ms == 20_500 and track.segments[0].duration_ms is None, name


def test_a_restarted_recorder_is_joined_into_one_file(tmp_path: Path) -> None:
    remuxer = FakeRemuxer()
    store = FileRecordingStore(tmp_path, remuxer=remuxer)
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"one")
    put(store, recording, b"twotwo", new_segment_at=60_000)
    track = store.finalize("s1", CAMERA, NOW)
    assert read_all(store) == b"J:R:one|R:twotwo"
    assert track.duration_ms == 99_777 and [s.duration_ms for s in track.segments] == [3_000, 6_000]
    assert track.offset_of(61_000) == 4_000  # 앞 구간 3초 + 1초
    # 정리한 뒤 응시 중에 녹화기가 또 시작됐다: 지금 파일 뒤에 잇는다
    recording = store.get("s1")
    assert recording is not None
    put(store, recording, b"3", new_segment_at=90_000)
    assert read_all(store) == b"J:R:one|R:twotwo"  # 정리 전에는 앞서 만든 파일을 준다
    track = store.finalize("s1", CAMERA, NOW)
    assert read_all(store) == b"J:J:R:one|R:twotwo|R:3" and track.revision == 2
    assert remuxer.calls[-2] == ("concat", ["camera.webm", ".remux.camera.seg2.webm"])
    assert remuxer.calls[-1] == ("verify", [".join.camera.webm", *remuxer.calls[-2][1]])
    assert "reencode" not in remuxer.steps  # 복사로 이었고 확인을 통과했다: 다시 인코딩하지 않는다
    assert sorted(p.name for p in (tmp_path / "s1").iterdir()) == ["camera.webm", "meta.json"]


def test_segments_that_cannot_be_joined_stay_as_files_and_the_first_one_plays(
    tmp_path: Path,
) -> None:
    """새 녹화기의 조각은 새 머리로 시작한다 — 그대로 이어 붙이면 파일이 깨지므로 붙이지 않는다."""
    for name, remuxer, first in (
        ("no-ffmpeg", None, b"one"),
        ("join-fails", FakeRemuxer(fail_concat=True, fail_reencode=True), b"R:one"),
        # 이어는 붙였지만 풀어 보니 깨졌다(스트림 복사로도, 다시 인코딩해서도)
        ("join-is-broken", FakeRemuxer(fail_verify=2), b"R:one"),
    ):
        root = tmp_path / name
        store = FileRecordingStore(root, remuxer=remuxer)
        recording = SessionRecording(session_id="s1", consent_at=NOW)
        put(store, recording, b"one")
        put(store, recording, b"twotwo", new_segment_at=60_000)
        track = store.finalize("s1", CAMERA, NOW)
        assert track.status is RecordingStatus.READY, name
        assert read_all(store) == first, name  # 재생용 파일은 앞 구간만 — 깨지지 않는다
        assert (root / "s1" / "camera.seg1.webm").read_bytes() == b"twotwo", (
            name
        )  # 뒤 구간은 그대로
        assert [segment.merged for segment in track.segments] == [True, False], name
        assert track.has_pending_segments and track.size_bytes == len(first) + 6, name
        assert track.offset_of(1_500) == 500 and track.offset_of(61_000) is None, name
        assert store.total_bytes() == len(first) + 6, name
        leftovers = sorted(path.name for path in (root / "s1").iterdir())
        assert leftovers == ["camera.seg1.webm", "camera.webm", "meta.json"], name
        # 다음에(ffmpeg가 생긴 뒤) 다시 정리하면 이어진다
        joined = FileRecordingStore(root, remuxer=FakeRemuxer()).finalize("s1", CAMERA, NOW)
        assert not joined.has_pending_segments and joined.duration_ms == 99_777, name
        assert read_all(store) == b"J:" + first + b"|R:twotwo", name
        assert not (root / "s1" / "camera.seg1.webm").exists(), name


def test_a_join_that_does_not_decode_is_redone_by_reencoding_before_the_parts_are_deleted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """이슈 #18: 스트림 복사로 이은 파일이 풀리지 않으면 원본을 지우지 않고 다시 인코딩해서 한 번 더 잇는다."""
    remuxer = FakeRemuxer(fail_verify=1)
    store = FileRecordingStore(tmp_path, remuxer=remuxer)
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"one")
    put(store, recording, b"twotwo", new_segment_at=60_000)
    with caplog.at_level("INFO", logger="app.infrastructure.recording_store"):
        track = store.finalize("s1", CAMERA, NOW)
    assert remuxer.steps == ["remux", "remux", "concat", "verify", "reencode", "verify"]
    assert read_all(store) == b"E:R:one|R:twotwo" and track.duration_ms == 99_888
    assert not track.has_pending_segments
    assert sorted(p.name for p in (tmp_path / "s1").iterdir()) == ["camera.webm", "meta.json"]
    assert "다시 인코딩해 잇습니다" in caplog.text and "다시 인코딩해 이었습니다" in caplog.text
    # 다시 인코딩해도 풀리지 않으면 원본을 남기고, 왜 못 이었는지 남긴다
    caplog.clear()
    broken = FileRecordingStore(tmp_path / "b", remuxer=FakeRemuxer(fail_verify=2))
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(broken, recording, b"one")
    put(broken, recording, b"twotwo", new_segment_at=60_000)
    with caplog.at_level("WARNING", logger="app.infrastructure.recording_store"):
        track = broken.finalize("s1", CAMERA, NOW)
    assert track.has_pending_segments and (tmp_path / "b" / "s1" / "camera.seg1.webm").exists()
    assert "구간 파일을 그대로 둡니다" in caplog.text and "풀리지 않음" in caplog.text
    assert not list((tmp_path / "b" / "s1").glob(".*"))  # 임시 파일은 남지 않는다


def test_an_unexpected_failure_marks_the_track_failed_but_keeps_the_chunks(tmp_path: Path) -> None:
    class Exploding(FakeRemuxer):
        def remux(self, source: Path, target: Path, mime: str) -> int | None:
            raise OSError("디스크 오류")

    store = FileRecordingStore(tmp_path, remuxer=Exploding())
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"precious")
    track = store.finalize("s1", CAMERA, NOW)
    assert track.status is RecordingStatus.FAILED and track.has_pending_segments
    assert read_all(store) == b"precious"
    retry = FileRecordingStore(tmp_path, remuxer=FakeRemuxer()).finalize("s1", CAMERA, NOW)
    assert retry.status is RecordingStatus.READY


def test_delete_removes_files_and_metadata_and_ids_cannot_escape_the_folder(
    tmp_path: Path,
) -> None:
    store = FileRecordingStore(tmp_path / "rec")
    outside = tmp_path / "outside.txt"
    outside.write_text("남의 파일")
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"x" * 10)
    other = SessionRecording(session_id="s2", consent_at=NOW)
    put(store, other, b"y" * 5)
    assert [r.session_id for r in store.list_all()] == ["s1", "s2"] and store.total_bytes() == 15
    store.delete("s1")
    store.delete("s1")  # 이미 없어도 조용히
    assert store.get("s1") is None and not (tmp_path / "rec" / "s1").exists()
    assert store.total_bytes() == 5 and store.get("s2") is not None
    for bad in ("../outside.txt", "..", "a/b", ""):
        assert store.get(bad) is None
        store.delete(bad)
        with pytest.raises(ValueError, match="세션 id"):
            store.save(SessionRecording(session_id=bad))
    assert outside.read_text() == "남의 파일"


def test_without_a_root_a_temporary_folder_is_used_only_once_something_is_written() -> None:
    store = FileRecordingStore()
    assert store.get("s1") is None and store.list_all() == [] and store.total_bytes() == 0
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    put(store, recording, b"abc")
    assert read_all(store) == b"abc"
    loaded = store.get("s1")
    assert loaded is not None and loaded.consent_at == NOW


# 이슈 #18의 두 녹화기: 앞은 소리 → 영상(크롬이 내놓은 그대로), 뒤는 영상 → 소리
CHROME_AUDIO_FIRST = """  Duration: N/A, start: 0.000000, bitrate: N/A
  Stream #0:0(eng): Audio: opus, 48000 Hz, mono, fltp (default)
  Stream #0:1(eng): Video: vp9 (Profile 0), yuv420p(tv, smpte170m/unknown/unknown), 640x360, SAR 1:1 DAR 16:9, 1k tbr, 1k tbn (default)
"""
REMUXED = """  Duration: 00:05:48.15, start: 0.000000, bitrate: 119 kb/s
  Stream #0:0(eng): Video: vp9 (Profile 0), yuv420p(tv, smpte170m/unknown/unknown), 640x360, SAR 1:1 DAR 16:9, 20 fps, 20 tbr, 1k tbn
  Stream #0:1(eng): Audio: opus, 48000 Hz, mono, fltp
"""
SAFARI = """  Duration: 00:00:03.02, start: 0.000000, bitrate: 600 kb/s
  Stream #0:0[0x1](und): Video: h264 (Constrained Baseline) (avc1 / 0x31637661), yuv420p(progressive), 1280x720 [SAR 1:1 DAR 16:9], 500 kb/s
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, stereo, fltp, 69 kb/s (default)
"""


def test_tracks_are_matched_by_kind_and_only_identical_layouts_are_stream_copied() -> None:
    raw, remuxed, safari = map(parse_media_info, (CHROME_AUDIO_FIRST, REMUXED, SAFARI))
    assert raw.duration_ms is None and remuxed.duration_ms == 348_150
    assert [s.kind for s in raw.streams] == ["audio", "video"] and not raw.ordered
    assert remuxed.ordered and raw.video == remuxed.video and raw.audio == remuxed.audio
    assert remuxed.video is not None and remuxed.video.params == (
        "Profile 0",
        "yuv420p",
        "640",
        "360",
    )
    assert safari.video is not None and safari.video.params[0] == "Constrained Baseline"
    assert safari.audio is not None and safari.audio.params == ("44100", "stereo")
    assert copy_join_blocker([remuxed, remuxed, remuxed]) is None
    # 번호대로 이으면 영상 트랙에 소리가 들어간다: 복사로 잇지 않는다
    assert "순서" in (copy_join_blocker([remuxed, raw]) or "")
    assert "영상 형식" in (copy_join_blocker([remuxed, safari]) or "")
    video_only = parse_media_info(REMUXED.split("  Stream #0:1", maxsplit=1)[0])
    assert video_only.ordered and video_only.audio is None
    assert "소리가 없" in (copy_join_blocker([remuxed, video_only]) or "")
    assert "소리가 있" in (copy_join_blocker([video_only, remuxed]) or "")
    assert copy_join_blocker([remuxed, parse_media_info("")]) is not None  # 읽지 못한 파일


# ── 실제 ffmpeg(있을 때만) ────────────────────────────────────────────────


def make_video(path: Path, seconds: int, fmt: list[str]) -> bytes:
    assert FFMPEG is not None
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440", "-t", str(seconds), *fmt, str(path)],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return path.read_bytes()


LIVE_WEBM = ["-c:v", "libvpx", "-b:v", "60k", "-c:a", "libopus", "-b:a", "24k",
             "-f", "webm", "-live", "1"]  # fmt: skip
FRAGMENTED_MP4 = ["-c:v", "mpeg4", "-b:v", "60k", "-c:a", "aac", "-b:a", "24k",
                  "-f", "mp4", "-movflags", "frag_keyframe+empty_moov+default_base_moof"]  # fmt: skip


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg가 없다")
@pytest.mark.parametrize(
    ("mime", "ext", "fmt"),
    [("video/webm", "webm", LIVE_WEBM), ("video/mp4", "mp4", FRAGMENTED_MP4)],
)
def test_real_ffmpeg_makes_a_seekable_file_with_a_known_duration(
    tmp_path: Path, mime: str, ext: str, fmt: list[str]
) -> None:
    remuxer = FfmpegRemuxer.detect()
    assert remuxer is not None
    stream = make_video(tmp_path / f"live.{ext}", 4, fmt)  # 브라우저가 내놓는 것 같은 스트림
    assert remuxer.duration_ms(tmp_path / f"live.{ext}") is None or ext == "mp4"
    store = FileRecordingStore(tmp_path / "rec", remuxer=remuxer)
    recording = SessionRecording(session_id="s1", consent_at=NOW)
    track = recording.tracks[CAMERA] = RecordingTrack(source=CAMERA, mime=mime, updated_at=NOW)
    track.segments.append(RecordingSegment(started_at_ms=1_000))
    third = len(stream) // 3
    for part in (stream[:third], stream[third : 2 * third], stream[2 * third :]):
        writer = store.open_chunk("s1", CAMERA, 0, mime, track.segments[0].size_bytes)
        writer.write(part)  # 다시 인코딩하지 않고 바이트를 자른 조각
        track.segments[0].chunk_sizes.append(writer.commit())
    store.save(recording)
    done = store.finalize("s1", CAMERA, NOW)
    assert done.status is RecordingStatus.READY
    assert done.duration_ms is not None and 3_500 <= done.duration_ms <= 4_500
    output = tmp_path / "rec" / "s1" / f"camera.{ext}"
    assert output.exists() and done.size_bytes == output.stat().st_size
    assert remuxer.duration_ms(output) == done.duration_ms


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg가 없다")
def test_real_ffmpeg_joins_two_recorder_runs_and_rejects_garbage(tmp_path: Path) -> None:
    remuxer = FfmpegRemuxer.detect()
    assert remuxer is not None
    first = make_video(tmp_path / "a.webm", 2, LIVE_WEBM)
    second = make_video(tmp_path / "b.webm", 3, LIVE_WEBM)
    joined = tmp_path / "joined.webm"
    duration = remuxer.concat([tmp_path / "a.webm", tmp_path / "b.webm"], joined, WEBM)
    assert duration is not None and 4_500 <= duration <= 5_500
    assert joined.stat().st_size > (len(first) + len(second)) // 2
    (tmp_path / "junk.webm").write_bytes(b"this is not a video" * 100)
    with pytest.raises(RemuxError):
        remuxer.remux(tmp_path / "junk.webm", tmp_path / "out.webm", WEBM)
    assert not (tmp_path / "out.webm").exists()
    assert FfmpegRemuxer.detect("/nonexistent/ffmpeg") is None


# ── 실제 ffmpeg: 새로 고침으로 녹화기가 바뀐 구간 잇기(이슈 #18) ─────────────────────

# 크롬의 소리처럼 60ms Opus 패킷(첫 바이트 0xFB). 이런 패킷은 VP9 트랙에 잘못 들어가도 ffmpeg가 묵묵히
# 받아 적는다 — 그래서 실제 응시에서는 잇기가 "성공"하고 둘째 구간만 풀리지 않았다
CHROME_LIKE_OPUS = ["-c:a", "libopus", "-application", "lowdelay", "-frame_duration", "60",
                    "-ac", "1", "-b:a", "32k"]  # fmt: skip


def make_segment(
    path: Path,
    seconds: int,
    *,
    audio_first: bool = False,
    video: str = "libvpx-vp9",
    audio: bool = True,
    tone: int = 440,
) -> bytes:
    """브라우저 녹화기 한 번이 내놓는 것 같은 WebM 스트림(길이 정보·색인 없음)."""
    assert FFMPEG is not None
    inputs = ["-f", "lavfi", "-i", "testsrc=size=160x120:rate=10"]
    maps = ["-map", "0:v"]
    if audio:
        inputs += ["-f", "lavfi", "-i", f"sine=frequency={tone}"]
        maps = ["-map", "1:a", "-map", "0:v"] if audio_first else ["-map", "0:v", "-map", "1:a"]
    codecs = ["-pix_fmt", "yuv420p", "-c:v", video, "-deadline", "realtime", "-b:v", "80k"]
    codecs += CHROME_LIKE_OPUS if audio else []
    subprocess.run(
        [FFMPEG, "-v", "error", "-y", *inputs, "-t", str(seconds), *maps, *codecs,
         "-f", "webm", "-live", "1", str(path)],
        check=True,
        capture_output=True,
    )  # fmt: skip
    return path.read_bytes()


def decode(
    path: Path, start_sec: float = 0.0, length_sec: float | None = None
) -> tuple[list[int], int]:
    """그 범위를 풀어 트랙마다 풀린 프레임 수와 오류 줄 수를 센다."""
    assert FFMPEG is not None
    window = ["-ss", str(start_sec)] + (["-t", str(length_sec)] if length_sec else [])
    done = subprocess.run(
        [FFMPEG, "-v", "error", *window, "-i", str(path), "-map", "0", "-f", "framecrc", "-"],
        capture_output=True,
        check=False,
    )
    frames: dict[int, int] = {}
    for line in done.stdout.decode().splitlines():
        index, _, rest = line.partition(",")
        if rest and index.strip().isdigit():
            frames[int(index)] = frames.get(int(index), 0) + 1
    errors = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line]
    return [frames[key] for key in sorted(frames)], len(errors)


def assert_plays(path: Path, boundaries_ms: Sequence[int], tracks: int = 2) -> None:
    """처음부터 끝까지, 그리고 구간 경계마다 그 지점으로 건너뛰어 영상·소리가 풀린다.

    ffmpeg 8.0은 멀쩡한 Opus에서도 오류를 한두 줄 찍을 때가 있어 몇 줄은 봐준다(깨진 파일은 수백 줄).
    """
    frames, errors = decode(path)
    assert len(frames) == tracks and min(frames) > 0 and errors <= 2, (frames, errors)
    for boundary in boundaries_ms:
        frames, errors = decode(path, boundary / 1000 - 0.3, 1.5)
        assert len(frames) == tracks and min(frames) > 0 and errors <= 2, (boundary, frames, errors)


def record_runs(
    root: Path, runs: Sequence[bytes], *, store: FileRecordingStore | None = None
) -> FileRecordingStore:
    """녹화기 여럿(새로 고침)이 올린 조각: 녹화기마다 새 구간, 조각은 바이트를 반으로 자른 것."""
    store = store or FileRecordingStore(root, remuxer=FfmpegRemuxer.detect())
    recording = store.get("s1") or SessionRecording(session_id="s1", consent_at=NOW)
    for run in runs:
        start = 1_000 + 100_000 * len(recording.tracks[CAMERA].segments if recording.tracks else [])
        half = len(run) // 2
        put(store, recording, run[:half], new_segment_at=start)
        put(store, recording, run[half:])
    return store


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg가 없다")
def test_real_ffmpeg_joining_by_track_number_breaks_recorders_with_different_track_order(
    tmp_path: Path,
) -> None:
    """이슈 #18 재현: 앞 녹화기는 영상 → 소리, 뒤 녹화기는 소리 → 영상. 예전처럼 트랙을 번호 그대로 옮겨
    담고(`-map 0`) 번호대로 이으면 ffmpeg는 성공을 돌려주지만 둘째 구간의 영상 트랙에 소리가 들어가 풀리지 않는다."""
    assert FFMPEG is not None
    remuxer = FfmpegRemuxer.detect()
    assert remuxer is not None
    make_segment(tmp_path / "a.webm", 8)  # ffmpeg가 앞서 읽어 들이는 범위보다 길게
    make_segment(tmp_path / "b.webm", 3, audio_first=True)
    legacy = []
    for name in ("a", "b"):
        target = tmp_path / f"legacy.{name}.webm"
        subprocess.run(
            [FFMPEG, "-v", "error", "-y", "-i", str(tmp_path / f"{name}.webm"), "-map", "0",
             "-c", "copy", "-f", "webm", str(target)],
            check=True,
        )  # fmt: skip
        legacy.append(target)
    (tmp_path / "list.txt").write_text("".join(f"file '{path}'\n" for path in legacy))
    joined = tmp_path / "legacy.joined.webm"
    done = subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(tmp_path / "list.txt"),
         "-map", "0", "-c", "copy", "-f", "webm", str(joined)],
        capture_output=True,
        check=False,
    )  # fmt: skip
    assert done.returncode == 0  # 잇기는 "성공"했다
    assert decode(joined, 0.5, 1.5)[1] <= 2  # 첫 구간은 풀린다
    assert decode(joined, 8.2, 1.5)[1] > 20  # 둘째 구간은 패킷마다 오류
    # 이제는: 이은 파일을 확인하면 잡히고, 번호가 어긋난 구간은 스트림 복사로 잇지 않는다
    with pytest.raises(RemuxError, match="풀리지 않습니다"):
        remuxer.verify(joined, legacy)
    with pytest.raises(RemuxError, match="순서"):
        remuxer.concat(legacy, tmp_path / "copy.webm", WEBM)


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg가 없다")
def test_real_ffmpeg_joins_recorders_with_different_track_order_without_reencoding(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    first = make_segment(tmp_path / "a.webm", 3)
    second = make_segment(tmp_path / "b.webm", 4, audio_first=True, tone=660)
    with caplog.at_level("INFO", logger="app.infrastructure.recording_store"):
        store = record_runs(tmp_path / "rec", [first, second])
        track = store.finalize("s1", CAMERA, NOW)
    assert track.status is RecordingStatus.READY and not track.has_pending_segments
    assert "다시 인코딩" not in caplog.text  # 트랙을 종류로 맞춰 스트림 복사로 이었다
    lengths = [segment.duration_ms or 0 for segment in track.segments]
    assert 2_800 <= lengths[0] <= 3_300 and 3_800 <= lengths[1] <= 4_300
    assert track.duration_ms is not None and abs(track.duration_ms - sum(lengths)) <= 100
    output = tmp_path / "rec" / "s1" / "camera.webm"
    assert_plays(output, [lengths[0]])
    assert sorted(p.name for p in output.parent.iterdir()) == ["camera.webm", "meta.json"]
    # 둘째 구간 안의 순간은 이은 파일에서 앞 구간 길이만큼 뒤에 있고, 끝난 뒤의 순간은 파일 끝이다
    assert track.offset_of(101_000 + 1_000) == lengths[0] + 1_000
    assert track.offset_of(10_000_000) == min(sum(lengths), track.duration_ms)


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg가 없다")
def test_real_ffmpeg_joins_three_refreshes_one_finish_at_a_time(tmp_path: Path) -> None:
    """새로 고침이 세 번(구간 4개, 트랙 순서가 번갈아 바뀐다). 중간에 한 번 마무리했다가 응시가 이어졌다."""
    runs = [
        make_segment(
            tmp_path / f"{index}.webm", 3, audio_first=index % 2 == 1, tone=300 + 100 * index
        )
        for index in range(4)
    ]
    store = record_runs(tmp_path / "rec", runs[:2])
    track = store.finalize("s1", CAMERA, NOW)
    assert not track.has_pending_segments and track.revision == 1
    store = record_runs(tmp_path / "rec", runs[2:], store=store)
    track = store.finalize("s1", CAMERA, NOW)
    assert track.status is RecordingStatus.READY and not track.has_pending_segments
    assert track.revision == 2 and len(track.segments) == 4
    lengths = [segment.duration_ms or 0 for segment in track.segments]
    assert all(2_800 <= length <= 3_300 for length in lengths), lengths
    assert track.duration_ms is not None and abs(track.duration_ms - sum(lengths)) <= 200
    output = tmp_path / "rec" / "s1" / "camera.webm"
    assert_plays(output, [sum(lengths[: index + 1]) for index in range(3)])
    assert sorted(p.name for p in output.parent.iterdir()) == ["camera.webm", "meta.json"]


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg가 없다")
@pytest.mark.parametrize(
    "change",
    ["codec", "no-audio", "mp4"],
    ids=["vp9-then-vp8", "audio-only-in-first", "webm-then-mp4"],
)
def test_real_ffmpeg_reencodes_only_when_the_recorders_made_different_streams(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, change: str
) -> None:
    """브라우저가 바뀌었거나(코덱·형식) 소리가 한쪽 구간에만 있으면 복사로 이을 수 없다: 그때만 다시 인코딩한다."""
    first = make_segment(tmp_path / "a.webm", 3)
    if change == "codec":
        second = make_segment(tmp_path / "b.webm", 3, video="libvpx", audio_first=True)
    elif change == "no-audio":
        second = make_segment(tmp_path / "b.webm", 3, audio=False)
    else:  # 사파리처럼 조각난 MP4(형식을 적지 않은 조각이라 이 녹화의 형식으로 받았다)
        second = make_video(tmp_path / "b.mp4", 3, FRAGMENTED_MP4)
    with caplog.at_level("INFO", logger="app.infrastructure.recording_store"):
        store = record_runs(tmp_path / "rec", [first, second])
        track = store.finalize("s1", CAMERA, NOW)
    assert "다시 인코딩해 이었습니다" in caplog.text
    assert track.status is RecordingStatus.READY and not track.has_pending_segments
    lengths = [segment.duration_ms or 0 for segment in track.segments]
    assert track.duration_ms is not None and abs(track.duration_ms - sum(lengths)) <= 300
    output = tmp_path / "rec" / "s1" / "camera.webm"
    assert_plays(output, [lengths[0]])  # 소리가 없던 구간에는 빈 소리를 채웠다
    remuxer = FfmpegRemuxer.detect()
    assert remuxer is not None
    info = remuxer.probe(output)
    assert info.ordered and info.video is not None and info.video.codec == "vp9"
    assert info.audio is not None and info.audio.codec == "opus"
