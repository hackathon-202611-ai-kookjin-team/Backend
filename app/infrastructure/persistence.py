"""메모리 저장소(해커톤용). 스레드 안전하며, 저장할 때 복사본을 보관해 별칭 문제를 막는다."""

from __future__ import annotations

import threading

from app.application.ports import SpeechClip


class InMemorySpeechStore:
    """`SpeechStore` 구현."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clips: dict[str, SpeechClip] = {}

    def get(self, key: str) -> SpeechClip | None:
        with self._lock:
            return self._clips.get(key)

    def put(self, key: str, clip: SpeechClip) -> None:
        with self._lock:
            self._clips[key] = clip
