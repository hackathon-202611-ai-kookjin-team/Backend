"""응시 녹화 저장소 포트. 유스케이스(`use_cases/recordings.py`)는 이 모양에만 기대고,
파일·ffmpeg는 어댑터(`infrastructure/recording_store.py`)가 맡는다."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Protocol

from app.domain.recording import RecordingSource, RecordingTrack, SessionRecording


class ChunkWriter(Protocol):
    """조각 하나를 디스크에 바로 흘려 적는다(조각을 메모리에 모으지 않는다)."""

    def write(self, block: bytes) -> None: ...

    def commit(self) -> int:
        """적은 것을 확정하고 닫는다. 적은 바이트 수를 돌려준다."""
        ...

    def abort(self) -> None:
        """이번에 적은 것을 되돌리고 닫는다(한도 초과·연결 끊김)."""
        ...


class RecordingMedia(Protocol):
    """재생할 파일. `chunks`는 그 구간을 조금씩 읽어 준다(Range 요청)."""

    @property
    def mime(self) -> str: ...

    @property
    def size_bytes(self) -> int: ...

    @property
    def version(self) -> str:
        """파일이 바뀌면 달라지는 값(주소의 캐시 키)."""
        ...

    def chunks(self, start: int, length: int) -> Iterator[bytes]: ...


class RecordingStore(Protocol):
    """응시별 녹화 파일과 그 기록(동의 시각·조각 순서·상태).

    기록은 작은 파일 하나라 부를 때마다 읽는다. 같은 응시를 동시에 고치지 않게 하는 것은
    유스케이스의 몫이다(응시마다 잠금).
    """

    @property
    def remux_available(self) -> bool:
        """마무리할 때 영상을 다시 정리(탐색·길이)할 수 있나. 못 하면 받은 그대로 둔다."""
        ...

    def get(self, session_id: str) -> SessionRecording | None: ...

    def save(self, recording: SessionRecording) -> None: ...

    def list_all(self) -> list[SessionRecording]: ...

    def open_chunk(
        self, session_id: str, source: RecordingSource, segment: int, mime: str, offset: int
    ) -> ChunkWriter:
        """`segment`번 구간 파일의 `offset` 바이트 뒤에 이어 적는다.

        파일이 그보다 길면(앞선 요청이 적다가 끊겼다) 먼저 `offset`까지 잘라 낸다.
        """
        ...

    def finalize(self, session_id: str, source: RecordingSource, now: datetime) -> RecordingTrack:
        """아직 합치지 않은 구간을 재생용 파일 하나로 정리한다(오래 걸릴 수 있다 — 스레드에서 부른다).

        정리에 실패해도 받은 조각은 잃지 않는다: 받은 그대로를 재생용 파일로 둔다.
        """
        ...

    def media(self, session_id: str, source: RecordingSource) -> RecordingMedia | None:
        """재생할 파일. 정리 전이면 지금까지 받은 것. 아무것도 없으면 None."""
        ...

    def delete(self, session_id: str) -> None:
        """그 응시의 파일과 기록을 모두 지운다. 없으면 조용히 넘어간다."""
        ...

    def total_bytes(self) -> int:
        """서버에 쌓인 녹화 전체 크기."""
        ...
