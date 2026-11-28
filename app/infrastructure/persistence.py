"""메모리 저장소(해커톤용). 스레드 안전하며, 저장할 때 복사본을 보관해 별칭 문제를 막는다."""

from __future__ import annotations

import copy
import threading
from collections import OrderedDict

from app.application.errors import (
    AssignmentNotFoundError,
    ConcurrentUpdateError,
    SessionNotFoundError,
)
from app.application.ports import AudioClip, SpeechClip
from app.application.use_cases.session_start import PendingStart
from app.domain.assignment import Assignment
from app.domain.course_notes import CourseNotes, course_key
from app.domain.profile import ProfessorProfile
from app.domain.session import Session


class InMemorySessionRepository:
    """`SessionRepository` 구현. `version`으로 낙관적 잠금을 한다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def add(self, session: Session) -> None:
        with self._lock:
            if session.id in self._sessions:
                raise ConcurrentUpdateError(f"세션 {session.id}가 이미 있습니다")
            self._sessions[session.id] = copy.deepcopy(session)

    def exists(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._sessions

    def get(self, session_id: str) -> Session:
        with self._lock:
            stored = self._sessions.get(session_id)
            if stored is None:
                raise SessionNotFoundError(f"세션 {session_id}을(를) 찾을 수 없습니다")
            return copy.deepcopy(stored)

    def save(self, session: Session) -> None:
        with self._lock:
            stored = self._sessions.get(session.id)
            if stored is None:
                raise SessionNotFoundError(f"세션 {session.id}을(를) 찾을 수 없습니다")
            if stored.version != session.version:
                raise ConcurrentUpdateError("다른 요청이 먼저 세션을 바꿨습니다")
            session.version += 1
            self._sessions[session.id] = copy.deepcopy(session)

    def list_all(self) -> list[Session]:
        with self._lock:
            return [copy.deepcopy(s) for s in self._sessions.values()]

    def list_for_assignment(self, assignment_id: str) -> list[Session]:
        """복사는 그 과제의 세션만 한다(세션 하나의 복사에 제출물 전체가 딸려 온다)."""
        with self._lock:
            mine = [s for s in self._sessions.values() if s.assignment_id == assignment_id]
        return [copy.deepcopy(s) for s in mine]

    def remove(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)


class InMemoryAudioStore:
    """`AudioStore` 구현. 전체 용량 상한을 넘으면 오래된 녹음부터 지운다."""

    def __init__(self, max_total_bytes: int = 300_000_000) -> None:
        self._lock = threading.Lock()
        self._clips: OrderedDict[str, AudioClip] = OrderedDict()
        self._total = 0
        self._max_total = max_total_bytes

    def put(self, audio_id: str, clip: AudioClip) -> None:
        with self._lock:
            previous = self._clips.pop(audio_id, None)
            if previous is not None:
                self._total -= len(previous.content)
            self._clips[audio_id] = clip
            self._total += len(clip.content)
            while self._total > self._max_total and len(self._clips) > 1:
                _, evicted = self._clips.popitem(last=False)
                self._total -= len(evicted.content)

    def get(self, audio_id: str) -> AudioClip | None:
        with self._lock:
            return self._clips.get(audio_id)


class InMemoryAssignmentRepository:
    """`AssignmentRepository` 구현."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, Assignment] = {}

    def add(self, assignment: Assignment) -> None:
        with self._lock:
            self._items[assignment.id] = assignment

    def save(self, assignment: Assignment) -> None:
        self.get(assignment.id)
        with self._lock:
            self._items[assignment.id] = assignment

    def get(self, assignment_id: str) -> Assignment:
        with self._lock:
            found = self._items.get(assignment_id)
        if found is None:
            raise AssignmentNotFoundError(f"과제 {assignment_id}을(를) 찾을 수 없습니다")
        return found

    def list_all(self) -> list[Assignment]:
        with self._lock:
            return list(self._items.values())

    def remove(self, assignment_id: str) -> None:
        with self._lock:
            self._items.pop(assignment_id, None)


class InMemoryProfileStore:
    """`ProfileStore` 구현."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._profile: ProfessorProfile | None = None

    def get(self) -> ProfessorProfile | None:
        with self._lock:
            return self._profile

    def save(self, profile: ProfessorProfile) -> None:
        with self._lock:
            self._profile = profile


class InMemoryStartRegistry:
    """`StartRegistry` 구현."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: dict[str, PendingStart] = {}
        self._keys: dict[str, str] = {}

    def save_pending(self, pending: PendingStart) -> None:
        with self._lock:
            self._pending[pending.session_id] = pending

    def pending(self, session_id: str) -> PendingStart | None:
        with self._lock:
            return self._pending.get(session_id)

    def drop_pending(self, session_id: str) -> None:
        with self._lock:
            self._pending.pop(session_id, None)

    def bind_key(self, key: str, session_id: str) -> None:
        with self._lock:
            self._keys[key] = session_id

    def unbind_key(self, key: str) -> None:
        with self._lock:
            self._keys.pop(key, None)

    def session_for_key(self, key: str) -> str | None:
        with self._lock:
            return self._keys.get(key)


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


class InMemoryCourseNotesRepository:
    """`CourseNotesRepository` 구현. 수업 이름(앞뒤 공백 정리)마다 노트 하나."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, CourseNotes] = {}

    def get(self, course: str) -> CourseNotes:
        key = course_key(course)
        with self._lock:
            return self._items.get(key) or CourseNotes.empty(key)

    def save(self, notes: CourseNotes) -> None:
        with self._lock:
            self._items[course_key(notes.course)] = notes

    def list_all(self) -> list[CourseNotes]:
        with self._lock:
            return list(self._items.values())
