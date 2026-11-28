"""디스크에 남는 저장소(개발 서버용). 서버를 다시 켜도(`--reload` 포함) 응시가 이어진다.

메모리 저장소를 그대로 쓰고, 바뀐 항목만 한 파일씩 `data_dir` 아래에 적는다. 쓰기는 임시 파일에 쓴 뒤
이름을 바꿔(원자적) 반쯤 쓴 파일이 남지 않는다. 켤 때 폴더를 읽어 메모리를 채운다.

형식은 pickle이되 **데이터클래스는 필드 이름과 함께** 적는다(`named_dumps`). 읽을 때 지금 코드에 있는
필드만 채우므로, 코드가 바뀌어도 저장된 데이터가 살아남는다.
- 새 필드가 생겼다 → 옛 파일에는 그 값이 없으니 데이터클래스의 기본값을 쓴다(그래서 새 필드에는 기본값을 둔다).
- 필드가 없어졌다 → 옛 파일의 그 값은 버린다.
- 그래도 못 읽는 파일(클래스가 없어짐, 기본값 없는 새 필드, 깨진 파일)은 **그 파일만** `_broken/`으로
  옮기고 나머지는 그대로 읽는다 — 저장소가 깨져도 서버는 뜬다.
외부에서 받은 파일을 이 폴더에 두지 않는다(pickle은 믿는 파일만 읽는다).
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import logging
import os
import pickle
import shutil
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.application.handover_ports import StoredFile
from app.application.ports import AudioClip, SpeechClip
from app.application.use_cases.session_start import PendingStart, PendingStatus
from app.domain.assignment import Assignment
from app.domain.course_notes import CourseNotes, course_key
from app.domain.exam import DeviceBinding, Frame, Observation, PairToken
from app.domain.handover import Handover
from app.domain.profile import ProfessorProfile
from app.domain.session import Session
from app.infrastructure.exam_stores import (
    InMemoryFrameStore,
    InMemoryObservationLog,
    InMemoryPairingStore,
)
from app.infrastructure.handover_store import InMemoryHandoverRepository
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.persistence import (
    InMemoryAssignmentRepository,
    InMemoryAudioStore,
    InMemoryCourseNotesRepository,
    InMemorySessionRepository,
    InMemorySpeechStore,
    InMemoryStartRegistry,
)

logger = logging.getLogger(__name__)

SUFFIX = ".pkl"
MAGIC = b"seolmyeong-named-1\n"  # 이 머리말이 있으면 필드 이름과 함께 적은 파일이다
SCHEMA_FILE = "schema.txt"
# 예전 형식(필드 이름 없이 순서대로 적음)을 마지막으로 쓴 코드의 도메인 지문. 이 지문이 적힌 폴더의
# 옛 파일은 지금 코드로 읽을 수 있다(그 뒤로 저장되는 클래스에는 필드를 끝에만 더했다) → 새 형식으로 옮긴다.
LEGACY_SCHEMA = "ec18355b39b1b9b52bf052e866666a28e0e7adcb"


def _restore(cls: type, names: tuple[str, ...], values: tuple[Any, ...]) -> Any:
    """필드 이름으로 데이터클래스를 되살린다. 없는 값은 기본값, 모르는 이름은 버린다."""
    given = dict(zip(names, values, strict=True))
    obj: Any = object.__new__(cls)
    for field in dataclasses.fields(cls):
        if field.name in given:
            value = given[field.name]
        elif field.default is not dataclasses.MISSING:
            value = field.default
        elif field.default_factory is not dataclasses.MISSING:
            value = field.default_factory()
        else:
            raise ValueError(f"{cls.__name__}.{field.name}: 저장된 값도 기본값도 없습니다")
        object.__setattr__(obj, field.name, value)
    return obj


class _NamedPickler(pickle.Pickler):
    """데이터클래스를 (클래스, 필드 이름들, 값들)로 적는다."""

    def reducer_override(self, obj: Any) -> Any:
        cls = type(obj)
        if not dataclasses.is_dataclass(cls):
            return NotImplemented
        names: list[str] = []
        values: list[Any] = []
        for field in dataclasses.fields(cls):
            try:
                values.append(getattr(obj, field.name))
            except AttributeError:  # 값이 없는 칸(예전 형식에서 온, 새로 생긴 필드)
                continue
            names.append(field.name)
        return _restore, (cls, tuple(names), tuple(values))


def named_dumps(value: object) -> bytes:
    buffer = io.BytesIO()
    buffer.write(MAGIC)
    _NamedPickler(buffer, protocol=pickle.HIGHEST_PROTOCOL).dump(value)
    return buffer.getvalue()


def named_loads(data: bytes) -> Any:
    if not data.startswith(MAGIC):
        raise ValueError("필드 이름과 함께 적은 파일이 아닙니다")
    return pickle.loads(data[len(MAGIC) :])


def prepare_data_dir(root: Path) -> Path:
    """폴더를 만들고, 예전 형식으로 적힌 파일이 있으면 새 형식으로 옮겨 적는다.

    예전 형식은 필드 순서에 기대므로 그 뒤 필드가 바뀌면 값이 밀린다. 믿을 수 있는 폴더
    (`schema.txt`가 `LEGACY_SCHEMA`)의 파일만 읽어 새 형식으로 다시 적고, 그렇지 않거나 읽지 못한
    파일은 `_old/<시각>/`으로 비켜 둔다(파일 단위 — 나머지는 그대로 쓴다).
    """
    root.mkdir(parents=True, exist_ok=True)
    marker = root / SCHEMA_FILE
    trusted = marker.exists() and marker.read_text().strip() == LEGACY_SCHEMA
    aside = root / "_old" / time.strftime("%Y%m%d-%H%M%S")
    moved = migrated = 0
    for path in sorted(root.rglob(f"*{SUFFIX}")):
        if "_old" in path.parts or "_broken" in path.parts:
            continue
        data = path.read_bytes()
        if data.startswith(MAGIC):
            continue
        try:
            if not trusted:
                raise ValueError("어느 코드가 적었는지 알 수 없는 예전 형식")
            fresh = named_dumps(pickle.loads(data))
            named_loads(fresh)  # 지금 코드로 되읽히는지 확인하고 나서 바꾼다
        except Exception:
            target = aside / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), target)
            moved += 1
            continue
        tmp = path.with_name(f".{path.name}.migrate.tmp")
        tmp.write_bytes(fresh)
        os.replace(tmp, path)
        migrated += 1
    if migrated:
        logger.info("예전 형식 파일 %d개를 새 형식으로 옮겨 적었습니다", migrated)
    if moved:
        logger.warning("읽을 수 없는 예전 형식 파일 %d개를 %s(으)로 옮겼습니다", moved, aside)
    marker.unlink(missing_ok=True)
    return root


class PickleFolder:
    """키 하나 = 파일 하나. 파일 이름은 키의 해시라 키에 `/`·`:`가 있어도 된다."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, key: str) -> Path:
        return self._root / (hashlib.sha1(key.encode()).hexdigest() + SUFFIX)

    def write(self, key: str, value: object) -> None:
        data = named_dumps((key, value))
        target = self._path(key)
        tmp = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
        with self._lock:
            tmp.write_bytes(data)
            os.replace(tmp, target)

    def delete(self, key: str) -> None:
        with self._lock:
            self._path(key).unlink(missing_ok=True)

    def load(self) -> Iterator[tuple[str, Any]]:
        for path in sorted(self._root.glob(f"*{SUFFIX}"), key=lambda p: p.stat().st_mtime):
            try:
                key, value = named_loads(path.read_bytes())
            except Exception:  # 깨졌거나 지금 코드로는 되살릴 수 없는 파일: 이 파일만 비켜 둔다
                logger.warning(
                    "저장된 파일 %s을(를) 읽지 못해 건너뜁니다", path.name, exc_info=True
                )
                broken = self._root / "_broken"
                broken.mkdir(exist_ok=True)
                os.replace(path, broken / path.name)
                continue
            yield key, value


