"""넘겨줘 메모리 저장소. 스레드 안전하며, 저장할 때 복사본을 보관해 별칭 문제를 막는다.

문서·녹음 바이트도 메모리에 둔다. 디스크 저장소(`NEOMGYEOJWO_STORE=file`, 기본)는 이것을 감싼
`file_stores.FileHandoverRepository`다.
"""

from __future__ import annotations

import copy
import threading

from app.application.errors import ConcurrentUpdateError
from app.application.handover_ports import StoredFile
from app.domain.handover import Handover, HandoverNotFoundError


class InMemoryHandoverRepository:
    """`HandoverRepository` 구현. `version`으로 낙관적 잠금을 한다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handovers: dict[str, Handover] = {}
        self._files: dict[str, StoredFile] = {}

    def add(self, handover: Handover) -> None:
        with self._lock:
            if handover.id in self._handovers:
                raise ConcurrentUpdateError(f"인수인계 {handover.id}가 이미 있습니다")
            self._handovers[handover.id] = copy.deepcopy(handover)

    def get(self, handover_id: str) -> Handover:
        with self._lock:
            stored = self._handovers.get(handover_id)
            if stored is None:
                raise HandoverNotFoundError(f"인수인계 {handover_id}를 찾을 수 없습니다")
            return copy.deepcopy(stored)

    def save(self, handover: Handover) -> None:
        with self._lock:
            stored = self._handovers.get(handover.id)
            if stored is None:
                raise HandoverNotFoundError(f"인수인계 {handover.id}를 찾을 수 없습니다")
            if stored.version != handover.version:
                raise ConcurrentUpdateError("다른 요청이 먼저 인수인계를 바꿨습니다")
            handover.version += 1
            self._handovers[handover.id] = copy.deepcopy(handover)

    def remove(self, handover_id: str) -> None:
        with self._lock:
            self._handovers.pop(handover_id, None)
            prefix = f"{handover_id}/"
            for key in [k for k in self._files if k.startswith(prefix)]:
                del self._files[key]

    def find_demo_seed(self) -> Handover | None:
        with self._lock:
            found = next((h for h in self._handovers.values() if h.demo_seed), None)
            return copy.deepcopy(found) if found is not None else None

    def put_file(self, key: str, file: StoredFile) -> None:
        with self._lock:
            self._files[key] = file

    def get_file(self, key: str) -> StoredFile | None:
        with self._lock:
            return self._files.get(key)
