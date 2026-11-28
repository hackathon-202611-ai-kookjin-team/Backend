"""체험 모드 시연 대본.

시연 과제(sample_data의 demo.json)로 만든 질문에는 학생 유형(프로필)별 답과 이어 묻기가
붙는다. 체험 모드 음성 인식기·꼬리질문·평가 어댑터가 이 대본을 따라, 네트워크 없이도
실제 학생이 말하는 것 같은 시연을 보여 준다. 실서비스(live)에서는 쓰이지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.domain.assessment import Verdict


class DemoProfile(StrEnum):
    """시연 학생 유형. 시나리오 honest → strong, relayed → relayed."""

    STRONG = "strong"
    PARTIAL = "partial"
    WEAK = "weak"
    RELAYED = "relayed"


@dataclass(frozen=True, slots=True)
class ScriptedTurn:
    """`follow_up`은 이 답 앞에 나온 이어 묻기(첫 턴은 None)."""

    answer: str
    follow_up: str | None = None


@dataclass(frozen=True, slots=True)
class ScriptVariant:
    """같은 원형의 말투가 다른 변형: 요약과 답(따라서 근거 인용)만 다르다. 판정·개념·확인 신호는 원형 그대로."""

    summary: str
    turns: tuple[ScriptedTurn, ...]


@dataclass(frozen=True, slots=True)
class ProfileScript:
    verdict: Verdict
    summary: str
    turns: tuple[ScriptedTurn, ...]
    variants: tuple[ScriptVariant, ...] = ()

    @property
    def forms(self) -> tuple[ProfileScript, ...]:
        """원형과 그 변형들(변형도 같은 판정의 `ProfileScript`로)."""
        return (
            ProfileScript(verdict=self.verdict, summary=self.summary, turns=self.turns),
            *(
                ProfileScript(verdict=self.verdict, summary=v.summary, turns=v.turns)
                for v in self.variants
            ),
        )

    def form(self, number: int) -> ProfileScript:
        """`number`번째 말투(0 = 원형). 변형 수보다 크면 돌아간다."""
        forms = self.forms
        return forms[number % len(forms)]


@dataclass(frozen=True, slots=True)
class QuestionScript:
    profiles: tuple[tuple[DemoProfile, ProfileScript], ...]

    def for_profile(self, profile: DemoProfile | None) -> ProfileScript | None:
        if profile is None:
            return None
        return next((script for p, script in self.profiles if p is profile), None)