class FileSessionRepository(InMemorySessionRepository):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self._files = PickleFolder(root)
        for key, session in self._files.load():
            if isinstance(session, Session):
                self._sessions[key] = session
        self._write_lock = threading.Lock()

    def _flush(self, session_id: str) -> None:
        with self._write_lock:
            with self._lock:
                stored = self._sessions.get(session_id)
            if stored is not None:
                self._files.write(session_id, stored)

    def add(self, session: Session) -> None:
        super().add(session)
        self._flush(session.id)

    def save(self, session: Session) -> None:
        super().save(session)
        self._flush(session.id)

    def remove(self, session_id: str) -> None:
        super().remove(session_id)
        self._files.delete(session_id)


class FileAssignmentRepository(InMemoryAssignmentRepository):
    def __init__(self, root: Path) -> None:
        super().__init__()
        self._files = PickleFolder(root)
        for key, assignment in self._files.load():
            if isinstance(assignment, Assignment):
                # 배점이 생기기 전에 저장된 과제는 고르게 나눈 배점으로 읽는다(채점 설정은 기본값)
                self._items[key] = assignment.with_weights_filled()

    def add(self, assignment: Assignment) -> None:
        super().add(assignment)
        self._files.write(assignment.id, assignment)

    def save(self, assignment: Assignment) -> None:
        super().save(assignment)
        self._files.write(assignment.id, assignment)

    def remove(self, assignment_id: str) -> None:
        super().remove(assignment_id)
        self._files.delete(assignment_id)


