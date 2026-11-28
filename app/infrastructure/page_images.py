"""쪽 그림 보관소(메모리). 원본 PNG와 너비별로 줄인 PNG를 함께 둔다."""

from __future__ import annotations

import io
import threading
from collections import OrderedDict

from PIL import Image

MAX_RESIZED_PER_KEY = 4


class InMemoryPageImageStore:
    """`PageImageStore` 구현. 전체 용량 상한을 넘으면 가장 오래 안 쓴 그림부터 지운다."""

    def __init__(self, max_total_bytes: int = 400_000_000) -> None:
        self._lock = threading.Lock()
        self._originals: OrderedDict[str, bytes] = OrderedDict()
        self._resized: dict[tuple[str, int], bytes] = {}
        self._total = 0
        self._max_total = max_total_bytes

    def has(self, key: str) -> bool:
        with self._lock:
            return key in self._originals

    def put(self, key: str, png: bytes) -> None:
        with self._lock:
            previous = self._originals.pop(key, None)
            if previous is not None:
                self._total -= len(previous)
            self._originals[key] = png
            self._total += len(png)
            self._evict()

    def get(self, key: str, width: int | None = None) -> bytes | None:
        with self._lock:
            original = self._originals.get(key)
            if original is None:
                return None
            self._originals.move_to_end(key)
            if width is None:
                return original
            cached = self._resized.get((key, width))
            if cached is not None:
                return cached
        resized = _resize(original, width)
        with self._lock:
            if key in self._originals and resized is not original:
                self._resized[(key, width)] = resized
                self._total += len(resized)
                mine = [k for k in self._resized if k[0] == key]
                for old in mine[:-MAX_RESIZED_PER_KEY]:
                    self._total -= len(self._resized.pop(old))
                self._evict()
        return resized

    def _evict(self) -> None:
        while self._total > self._max_total and len(self._originals) > 1:
            key, evicted = self._originals.popitem(last=False)
            self._total -= len(evicted)
            for k in [k for k in self._resized if k[0] == key]:
                self._total -= len(self._resized.pop(k))


def _resize(png: bytes, width: int) -> bytes:
    with Image.open(io.BytesIO(png)) as image:
        if image.width <= width:
            return png
        height = max(1, round(image.height * width / image.width))
        small = image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    small.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
