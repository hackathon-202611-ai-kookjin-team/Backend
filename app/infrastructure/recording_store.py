"""응시 녹화를 디스크에 둔다: `<root>/<세션>/<대상>.<확장자>` + 작은 기록 파일(`meta.json`).

- 조각은 받는 대로 구간 파일(`<대상>.seg<N>.<확장자>`) 끝에 붙인다. MediaRecorder가 내놓는 조각은
  이어 붙이면 그대로 하나의 스트림이다(크롬은 WebM, 사파리는 조각난 MP4).
- 마무리할 때 ffmpeg가 있으면 다시 인코딩하지 않고(`-c copy`) 옮겨 담아 길이와 탐색 정보를 채운다.
  옮겨 담을 때 트랙을 종류로 골라 늘 영상 → 소리 순서로 둔다(녹화기마다 트랙 순서가 다를 수 있다).
  구간이 여럿이면(녹화기가 다시 시작됐다) 하나로 잇는다: 구간들의 코덱·해상도·트랙이 같으면 스트림 복사로,
  다르면(브라우저가 바뀌었다·소리가 한쪽에만 있다) 그때만 다시 인코딩해서. 이은 파일은 실제로 풀어 보고
  (구간 경계 뒤를 디코드, 전체 길이 = 구간 길이의 합) 통과했을 때만 구간 원본을 지운다.
  ffmpeg가 없거나 실패하면 받은 그대로 둔다 — 녹화는 어떤 경우에도 잃지 않는다.
- 파일 이름은 서버가 정한다(대상은 정해진 두 값, 세션 id는 글자·숫자만). 사용자가 준 이름은 쓰지 않는다.
- 메모리 저장소(`STORE=memory`)에서도 영상은 디스크에 둔다: 임시 폴더를 쓰고 끝나면 지운다.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from app.application.recording_ports import ChunkWriter, RecordingMedia
from app.domain.recording import (
    RecordingSegment,
    RecordingSource,
    RecordingStatus,
    RecordingTrack,
    SessionRecording,
)

logger = logging.getLogger(__name__)

META_FILE = "meta.json"
EXTENSIONS = {"video/webm": "webm", "video/mp4": "mp4"}
READ_BLOCK = 256 * 1024
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_DURATION = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")
# 옮겨 담은 파일이 원본보다 이만큼 작으면 중간에 끊긴 것으로 보고 원본을 쓴다
MIN_REMUX_RATIO = 0.5
_QUOTE = "'"
_ESCAPED_QUOTE = "'\\''"


_STREAM = re.compile(r"Stream #\d+:\d+\S*: (Video|Audio): (\w+)([^\n]*)")
_PROFILE = re.compile(r"^ \(([^)]*)\)")
_PIXEL_FORMAT = re.compile(r"^[^,]*, (\w+)")
_FRAME_SIZE = re.compile(r", (\d{2,5})x(\d{2,5})\b")
_SAMPLES = re.compile(r", (\d+) Hz, ([\w.()]+)")
# 이은 파일의 길이가 구간 길이의 합과 이만큼 넘게 다르면 잘못 이은 것으로 본다
JOIN_DURATION_SLACK_MS = 1_000
JOIN_DURATION_SLACK_RATIO = 0.01
# 구간 경계마다 이만큼 앞에서부터 이만큼을 풀어 본다
CHECK_BEFORE_SEC = 1.0
CHECK_WINDOW_SEC = 5.0
# 풀어 본 범위에서 이만큼까지의 오류 줄은 봐준다(ffmpeg 8.0은 멀쩡한 Opus 소리에서도 가끔 오류를 찍는다).
# 잘못 이은 파일은 패킷마다 오류가 난다(5초에 수천 줄)
DECODE_ERROR_FLOOR = 3
DECODE_ERROR_RATIO = 0.05
# 풀어 본 범위가 이보다 길면 트랙마다 풀린 프레임이 하나 이상 있어야 한다
MIN_FRAMES_WINDOW_SEC = 2.0
# 다시 인코딩: 브라우저 녹화(카메라·화면 공유)에 맞춘 빠른 설정. 영상 길이에 비례해 시간 한도를 늘린다
REENCODE_TIMEOUT_PER_SEC = 2.0
# 영상 비트레이트는 받은 구간들의 평균 비트레이트에 맞춘다(그 범위 안에서) — 다시 인코딩해도 파일이 크게
# 불지 않게
REENCODE_BITRATE_RANGE = (150_000, 2_500_000)
REENCODE_CODECS = {
    "video/webm": ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8",
                   "-row-mt", "1", "-c:a", "libopus", "-b:a", "48k"],
    "video/mp4": ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-b:a", "96k"],
}  # fmt: skip
FILLER_FPS = 20
FILLER_SAMPLE_RATE = 48_000


class RemuxError(Exception):
    """영상을 옮겨 담지(잇지) 못했다(받은 그대로를 쓴다)."""


@dataclass(frozen=True, slots=True)
class StreamInfo:
    """트랙 하나. `params`는 스트림 복사로 이을 수 있는지 가리는 값.

    영상: 프로필·화소 형식·가로·세로(`("Profile 0", "yuv420p", "640", "360")`), 소리: 표본율·채널.
    """

    kind: str  # "video" | "audio"
    codec: str
    params: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MediaInfo:
    duration_ms: int | None
    streams: tuple[StreamInfo, ...]

    def first(self, kind: str) -> StreamInfo | None:
        return next((stream for stream in self.streams if stream.kind == kind), None)

    @property
    def video(self) -> StreamInfo | None:
        return self.first("video")

    @property
    def audio(self) -> StreamInfo | None:
        return self.first("audio")

    @property
    def ordered(self) -> bool:
        """옮겨 담은 모양인가: 영상 하나(있으면) → 소리 하나(있으면), 그 밖의 트랙 없음."""
        expected = tuple(stream for stream in (self.video, self.audio) if stream is not None)
        return bool(expected) and self.streams == expected


def parse_media_info(text: str) -> MediaInfo:
    """`ffmpeg -i`가 찍는 정보에서 길이와 트랙을 읽는다(ffmpeg 5.1·8.0에서 같은 모양)."""
    duration: int | None = None
    if (match := _DURATION.search(text)) is not None:
        hours, minutes, seconds = int(match[1]), int(match[2]), float(match[3])
        duration = round((hours * 3600 + minutes * 60 + seconds) * 1000)
    streams: list[StreamInfo] = []
    for kind, codec, rest in _STREAM.findall(text):
        if kind == "Video":
            profile = _PROFILE.search(rest)
            pixel = _PIXEL_FORMAT.search(rest)
            size = _FRAME_SIZE.search(rest)
            params = (
                profile[1] if profile else "",
                pixel[1] if pixel else "",
                *(size.groups() if size else ("", "")),
            )
            streams.append(StreamInfo("video", codec, params))
        else:
            samples = _SAMPLES.search(rest)
            streams.append(StreamInfo("audio", codec, samples.groups() if samples else ("", "")))
    return MediaInfo(duration_ms=duration, streams=tuple(streams))


def copy_join_blocker(infos: Sequence[MediaInfo]) -> str | None:
    """스트림 복사로 이을 수 없는 까닭(이을 수 있으면 None).

    ffmpeg의 이어 붙이기(concat)는 트랙을 **번호로** 맞춘다 — 구간마다 트랙의 순서·종류·코덱·크기가 같아야
    한다. 하나라도 다르면 영상 트랙에 소리 패킷이 들어가는 식으로 깨지므로 다시 인코딩한다.
    """
    first = infos[0]
    for index, info in enumerate(infos):
        if not info.ordered:
            return f"{index}번 구간의 트랙이 영상 → 소리 순서가 아닙니다"
        if (info.video is None) != (first.video is None):
            return f"{index}번 구간에만 영상이 {'없' if info.video is None else '있'}습니다"
        if (info.audio is None) != (first.audio is None):
            return f"{index}번 구간에만 소리가 {'없' if info.audio is None else '있'}습니다"
        if info.video != first.video:
            return f"{index}번 구간의 영상 형식이 다릅니다({first.video} ≠ {info.video})"
        if info.audio != first.audio:
            return f"{index}번 구간의 소리 형식이 다릅니다({first.audio} ≠ {info.audio})"
    return None


class Remuxer(Protocol):
    """영상을 옮겨 담고 잇는다. 결과 길이(ms)를 돌려준다(모르면 None). 못 하면 `RemuxError`."""

    def remux(self, source: Path, target: Path, mime: str) -> int | None:
        """다시 인코딩하지 않고 옮겨 담는다. 트랙은 종류로 골라 영상 → 소리 순서로 둔다."""
        ...

    def concat(self, parts: Sequence[Path], target: Path, mime: str) -> int | None:
        """스트림 복사로 잇는다. 구간들의 트랙이 서로 맞지 않으면(코덱·크기·순서) 잇지 않고 `RemuxError`."""
        ...

    def reencode(self, parts: Sequence[Path], target: Path, mime: str) -> int | None:
        """다시 인코딩해서 잇는다(구간의 형식이 달라도 된다). 느리다 — 복사로 잇지 못할 때만 쓴다."""
        ...

    def verify(self, joined: Path, parts: Sequence[Path]) -> None:
        """이은 파일을 실제로 풀어 본다: 구간 경계 뒤가 오류 없이 풀리고, 길이가 구간 길이의 합과 맞나.
        아니면 `RemuxError`."""
        ...


class FfmpegRemuxer:
    """ffmpeg 스트림 복사. WebM은 색인(Cues)을 앞에, MP4는 `moov`를 앞에 둔다(탐색이 빨라진다)."""

    def __init__(self, ffmpeg: str, *, timeout_sec: float = 300.0) -> None:
        self._ffmpeg = ffmpeg
        self._timeout = timeout_sec

    @classmethod
    def detect(cls, path: str | None = None) -> FfmpegRemuxer | None:
        found = shutil.which(path or "ffmpeg")
        return cls(found) if found else None

    def remux(self, source: Path, target: Path, mime: str) -> int | None:
        # 트랙을 번호가 아니라 종류로 고른다: 녹화기마다 영상·소리 트랙의 순서가 다를 수 있다
        selection = ["-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy"]
        self._convert(["-fflags", "+genpts", "-i", str(source)], selection, target, mime)
        if target.stat().st_size < source.stat().st_size * MIN_REMUX_RATIO:
            target.unlink(missing_ok=True)
            raise RemuxError("옮겨 담은 파일이 원본보다 훨씬 작습니다")
        return self.duration_ms(target)

    def concat(self, parts: Sequence[Path], target: Path, mime: str) -> int | None:
        blocker = copy_join_blocker([self.probe(part) for part in parts])
        if blocker is not None:
            raise RemuxError(f"스트림 복사로 이을 수 없습니다: {blocker}")
        listing = target.with_name(f".{target.name}.list.txt")
        # concat 목록의 작은따옴표 규칙: 경로 안의 작은따옴표는 닫고·이스케이프하고·다시 연다
        lines = [f"file '{str(part.resolve()).replace(_QUOTE, _ESCAPED_QUOTE)}'" for part in parts]
        listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            self._convert(
                ["-f", "concat", "-safe", "0", "-i", str(listing)],
                ["-map", "0", "-c", "copy"],
                target,
                mime,
            )
        finally:
            listing.unlink(missing_ok=True)
        return self.duration_ms(target)

    def reencode(self, parts: Sequence[Path], target: Path, mime: str) -> int | None:
        infos = [self.probe(part) for part in parts]
        video = next((info.video for info in infos if info.video is not None), None)
        audio = next((info.audio for info in infos if info.audio is not None), None)
        if video is None and audio is None:
            raise RemuxError("이을 영상·소리 트랙이 없습니다")
        width, height = _even_size(video)
        layout = "mono" if audio is not None and audio.params[1:] == ("mono",) else "stereo"
        inputs: list[str] = []
        graph: list[str] = []
        labels: list[str] = []
        for index, (part, info) in enumerate(zip(parts, infos, strict=True)):
            inputs += ["-i", str(part)]
            missing = (video is not None and info.video is None) or (
                audio is not None and info.audio is None
            )
            if missing and not info.duration_ms:
                raise RemuxError(f"{index}번 구간의 길이를 몰라 빈 트랙을 채울 수 없습니다")
            seconds = f"{(info.duration_ms or 0) / 1000:.3f}"
            if video is not None:
                graph.append(
                    f"[{index}:v:0]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{index}]"
                    if info.video is not None
                    else f"color=c=black:s={width}x{height}:r={FILLER_FPS}:d={seconds},"
                    f"format=yuv420p[v{index}]"
                )
                labels.append(f"[v{index}]")
            if audio is not None:
                graph.append(
                    f"[{index}:a:0]aresample={FILLER_SAMPLE_RATE},"
                    f"aformat=sample_rates={FILLER_SAMPLE_RATE}:channel_layouts={layout}[a{index}]"
                    if info.audio is not None
                    else f"anullsrc=r={FILLER_SAMPLE_RATE}:cl={layout},atrim=duration={seconds}"
                    f"[a{index}]"
                )
                labels.append(f"[a{index}]")
        has_video, has_audio = int(video is not None), int(audio is not None)
        graph.append(
            f"{''.join(labels)}concat=n={len(parts)}:v={has_video}:a={has_audio}"
            + ("[v]" if has_video else "")
            + ("[a]" if has_audio else "")
        )
        selection = ["-filter_complex", ";".join(graph)]
        selection += (["-map", "[v]"] if has_video else []) + (["-map", "[a]"] if has_audio else [])
        total_sec = sum(info.duration_ms or 0 for info in infos) / 1000
        size_bits = sum(part.stat().st_size for part in parts) * 8
        low, high = REENCODE_BITRATE_RANGE
        bitrate = int(min(high, max(low, size_bits / total_sec if total_sec else low)))
        selection += [*REENCODE_CODECS[mime], "-b:v", str(bitrate)]
        timeout = max(self._timeout, total_sec * REENCODE_TIMEOUT_PER_SEC)
        self._convert(inputs, selection, target, mime, timeout=timeout)
        return self.duration_ms(target)

    def verify(self, joined: Path, parts: Sequence[Path]) -> None:
        infos = [self.probe(part) for part in parts]
        result = self.probe(joined)
        if not result.ordered:
            raise RemuxError(f"이은 파일의 트랙이 영상 → 소리 순서가 아닙니다({result.streams})")
        total = result.duration_ms
        lengths = [info.duration_ms for info in infos]
        if any(length is None for length in lengths):
            # 구간의 길이를 몰라 경계를 정할 수 없다: 처음부터 끝까지 풀어 본다
            self._decode(joined, result, 0.0, None)
            return
        expected = sum(length or 0 for length in lengths)
        slack = max(JOIN_DURATION_SLACK_MS, expected * JOIN_DURATION_SLACK_RATIO)
        if total is None or abs(total - expected) > slack:
            raise RemuxError(
                f"이은 파일의 길이({total}ms)가 구간 길이의 합({expected}ms)과 다릅니다"
            )
        boundary = 0
        for length in lengths[:-1]:
            boundary += length or 0
            start = max(0.0, boundary / 1000 - CHECK_BEFORE_SEC)
            self._decode(joined, result, start, CHECK_WINDOW_SEC)

    def probe(self, path: Path) -> MediaInfo:
        """`ffmpeg -i`가 알려 주는 길이와 트랙. 출력이 없어 종료 코드는 늘 실패지만 정보는 찍힌다."""
        try:
            done = subprocess.run(
                [self._ffmpeg, "-hide_banner", "-nostdin", "-i", str(path)],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return MediaInfo(duration_ms=None, streams=())
        return parse_media_info(done.stderr.decode("utf-8", "replace"))

    def duration_ms(self, path: Path) -> int | None:
        return self.probe(path).duration_ms

    def _decode(
        self, path: Path, info: MediaInfo, start_sec: float, length_sec: float | None
    ) -> None:
        """`start_sec`부터 `length_sec`초(None이면 끝까지)를 풀어 본다. 풀리지 않으면 `RemuxError`.

        트랙마다 풀린 프레임 수를 센다(`framecrc`): 오류 줄이 풀린 프레임에 비해 많거나, 어느 트랙에서
        프레임이 하나도 나오지 않으면 깨진 것이다. 읽는 범위는 입력 쪽(`-i` 앞)에서 정한다 — 결과 쪽에서
        자르면 그 뒤까지 읽어 들인다.
        """
        window = ["-ss", f"{start_sec:.3f}"]
        if length_sec is not None:
            window += ["-t", f"{length_sec:.3f}"]
        command = [self._ffmpeg, "-hide_banner", "-nostdin", "-v", "error", *window,
                   "-i", str(path), "-map", "0", "-f", "framecrc", "-"]  # fmt: skip
        try:
            done = subprocess.run(command, capture_output=True, timeout=self._timeout, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise RemuxError(f"이은 파일을 풀어 보지 못했습니다: {exc}") from exc
        frames = [0] * len(info.streams)
        for line in done.stdout.decode("ascii", "replace").splitlines():
            index, _, rest = line.partition(",")
            if rest and index.strip().isdigit() and int(index) < len(frames):
                frames[int(index)] += 1
        errors = [line for line in done.stderr.decode("utf-8", "replace").splitlines() if line]
        where = f"{start_sec:.1f}초 뒤"
        if done.returncode != 0:
            raise RemuxError(f"이은 파일을 {where}에서 풀지 못했습니다: {errors[-3:]}")
        if len(errors) > DECODE_ERROR_FLOOR + DECODE_ERROR_RATIO * sum(frames):
            raise RemuxError(
                f"이은 파일이 {where}에서 풀리지 않습니다(오류 {len(errors)}줄, 프레임 {frames}): "
                f"{errors[:3]}"
            )
        long_enough = length_sec is None or length_sec >= MIN_FRAMES_WINDOW_SEC
        if long_enough and 0 in frames:
            raise RemuxError(
                f"이은 파일의 {where}에서 프레임이 나오지 않는 트랙이 있습니다({frames})"
            )

    def _convert(
        self,
        source_args: list[str],
        selection: list[str],
        target: Path,
        mime: str,
        *,
        timeout: float | None = None,
    ) -> None:
        """형식에 맞는 옵션을 차례로 시도한다(오래된 ffmpeg는 `-cues_to_front`를 모른다)."""
        if mime == "video/mp4":
            attempts = [["-movflags", "+faststart", "-f", "mp4"]]
        else:
            attempts = [["-cues_to_front", "1", "-f", "webm"], ["-f", "webm"], ["-f", "matroska"]]
        error = "ffmpeg를 실행하지 못했습니다"
        for flags in attempts:
            command = [
                self._ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                *source_args, *selection, *flags, str(target),
            ]  # fmt: skip
            try:
                done = subprocess.run(
                    command, capture_output=True, timeout=timeout or self._timeout, check=False
                )
            except (OSError, subprocess.SubprocessError) as exc:
                error = str(exc)
                continue
            if done.returncode == 0 and target.exists() and target.stat().st_size > 0:
                return
            error = done.stderr.decode("utf-8", "replace").strip()[-400:]
        target.unlink(missing_ok=True)
        raise RemuxError(error)


def _even_size(video: StreamInfo | None) -> tuple[int, int]:
    """다시 인코딩할 영상의 크기: 첫 영상 트랙의 크기(yuv420p는 짝수여야 한다)."""
    try:
        width, height = (int(video.params[2]), int(video.params[3])) if video else (0, 0)
    except (ValueError, IndexError):
        width, height = 0, 0
    if width <= 0 or height <= 0:
        return 640, 360
    return width - width % 2, height - height % 2


class _FileChunkWriter:
    def __init__(self, handle: BinaryIO, offset: int, on_commit: Callable[[int], None]) -> None:
        self._handle = handle
        self._offset = offset
        self._written = 0
        self._on_commit = on_commit

    def write(self, block: bytes) -> None:
        self._handle.write(block)
        self._written += len(block)

    def commit(self) -> int:
        self._handle.close()
        self._on_commit(self._written)
        return self._written

    def abort(self) -> None:
        try:
            self._handle.truncate(self._offset)
        finally:
            self._handle.close()


class _FileMedia:
    def __init__(self, path: Path, mime: str, size_bytes: int, version: str) -> None:
        self._path = path
        self.mime = mime
        self.size_bytes = size_bytes
        self.version = version

    def chunks(self, start: int, length: int) -> Iterator[bytes]:
        with self._path.open("rb") as handle:
            handle.seek(start)
            left = length
            while left > 0:
                block = handle.read(min(READ_BLOCK, left))
                if not block:
                    return
                left -= len(block)
                yield block


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment else None


def _moment(raw: Any) -> datetime | None:
    return datetime.fromisoformat(raw) if isinstance(raw, str) else None


def _dump(recording: SessionRecording) -> dict[str, Any]:
    return {
        "version": 1,
        "session_id": recording.session_id,
        "consent_at": _iso(recording.consent_at),
        "retention_days": recording.retention_days,
        "tracks": {
            source.value: {
                "mime": track.mime,
                "status": track.status.value,
                "updated_at": _iso(track.updated_at),
                "size_bytes": track.size_bytes,
                "duration_ms": track.duration_ms,
                "finished_at": _iso(track.finished_at),
                "revision": track.revision,
                "restart_hint_ms": track.restart_hint_ms,
                "segments": [
                    {
                        "started_at_ms": segment.started_at_ms,
                        "chunk_sizes": segment.chunk_sizes,
                        "duration_ms": segment.duration_ms,
                        "merged": segment.merged,
                        "started_at_estimated": segment.started_at_estimated,
                        "last_chunk_at_ms": segment.last_chunk_at_ms,
                        "chunk_digests": segment.chunk_digests,
                    }
                    for segment in track.segments
                ],
            }
            for source, track in recording.tracks.items()
        },
    }


def _load(data: dict[str, Any]) -> SessionRecording:
    tracks: dict[RecordingSource, RecordingTrack] = {}
    for name, raw in data.get("tracks", {}).items():
        source = RecordingSource(name)
        updated_at = _moment(raw["updated_at"])
        if updated_at is None:
            raise ValueError("updated_at이 없습니다")
        tracks[source] = RecordingTrack(
            source=source,
            mime=str(raw["mime"]),
            updated_at=updated_at,
            segments=[
                RecordingSegment(
                    started_at_ms=int(item["started_at_ms"]),
                    chunk_sizes=[int(size) for size in item.get("chunk_sizes", [])],
                    duration_ms=item.get("duration_ms"),
                    merged=bool(item.get("merged", False)),
                    started_at_estimated=bool(item.get("started_at_estimated", False)),
                    last_chunk_at_ms=item.get("last_chunk_at_ms"),
                    chunk_digests=[str(value) for value in item.get("chunk_digests", [])],
                )
                for item in raw.get("segments", [])
            ],
            status=RecordingStatus(raw.get("status", "recording")),
            size_bytes=int(raw.get("size_bytes", 0)),
            duration_ms=raw.get("duration_ms"),
            finished_at=_moment(raw.get("finished_at")),
            revision=int(raw.get("revision", 0)),
            restart_hint_ms=raw.get("restart_hint_ms"),
        )
    return SessionRecording(
        session_id=str(data["session_id"]),
        consent_at=_moment(data.get("consent_at")),
        retention_days=int(data.get("retention_days", 30)),
        tracks=tracks,
    )


class FileRecordingStore:
    """`root`를 비우면 임시 폴더를 쓴다(처음 적을 때 만들고, 저장소가 사라질 때 지운다)."""

    def __init__(self, root: Path | None = None, *, remuxer: Remuxer | None = None) -> None:
        self._root = root
        self._remuxer = remuxer
        self._guard = threading.Lock()
        self._total = self._scan() if root is not None and root.exists() else 0

    @property
    def remux_available(self) -> bool:
        return self._remuxer is not None

    # ── 경로 ─────────────────────────────────────────────────────────────
    def _base(self) -> Path:
        if self._root is None:
            self._root = Path(tempfile.mkdtemp(prefix="seolmyeong-recordings-"))
            weakref.finalize(self, shutil.rmtree, str(self._root), True)
        return self._root

    def _dir(self, session_id: str) -> Path:
        if not _SAFE_ID.fullmatch(session_id):
            raise ValueError("세션 id에 쓸 수 없는 글자가 있습니다")
        return self._base() / session_id

    @staticmethod
    def _segment_name(source: RecordingSource, index: int, mime: str) -> str:
        return f"{source.value}.seg{index}.{EXTENSIONS[mime]}"

    @staticmethod
    def _output_name(source: RecordingSource, mime: str) -> str:
        return f"{source.value}.{EXTENSIONS[mime]}"

    # ── 기록 ─────────────────────────────────────────────────────────────
    def get(self, session_id: str) -> SessionRecording | None:
        if self._root is None or not _SAFE_ID.fullmatch(session_id):
            return None
        return self._read(self._root / session_id / META_FILE)

    @staticmethod
    def _read(path: Path) -> SessionRecording | None:
        try:
            return _load(json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("녹화 기록 %s을(를) 읽지 못했습니다", path, exc_info=True)
            return None

    def save(self, recording: SessionRecording) -> None:
        folder = self._dir(recording.session_id)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / META_FILE
        tmp = folder / f".{META_FILE}.{threading.get_ident()}.tmp"
        tmp.write_text(json.dumps(_dump(recording), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)

    def list_all(self) -> list[SessionRecording]:
        if self._root is None or not self._root.exists():
            return []
        found = (self._read(path) for path in sorted(self._root.glob(f"*/{META_FILE}")))
        return [recording for recording in found if recording is not None]

    # ── 조각 ─────────────────────────────────────────────────────────────
    def open_chunk(
        self, session_id: str, source: RecordingSource, segment: int, mime: str, offset: int
    ) -> ChunkWriter:
        folder = self._dir(session_id)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / self._segment_name(source, segment, mime)
        handle = path.open("ab")
        size = handle.tell()
        if size > offset:  # 앞선 요청이 적다가 끊겼다: 기록에 없는 꼬리를 잘라 낸다
            handle.truncate(offset)
            self._add(offset - size)
        elif size < offset:
            logger.warning("녹화 구간 파일이 기록보다 짧습니다 %s (%d < %d)", path, size, offset)
        return _FileChunkWriter(handle, min(size, offset), self._add)

    def _add(self, delta: int) -> None:
        with self._guard:
            self._total = max(0, self._total + delta)

    def total_bytes(self) -> int:
        with self._guard:
            return self._total

    def _scan(self) -> int:
        if self._root is None or not self._root.exists():
            return 0
        return sum(
            path.stat().st_size
            for path in self._root.glob("*/*")
            if path.is_file() and path.name != META_FILE
        )

    def _rescan(self) -> None:
        total = self._scan()
        with self._guard:
            self._total = total

    # ── 마무리 ────────────────────────────────────────────────────────────
    def finalize(self, session_id: str, source: RecordingSource, now: datetime) -> RecordingTrack:
        recording = self.get(session_id)
        track = recording.tracks.get(source) if recording else None
        if recording is None or track is None:
            raise LookupError(f"녹화가 없습니다 session={session_id} source={source.value}")
        folder = self._dir(session_id)
        track.status = RecordingStatus.PROCESSING
        self.save(recording)
        try:
            self._merge(folder, track)
            track.status = RecordingStatus.READY
            track.finished_at = now
            track.revision += 1
        except Exception:  # 조각 파일은 그대로 남는다 — 다음에 다시 정리할 수 있다
            logger.exception("녹화를 정리하지 못했습니다 session=%s source=%s", session_id, source)
            track.status = RecordingStatus.FAILED
        self.save(recording)
        self._rescan()
        return track

    def _merge(self, folder: Path, track: RecordingTrack) -> None:
        """아직 합치지 않은 구간을 재생용 파일로 옮긴다. 합친 뒤에만 그 구간 파일을 지운다.

        첫 구간은 옮겨 담아(안 되면 받은 그대로) 재생용 파일이 된다. 뒤 구간(녹화기가 다시 시작된 것)은
        새 머리로 시작해서 그대로 이어 붙이면 파일이 깨진다 — ffmpeg로 잇고 이은 파일을 풀어 확인했을 때만
        구간 파일을 지운다. 못 이으면 구간 파일을 그대로 남겨 둔다(재생용 파일에는 앞 구간만 있다. 다음 정리
        때 다시 시도한다).
        """
        output = folder / self._output_name(track.source, track.mime)
        pending: list[tuple[RecordingSegment, Path]] = []
        for index, segment in enumerate(track.segments):
            raw = folder / self._segment_name(track.source, index, track.mime)
            if segment.merged:
                continue
            if not raw.exists() or raw.stat().st_size == 0:  # 조각이 없는 구간
                raw.unlink(missing_ok=True)
                segment.duration_ms, segment.merged = 0, True
                continue
            pending.append((segment, raw))
        joined: int | None = None
        if pending and not output.exists():
            first, raw = pending.pop(0)
            fixed = folder / f".remux.{raw.name}"
            os.replace(self._remuxed(raw, fixed, track.mime, first), output)
            self._absorbed(first, raw, fixed)
        if pending:
            joined = self._append(output, pending, track.mime)
        track.duration_ms = self._duration(track, joined)
        track.size_bytes = sum(
            path.stat().st_size for path in folder.glob(f"{track.source.value}.*") if path.is_file()
        )

    @staticmethod
    def _absorbed(segment: RecordingSegment, *files: Path) -> None:
        """이 구간은 재생용 파일에 들어갔다: 구간 파일을 지우고, 어림한 시작 시각을 길이로 고친다."""
        for path in files:
            path.unlink(missing_ok=True)
        segment.merged = True
        segment.settle_start()

    def _append(
        self, output: Path, pending: list[tuple[RecordingSegment, Path]], mime: str
    ) -> int | None:
        """뒤 구간들을 재생용 파일 뒤에 잇는다. 이은 파일의 길이를 돌려준다(잇지 못했으면 None)."""
        if self._remuxer is None:
            logger.warning(
                "ffmpeg가 없어 다시 시작된 녹화 구간 %d개를 잇지 못했습니다(%s에는 앞 구간만 있습니다)",
                len(pending),
                output.name,
            )
            return None
        fixed = [raw.with_name(f".remux.{raw.name}") for _, raw in pending]
        target = output.with_name(f".join.{output.name}")
        try:
            parts = [
                self._remuxed(raw, temp, mime, segment)
                for (segment, raw), temp in zip(pending, fixed, strict=True)
            ]
            duration = self._join(self._remuxer, [output, *parts], target, mime)
            os.replace(target, output)
        except RemuxError as exc:
            logger.warning(
                "녹화 구간 %d개를 잇지 못해 구간 파일을 그대로 둡니다(%s에는 앞 구간만 있습니다): %s",
                len(pending),
                output.name,
                exc,
            )
            for temp in (*fixed, target):
                temp.unlink(missing_ok=True)
            return None
        # 이은 파일을 풀어 확인했다: 이제야 구간 원본을 지운다
        for (segment, raw), temp in zip(pending, fixed, strict=True):
            self._absorbed(segment, raw, temp)
        return duration

    @staticmethod
    def _join(remuxer: Remuxer, parts: list[Path], target: Path, mime: str) -> int | None:
        """스트림 복사로 잇고 풀어 본다. 복사로 못 잇거나 확인에 실패하면 다시 인코딩해서 한 번 더."""
        try:
            duration = remuxer.concat(parts, target, mime)
            remuxer.verify(target, parts)
            return duration
        except RemuxError as exc:
            target.unlink(missing_ok=True)
            logger.warning("녹화 구간을 다시 인코딩해 잇습니다 %s: %s", target.name, exc)
        began = time.perf_counter()
        try:
            duration = remuxer.reencode(parts, target, mime)
            remuxer.verify(target, parts)
        except RemuxError:
            target.unlink(missing_ok=True)
            raise
        logger.info(
            "녹화 구간 %d개를 다시 인코딩해 이었습니다 %s duration_ms=%s 걸린 시간=%.2f초",
            len(parts),
            target.name,
            duration,
            time.perf_counter() - began,
        )
        return duration

    @staticmethod
    def _duration(track: RecordingTrack, joined: int | None) -> int | None:
        """재생용 파일의 길이. ffmpeg가 알려 준 값이 없으면 합친 구간 길이의 합, 그것도 모르면 어림값."""
        if joined is not None:
            return joined
        merged = [segment for segment in track.segments if segment.merged]
        known = [segment.duration_ms for segment in merged]
        if known and all(value is not None for value in known):
            return sum(value or 0 for value in known)
        if len(merged) == 1:
            # 어림값: 녹화기를 시작한 때(학생 기기 시계)부터 그 구간의 마지막 조각을 받은 때(서버 시계)까지
            only = merged[0]
            ended = only.last_chunk_at_ms or int(track.updated_at.timestamp() * 1000)
            return max(0, ended - only.started_at_ms)
        return None

    def _remuxed(self, raw: Path, fixed: Path, mime: str, segment: RecordingSegment) -> Path:
        """옮겨 담은 파일(실패하면 받은 그대로). 구간의 길이도 채운다."""
        if self._remuxer is None:
            return raw
        try:
            segment.duration_ms = self._remuxer.remux(raw, fixed, mime)
        except RemuxError as exc:
            logger.warning("녹화를 옮겨 담지 못해 받은 그대로 둡니다 %s: %s", raw.name, exc)
            return raw
        return fixed

    # ── 재생·삭제 ─────────────────────────────────────────────────────────
    def media(self, session_id: str, source: RecordingSource) -> RecordingMedia | None:
        recording = self.get(session_id)
        track = recording.tracks.get(source) if recording else None
        if track is None:
            return None
        folder = self._dir(session_id)
        names = [self._output_name(source, track.mime)] + [
            self._segment_name(source, index, track.mime)
            for index, segment in enumerate(track.segments)
            if not segment.merged
        ]
        for name in names:
            path = folder / name
            if path.exists() and (size := path.stat().st_size) > 0:
                return _FileMedia(path, track.mime, size, f"{track.revision}-{size}")
        return None

    def delete(self, session_id: str) -> None:
        if self._root is None or not _SAFE_ID.fullmatch(session_id):
            return
        shutil.rmtree(self._root / session_id, ignore_errors=True)
        self._rescan()
