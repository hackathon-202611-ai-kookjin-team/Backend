"""AI 호출 사용량과 추정 비용: Anthropic(글)과 OpenAI 음성(받아쓰기·읽어 주기).

계정 잔액은 일반 API 키로 읽을 수 없다. 여기서 계산하는 금액은 **이 서버가 장부를 쓰기 시작한
뒤에 한 호출만**의 추정치다(장부 이전 호출·다른 곳에서 한 호출은 들어가지 않는다).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

CACHE_WRITE_MULTIPLIER = 1.25  # 5분 캐시 쓰기 = 입력 단가 × 1.25


@dataclass(frozen=True, slots=True)
class ModelPrice:
    """100만 토큰당 달러."""

    input: float
    output: float
    cache_read: float

    @property
    def cache_write(self) -> float:
        return self.input * CACHE_WRITE_MULTIPLIER


# 2026-11 기준 1차 API 단가(모델 id 접두사로 찾는다 — 긴 접두사가 먼저).
PRICES: tuple[tuple[str, ModelPrice], ...] = (
    ("claude-opus-5-5", ModelPrice(input=4.0, output=20.0, cache_read=0.20)),
    ("claude-opus-5", ModelPrice(input=5.0, output=25.0, cache_read=0.50)),
    ("claude-opus-4", ModelPrice(input=5.0, output=25.0, cache_read=0.50)),
    ("claude-sonnet-5", ModelPrice(input=2.0, output=10.0, cache_read=0.10)),
    ("claude-sonnet-4", ModelPrice(input=3.0, output=15.0, cache_read=0.30)),
    ("claude-haiku-5-5", ModelPrice(input=0.10, output=0.50, cache_read=0.01)),
    ("claude-haiku-4", ModelPrice(input=1.0, output=5.0, cache_read=0.10)),
    ("claude-fable-5-2", ModelPrice(input=8.0, output=40.0, cache_read=0.20)),
    ("claude-fable", ModelPrice(input=10.0, output=50.0, cache_read=1.0)),
)
UNKNOWN_PRICE = PRICES[0][1]  # 모르는 모델은 Opus 5.5 단가로 셈한다(과소 추정을 피하려고)


def price_for(model: str) -> ModelPrice:
    return next((price for prefix, price in PRICES if model.startswith(prefix)), UNKNOWN_PRICE)


OPENAI = "openai"
ANTHROPIC = "anthropic"


@dataclass(frozen=True, slots=True)
class SpeechPrice:
    """음성 모델 단가(2026-11 OpenAI 가격표). 받아쓰기는 들어간 소리 1분당, 읽어 주기는 만든 소리 1분당
    (gpt-4o-mini-tts는 토큰 과금이라 OpenAI가 밝힌 어림값) 또는 글자 수당."""

    per_minute: float = 0.0
    per_million_chars: float = 0.0


SPEECH_PRICES: tuple[tuple[str, SpeechPrice], ...] = (
    ("gpt-transcribe", SpeechPrice(per_minute=0.0045)),
    ("gpt-4o-mini-transcribe", SpeechPrice(per_minute=0.003)),
    ("gpt-4o-transcribe", SpeechPrice(per_minute=0.006)),
    ("whisper-1", SpeechPrice(per_minute=0.006)),
    ("gpt-4o-mini-tts", SpeechPrice(per_minute=0.015)),
    ("tts-1-hd", SpeechPrice(per_million_chars=30.0)),
    ("tts-1", SpeechPrice(per_million_chars=15.0)),
)
UNKNOWN_SPEECH_PRICE = SpeechPrice(per_minute=0.015)  # 모르는 모델은 비싼 쪽으로 셈한다


def speech_price_for(model: str) -> SpeechPrice:
    return next(
        (price for prefix, price in SPEECH_PRICES if model.startswith(prefix)), UNKNOWN_SPEECH_PRICE
    )


@dataclass(frozen=True, slots=True)
class UsageEntry:
    """Claude 호출 한 번의 `usage`."""

    at: datetime
    model: str
    purpose: str
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    ok: bool = True  # 응답은 왔지만 쓸 수 없었던 호출(거절·잘림)도 비용은 든다
    error: str = (
        ""  # 실패한 까닭: 예외 이름(RateLimitError·APITimeoutError …) 또는 refusal·max_tokens
    )
    duration_ms: int = 0  # 이 시도에 걸린 시간(줄 선 시간 포함)
    provider: str = ANTHROPIC  # "anthropic" | "openai"(음성)
    audio_seconds: float = 0.0  # 음성: 받아쓴(또는 만들어 낸) 소리의 길이
    characters: int = 0  # 음성 합성: 읽은 글자 수

    @property
    def is_speech(self) -> bool:
        return self.provider == OPENAI

    @property
    def cost_usd(self) -> float:
        if self.is_speech:
            sp = speech_price_for(self.model)
            return (
                self.audio_seconds / 60 * sp.per_minute
                + self.characters * sp.per_million_chars / 1_000_000
            )
        p = price_for(self.model)
        return (
            self.input_tokens * p.input
            + self.output_tokens * p.output
            + self.cache_creation_input_tokens * p.cache_write
            + self.cache_read_input_tokens * p.cache_read
        ) / 1_000_000


@dataclass(slots=True)
class PurposeTotal:
    purpose: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    cost_usd: float = 0.0
    failed_calls: int = 0  # 쓸 수 없었던 호출(실패·시간 초과·거절·잘림)
    audio_seconds: float = 0.0  # 음성 호출의 소리 길이 합

    def add(self, entry: UsageEntry) -> None:
        self.calls += 1
        self.failed_calls += 0 if entry.ok else 1
        self.audio_seconds += entry.audio_seconds
        self.input_tokens += entry.input_tokens
        self.output_tokens += entry.output_tokens
        self.cache_creation_input_tokens += entry.cache_creation_input_tokens
        self.cache_read_input_tokens += entry.cache_read_input_tokens
        self.cost_usd += entry.cost_usd


def purpose_group(purpose: str) -> str:
    """ "질문 생성#2" → "질문 생성"(재시도 번호는 묶는다)."""
    return purpose.split("#", 1)[0].strip() or "(기타)"


@dataclass(frozen=True, slots=True)
class UsageSummary:
    calls: int
    estimated_spend_usd: float
    credit_start_usd: float
    by_purpose: tuple[PurposeTotal, ...]
    by_model: tuple[PurposeTotal, ...]
    first_at: datetime | None
    last_at: datetime | None
    totals: PurposeTotal = field(default_factory=lambda: PurposeTotal(purpose="전체"))
    # OpenAI 음성(받아쓰기·읽어 주기)은 따로 센다 — 위의 값과 추정 잔액은 Anthropic만이다.
    speech_totals: PurposeTotal = field(default_factory=lambda: PurposeTotal(purpose="음성"))
    speech_by_purpose: tuple[PurposeTotal, ...] = ()

    @property
    def estimated_remaining_usd(self) -> float:
        return self.credit_start_usd - self.estimated_spend_usd

    @classmethod
    def of(cls, entries: Iterable[UsageEntry], credit_start_usd: float) -> UsageSummary:
        everything = sorted(entries, key=lambda e: e.at)
        items = [e for e in everything if not e.is_speech]
        speech_totals = PurposeTotal(purpose="음성")
        speech: dict[str, PurposeTotal] = {}
        for entry in everything:
            if entry.is_speech:
                speech_totals.add(entry)
                group = purpose_group(entry.purpose)
                speech.setdefault(group, PurposeTotal(purpose=group)).add(entry)
        totals = PurposeTotal(purpose="전체")
        purposes: dict[str, PurposeTotal] = {}
        models: dict[str, PurposeTotal] = {}
        for entry in items:
            totals.add(entry)
            group = purpose_group(entry.purpose)
            purposes.setdefault(group, PurposeTotal(purpose=group)).add(entry)
            models.setdefault(entry.model, PurposeTotal(purpose=entry.model)).add(entry)
        return cls(
            calls=totals.calls,
            estimated_spend_usd=totals.cost_usd,
            credit_start_usd=credit_start_usd,
            by_purpose=tuple(sorted(purposes.values(), key=lambda t: -t.cost_usd)),
            by_model=tuple(sorted(models.values(), key=lambda t: -t.cost_usd)),
            first_at=items[0].at if items else None,
            last_at=items[-1].at if items else None,
            totals=totals,
            speech_totals=speech_totals,
            speech_by_purpose=tuple(sorted(speech.values(), key=lambda t: -t.cost_usd)),
        )
