"""원격 시험 고빈도 데이터용 메모리 저장소(프레임 링 버퍼, 접속 상태, 페어링, 관찰 기록)."""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from datetime import datetime

from app.domain.exam import (
    ChannelKind,
    ChannelPresence,
    DeviceBinding,
    Frame,
    Observation,
    PairToken,
    ScreenSurface,
)


class InMemoryFrameStore:
    """`FrameStore` 구현. 세션·채널마다 최근 `capacity`장만 남긴다."""

    def __init__(self, capacity_per_channel: int = 600) -> None:
        self._lock = threading.Lock()
        self._capacity = capacity_per_channel
        self._rings: dict[tuple[str, ChannelKind], deque[Frame]] = defaultdict(deque)
        self._index: dict[str, Frame] = {}

    def put(self, frame: Frame) -> None:
        with self._lock:
            ring = self._rings[(frame.session_id, frame.channel)]
            ring.append(frame)
            self._index[frame.id] = frame
            while len(ring) > self._capacity:
                evicted = ring.popleft()
                self._index.pop(evicted.id, None)

    def get(self, frame_id: str) -> Frame | None:
        with self._lock:
            return self._index.get(frame_id)

    def between(
        self, session_id: str, channel: ChannelKind, start_ms: int, end_ms: int
    ) -> list[Frame]:
        with self._lock:
            ring = self._rings.get((session_id, channel), deque())
            frames = [f for f in ring if start_ms <= f.captured_at_ms <= end_ms]
        return sorted(frames, key=lambda f: f.captured_at_ms)


class InMemoryPresenceTracker:
    """`PresenceTracker` 구현."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._presence: dict[str, ChannelPresence] = defaultdict(ChannelPresence)

    def touch(self, session_id: str, channel: ChannelKind, at: datetime) -> None:
        with self._lock:
            self._presence[session_id].last_seen[channel] = at

    def set_screen_surface(self, session_id: str, surface: ScreenSurface) -> None:
        with self._lock:
            self._presence[session_id].screen_surface = surface

    def snapshot(self, session_id: str) -> ChannelPresence:
        with self._lock:
            current = self._presence.get(session_id) or ChannelPresence()
            return ChannelPresence(
                last_seen=dict(current.last_seen), screen_surface=current.screen_surface
            )


class InMemoryPairingStore:
    """`PairingStore` 구현. 토큰 꺼내기는 원자적이라 같은 토큰을 두 번 쓸 수 없다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, PairToken] = {}
        self._devices: dict[str, DeviceBinding] = {}

    def save_token(self, token: PairToken) -> None:
        with self._lock:
            self._tokens[token.token] = token

    def take_token(self, token: str) -> PairToken | None:
        with self._lock:
            return self._tokens.pop(token, None)

    def save_device(self, device: DeviceBinding) -> None:
        with self._lock:
            self._devices[device.upload_token] = device

    def find_device(self, upload_token: str) -> DeviceBinding | None:
        with self._lock:
            return self._devices.get(upload_token)


class InMemoryObservationLog:
    """`ObservationLog` 구현. 세션마다 최근 `capacity`건."""

    def __init__(self, capacity_per_session: int = 2_000) -> None:
        self._lock = threading.Lock()
        self._capacity = capacity_per_session
        self._logs: dict[str, deque[Observation]] = defaultdict(deque)

    def append(self, session_id: str, observations: list[Observation]) -> int:
        with self._lock:
            log = self._logs[session_id]
            log.extend(observations)
            while len(log) > self._capacity:
                log.popleft()
            return len(observations)

    def list(self, session_id: str) -> list[Observation]:
        with self._lock:
            return list(self._logs.get(session_id, ()))