class FileStartRegistry(InMemoryStartRegistry):
    """접수 기록과 멱등 키를 디스크에도 적는다. 켤 때 `generating`으로 남은 접수는 실패로 돌린다
    (질문을 만들던 서버가 꺼졌다 — 그대로 두면 학생 화면이 끝없이 기다린다)."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self._pending_files = PickleFolder(root / "pending")
        self._key_files = PickleFolder(root / "keys")
        for _, pending in self._pending_files.load():
            if not isinstance(pending, PendingStart):
                continue
            if pending.status is PendingStatus.GENERATING:
                pending.interrupted()
                self._pending_files.write(pending.session_id, pending)
                logger.warning("멈춘 질문 생성 접수 %s을(를) 실패로 돌렸습니다", pending.session_id)
            super().save_pending(pending)
        for key, session_id in self._key_files.load():
            if isinstance(session_id, str):
                super().bind_key(key, session_id)

    def save_pending(self, pending: PendingStart) -> None:
        super().save_pending(pending)
        self._pending_files.write(pending.session_id, pending)

    def drop_pending(self, session_id: str) -> None:
        super().drop_pending(session_id)
        self._pending_files.delete(session_id)

    def bind_key(self, key: str, session_id: str) -> None:
        super().bind_key(key, session_id)
        self._key_files.write(key, session_id)

    def unbind_key(self, key: str) -> None:
        super().unbind_key(key)
        self._key_files.delete(key)


class FileSpeechStore(InMemorySpeechStore):
    """읽어 준 소리를 디스크에도 둔다 — 서버를 다시 켜도 같은 문장을 다시 만들지 않는다."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self._files = PickleFolder(root)
        for key, clip in self._files.load():
            if isinstance(clip, SpeechClip):
                super().put(key, clip)

    def put(self, key: str, clip: SpeechClip) -> None:
        super().put(key, clip)
        self._files.write(key, clip)


class FileProfileStore:
    """`ProfileStore` 구현."""

    KEY = "profile"

    def __init__(self, root: Path) -> None:
        self._files = PickleFolder(root)
        self._profile: ProfessorProfile | None = None
        for _, value in self._files.load():
            if isinstance(value, ProfessorProfile):
                self._profile = value

    def get(self) -> ProfessorProfile | None:
        return self._profile

    def save(self, profile: ProfessorProfile) -> None:
        self._profile = profile
        self._files.write(self.KEY, profile)


class FileAudioStore(InMemoryAudioStore):
    def __init__(self, root: Path, max_total_bytes: int = 300_000_000) -> None:
        super().__init__(max_total_bytes=max_total_bytes)
        self._files = PickleFolder(root)
        for key, clip in self._files.load():
            if isinstance(clip, AudioClip):
                super().put(key, clip)

    def put(self, audio_id: str, clip: AudioClip) -> None:
        before = self._keys()
        super().put(audio_id, clip)
        self._files.write(audio_id, clip)
        for evicted in before - self._keys():
            self._files.delete(evicted)

    def _keys(self) -> set[str]:
        with self._lock:
            return set(self._clips)


class FilePageImageStore(InMemoryPageImageStore):
    """쪽 그림 원본만 적는다(줄인 그림은 다시 만들 수 있다)."""

    def __init__(self, root: Path, max_total_bytes: int = 400_000_000) -> None:
        super().__init__(max_total_bytes=max_total_bytes)
        self._files = PickleFolder(root)
        for key, png in self._files.load():
            if isinstance(png, bytes):
                super().put(key, png)

    def put(self, key: str, png: bytes) -> None:
        before = self._keys()
        super().put(key, png)
        self._files.write(key, png)
        for evicted in before - self._keys():
            self._files.delete(evicted)

    def _keys(self) -> set[str]:
        with self._lock:
            return set(self._originals)


