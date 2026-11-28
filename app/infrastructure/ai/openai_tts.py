"""OpenAI 음성 합성 어댑터: 질문 문장을 차분한 한국어 면접관의 목소리로 읽는다.

목소리는 `marin`이 기본이다 — 팀이 비교 샘플을 직접 듣고 가장 자연스럽다고 골랐다(2026-11-26).
같은 문장들을 읽혀 다시 받아써 본 측정에서는 `cedar`가 용어("당량점")·숫자·단위("38.4℃", "SpO2 91%")를
가장 또렷하게 읽었고 `marin`은 낱말이 뭉개진 곳이 있었다. 알아듣기 어렵다는 말이 나오면
`NEOMGYEOJWO_TTS_VOICE=cedar`로 바꾼다.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

import openai

from app.application.errors import SpeechSynthesisError
from app.application.ports import SpeechClip, UsageLedger
from app.domain.usage import OPENAI, UsageEntry
from app.infrastructure.ai.speech_text import NORMALIZER_VERSION, for_speech, mp3_duration_ms

logger = logging.getLogger(__name__)

PURPOSE = "음성 합성"
INSTRUCTIONS_VERSION = "1"
INSTRUCTIONS = (
    "차분하고 또렷한 한국어 면접관의 말투로, 적힌 문장을 한 글자도 바꾸지 않고 그대로 읽습니다. "
    "낱말을 더하거나 빼지 않습니다. 숫자와 단위, 영어 용어는 정확하게, 서두르지 않고 읽습니다."
)
INSTRUCTABLE_PREFIX = "gpt-4o-mini-tts"  # tts-1 계열은 말투 지시를 받지 않는다


class OpenAISpeechSynthesizer:
    """`SpeechSynthesizer` 구현(MP3)."""

    def __init__(
        self,
        client: openai.AsyncOpenAI,
        *,
        model: str = "gpt-4o-mini-tts",
        voice: str = "marin",
        ledger: UsageLedger | None = None,
        timeout_sec: float = 10.0,
    ) -> None:
        self._client = client
        self._model = model
        self._voice = voice
        self._ledger = ledger
        self._timeout = timeout_sec

    @property
    def voice_key(self) -> str:
        return f"{self._model}/{self._voice}/i{INSTRUCTIONS_VERSION}/n{NORMALIZER_VERSION}"

    def _record(self, text: str, clip: SpeechClip | None, started: float, error: str = "") -> None:
        if self._ledger is None:
            return
        seconds = (clip.duration_ms or 0) / 1000 if clip else 0.0
        self._ledger.record(
            UsageEntry(
                at=datetime.now(UTC),
                model=self._model,
                purpose=PURPOSE,
                input_tokens=0,
                output_tokens=0,
                ok=not error,
                error=error,
                duration_ms=round((time.perf_counter() - started) * 1000),
                provider=OPENAI,
                audio_seconds=seconds,
                characters=0 if error else len(text),
            )
        )

    async def synthesize(self, text: str) -> SpeechClip:
        spoken = for_speech(text)
        params: dict[str, Any] = {
            "model": self._model,
            "voice": self._voice,
            "input": spoken,
            "response_format": "mp3",
        }
        if self._model.startswith(INSTRUCTABLE_PREFIX):
            params["instructions"] = INSTRUCTIONS
        started = time.perf_counter()
        client = self._client.with_options(timeout=self._timeout, max_retries=0)
        try:
            response = await client.audio.speech.create(**params)
            content = bytes(response.content)
        except openai.OpenAIError as exc:
            name = exc.__class__.__name__
            self._record(spoken, None, started, error=name)
            raise SpeechSynthesisError(f"음성 합성 실패: {name}") from exc
        if not content:
            self._record(spoken, None, started, error="empty")
            raise SpeechSynthesisError("음성 합성 실패: 빈 응답")
        clip = SpeechClip(content=content, duration_ms=mp3_duration_ms(content))
        self._record(spoken, clip, started)
        logger.info(
            "TTS model=%s voice=%s %.0fms %d자 → %sms",
            self._model,
            self._voice,
            (time.perf_counter() - started) * 1000,
            len(spoken),
            clip.duration_ms,
        )
        return clip
