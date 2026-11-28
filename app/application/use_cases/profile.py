"""교수 프로필 읽기·고치기."""

from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import ProfileStore
from app.domain.profile import ProfessorProfile


@dataclass(frozen=True, slots=True)
class UpdateProfileCommand:
    school: str
    department: str
    professor_name: str
    semester: str


class GetProfile:
    """아직 정하지 않았으면 빈 프로필을 돌려준다(화면이 안내 문구를 띄운다)."""

    def __init__(self, *, store: ProfileStore) -> None:
        self._store = store

    def execute(self) -> ProfessorProfile:
        return self._store.get() or ProfessorProfile()


class UpdateProfile:
    def __init__(self, *, store: ProfileStore) -> None:
        self._store = store

    def execute(self, command: UpdateProfileCommand) -> ProfessorProfile:
        profile = ProfessorProfile.of(
            school=command.school,
            department=command.department,
            professor_name=command.professor_name,
            semester=command.semester,
        )
        self._store.save(profile)
        return profile