class FileFrameStore(InMemoryFrameStore):
    def __init__(self, root: Path, capacity_per_channel: int = 600) -> None:
        super().__init__(capacity_per_channel=capacity_per_channel)
        self._files = PickleFolder(root)
        for _, frame in self._files.load():
            if isinstance(frame, Frame):
                super().put(frame)

    def put(self, frame: Frame) -> None:
        before = self._keys()
        super().put(frame)
        self._files.write(frame.id, frame)
        for evicted in before - self._keys():
            self._files.delete(evicted)

    def _keys(self) -> set[str]:
        with self._lock:
            return set(self._index)


class FileObservationLog(InMemoryObservationLog):
    """세션마다 파일 하나(그 세션의 관찰 전체)."""

    def __init__(self, root: Path, capacity_per_session: int = 2_000) -> None:
        super().__init__(capacity_per_session=capacity_per_session)
        self._files = PickleFolder(root)
        for key, items in self._files.load():
            if isinstance(items, list):
                super().append(key, [o for o in items if isinstance(o, Observation)])

    def append(self, session_id: str, observations: list[Observation]) -> int:
        count = super().append(session_id, observations)
        self._files.write(session_id, self.list(session_id))
        return count


class FilePairingStore(InMemoryPairingStore):
    """측면 카메라 페어링을 디스크에 남긴다 — 서버를 다시 켜도(코드 갱신·도커 재배포) 휴대폰이 끊기지 않게.

    - 기기(`DeviceBinding`, 업로드 토큰): 업로드 토큰마다 파일 하나. 휴대폰은 같은 토큰으로 계속 올린다.
    - QR 토큰(`PairToken`, 약 10분·일회용): 토큰마다 파일 하나. 쓰면 지우고, 켤 때 만료된 것은 지운다.
    """

    def __init__(self, root: Path, *, now: datetime | None = None) -> None:
        super().__init__()
        self._token_files = PickleFolder(root / "tokens")
        self._device_files = PickleFolder(root / "devices")
        current = now or datetime.now(UTC)
        for key, token in self._token_files.load():
            if isinstance(token, PairToken) and token.expires_at >= current:
                self._tokens[key] = token
            else:
                self._token_files.delete(key)
        for key, device in self._device_files.load():
            if isinstance(device, DeviceBinding):
                self._devices[key] = device

    def save_token(self, token: PairToken) -> None:
        super().save_token(token)
        self._token_files.write(token.token, token)

    def take_token(self, token: str) -> PairToken | None:
        taken = super().take_token(
            token
        )  # 꺼내기는 메모리에서 원자적 — 같은 토큰을 두 번 쓸 수 없다
        if taken is not None:
            self._token_files.delete(token)
        return taken

    def save_device(self, device: DeviceBinding) -> None:
        super().save_device(device)
        self._device_files.write(device.upload_token, device)


class FileCourseNotesRepository(InMemoryCourseNotesRepository):
    """수업마다 파일 하나(그 수업의 노트 전체)."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        self._files = PickleFolder(root)
        for _, notes in self._files.load():
            if isinstance(notes, CourseNotes):
                super().save(notes)

    def save(self, notes: CourseNotes) -> None:
        super().save(notes)
        self._files.write(course_key(notes.course), self.get(notes.course))


class FileHandoverRepository(InMemoryHandoverRepository):
    """서버를 다시 켜도 인수인계가 이어지는 파일 저장소.

    인수인계 하나 = 파일 하나(PickleFolder). 문서·녹음 바이트는 별도 폴더에 키마다 파일 하나.
    """

    def __init__(self, root: Path) -> None:
        super().__init__()
        self._folder = PickleFolder(root / "handovers")
        self._blobs = PickleFolder(root / "handover_files")
        for _, handover in self._folder.load():
            if isinstance(handover, Handover):
                with self._lock:
                    self._handovers[handover.id] = handover
        for key, blob in self._blobs.load():
            if isinstance(blob, StoredFile):
                with self._lock:
                    self._files[key] = blob

    def add(self, handover: Handover) -> None:
        super().add(handover)
        self._flush(handover.id)

    def save(self, handover: Handover) -> None:
        super().save(handover)
        self._flush(handover.id)

    def remove(self, handover_id: str) -> None:
        prefix = f"{handover_id}/"
        with self._lock:
            keys = [k for k in self._files if k.startswith(prefix)]
        super().remove(handover_id)
        self._folder.delete(handover_id)
        for key in keys:
            self._blobs.delete(key)

    def put_file(self, key: str, file: StoredFile) -> None:
        super().put_file(key, file)
        self._blobs.write(key, file)

    def _flush(self, handover_id: str) -> None:
        with self._lock:
            stored = self._handovers.get(handover_id)
        if stored is not None:
            self._folder.write(handover_id, stored)
