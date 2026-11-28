"""교수 프로필: 첫 화면 머리띠에 보이는 학교·학과·이름·학기."""

from __future__ import annotations

from dataclasses import dataclass

PROFILE_FIELD_MAX_CHARS = 60


@dataclass(frozen=True, slots=True)
class ProfessorProfile:
    school: str = ""
    department: str = ""
    professor_name: str = ""
    semester: str = ""

    @classmethod
    def of(
        cls, *, school: str, department: str, professor_name: str, semester: str
    ) -> ProfessorProfile:
        """앞뒤 공백을 걷고 너무 긴 값은 자른다."""

        def clean(value: str) -> str:
            return value.strip()[:PROFILE_FIELD_MAX_CHARS]

        return cls(
            school=clean(school),
            department=clean(department),
            professor_name=clean(professor_name),
            semester=clean(semester),
        )
