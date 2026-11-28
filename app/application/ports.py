"""포트: 유스케이스가 바깥 세계에 요구하는 작은 인터페이스들.

인터페이스 분리 원칙에 따라 역할마다 따로 둔다. 어댑터는 infrastructure 계층에 있고, 유스케이스는
이 파일과 `handover_ports.py`의 타입만 안다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.domain.usage import UsageEntry

# ── 음성 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class AudioClip:
    content: bytes
    filename: str
    content_type: str


@dataclass(frozen=True, slots=True)
class SpeechClip:
    """읽어 준 질문 한 문장의 소리. `duration_ms`는 화면이 "다 읽었다"를 알 때 쓴다(모르면 None)."""

    content: bytes
    content_type: str = "audio/mpeg"
    duration_ms: int | None = None


class SpeechSynthesizer(Protocol):
    """글을 소리로 읽는다(면접관의 목소리). 읽는 말은 받은 문장 그대로다 — 낱말을 더하지 않는다.

    `voice_key`는 같은 문장이라도 소리가 달라지는 조건(모델·목소리·말투 지시)의 이름으로, 보관 키에 들어간다.
    실패하면 `SpeechSynthesisError`.
    """

    @property
    def voice_key(self) -> str: ...

    async def synthesize(self, text: str) -> SpeechClip: ...


class SpeechStore(Protocol):
    """읽어 준 소리 보관소. 키는 (목소리 조건 + 문장)의 해시라, 같은 문장은 한 번만 만든다."""

    def get(self, key: str) -> SpeechClip | None: ...

    def put(self, key: str, clip: SpeechClip) -> None: ...


# ── 영속성과 시스템 ────────────────────────────────────────────────────────


class PageImageStore(Protocol):
    """쪽 그림(PNG) 보관소. 키는 원본 파일 내용의 해시 + 쪽 번호라, 같은 파일은
    그림을 나눠 쓴다. `get`의 `width`를 주면 그 너비로 줄인 그림을 준다."""

    def has(self, key: str) -> bool: ...

    def put(self, key: str, png: bytes) -> None: ...

    def get(self, key: str, width: int | None = None) -> bytes | None: ...


class TokenGenerator(Protocol):
    """추측하기 어려운 긴 토큰(인수인계 전임자·후임자 링크용)."""

    def new_token(self) -> str: ...


class UsageLedger(Protocol):
    """Anthropic·OpenAI 호출의 `usage`를 쌓아 두는 장부(비용 추정용)."""

    def record(self, entry: UsageEntry) -> None: ...

    def entries(self) -> list[UsageEntry]: ...


class Clock(Protocol):
    def now(self) -> datetime: ...


class IdGenerator(Protocol):
    def new_id(self) -> str: ...
