"""OpenAI 음성 인식 어댑터.

지어내지 않는 것이 먼저다(실측, 2026-11-26):
- `gpt-4o-transcribe`에 용어집을 `prompt`로 주면 **침묵·소음만 든 녹음에서 그 용어들로 그럴듯한 답을 통째로
  지어낸다**. `prompt` 없이는 "Hallo." 같은 엉뚱한 외국어를 낸다.
- `gpt-transcribe`(권장 모델)는 침묵·소음·아주 작은 소리에 빈 글을 내고, 용어를 `keywords`로 주면 말한
  용어만 정확해지며 말하지 않은 용어가 끼어들지 않는다.
그래서 `gpt-transcribe`에는 `languages`+`keywords`를, 그 밖의 모델에는 언어만 보낸다(자유 글 힌트 금지).
받은 글도 한 번 더 본다: 한글이 하나도 없거나, 녹음 길이에 비해 터무니없이 길면 인식된 말이 없는 것으로 친다.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import openai

from app.application.errors import TranscriptionError
from app.application.ports import AudioClip, TranscriptionRequest, UsageLedger
from app.domain.glossary import Glossary
from app.domain.usage import OPENAI, UsageEntry

logger = logging.getLogger(__name__)

PURPOSE = "음성 인식"
KEYWORD_MODEL_PREFIX = "gpt-transcribe"
MAX_KEYWORDS = 60
# 한국어 말은 빨라도 초당 8음절 남짓이다. 이보다 훨씬 빽빽한 글은 소리에서 나온 것이 아니다.
MAX_CHARS_PER_SEC = 14.0
MIN_CHARS_ALLOWED = 24
_HANGUL = re.compile(r"[가-힣]")
_KEYWORD_FORBIDDEN = re.compile(r"[<>\r\n]")


def keywords(glossary: Glossary) -> list[str]:
    """`keywords`로 보낼 용어(제출물의 낱말·식별자). 꺾쇠·줄바꿈이 든 것은 API가 거절하므로 뺀다."""
    return clean_keywords(glossary.terms)


def clean_keywords(terms: Sequence[str]) -> list[str]:
    return [term for term in terms if len(term) >= 2 and not _KEYWORD_FORBIDDEN.search(term)][
        :MAX_KEYWORDS
    ]


def plausible(text: str, duration_sec: float | None) -> bool:
    """이 글이 그 길이의 한국어 답변 녹음에서 나올 수 있나."""
    spoken = re.sub(r"\s+", "", text)
    if not spoken:
        return True  # 빈 글은 위에서 "인식된 내용 없음"으로 처리한다
    if not _HANGUL.search(spoken):
        return False  # 침묵·소음에서 나오는 "Hallo." 같은 엉뚱한 외국어
    if duration_sec is None or duration_sec <= 0:
        return True
    return len(spoken) <= max(MIN_CHARS_ALLOWED, duration_sec * MAX_CHARS_PER_SEC)


class OpenAISpeechTranscriber:
    """`SpeechTranscriber` 구현. 시간 제한을 짧게 두고(학생이 꼬리질문을 기다린다) 재시도하지 않는다 —
    실패하면 유스케이스가 브라우저 받아쓰기로 대신한다."""

    def __init__(
        self,
        client: openai.AsyncOpenAI,
        *,
        model: str = "gpt-transcribe",
        ledger: UsageLedger | None = None,
        timeout_sec: float = 8.0,
    ) -> None:
        self._client = client
        self._model = model
        self._ledger = ledger
        self._timeout = timeout_sec

    def _params(self, audio: AudioClip, terms: Sequence[str]) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self._model,
            "file": (audio.filename, audio.content, audio.content_type),
        }
        if self._model.startswith(KEYWORD_MODEL_PREFIX):
            params["languages"] = ["ko"]
            terms = clean_keywords(terms)
            if terms:
                params["keywords"] = terms
        else:
            params["language"] = "ko"
        return params

    def _record(
        self, duration_sec: float | None, usage: Any, started: float, error: str = ""
    ) -> None:
        if self._ledger is None:
            return
        seconds = float(getattr(usage, "seconds", 0) or 0) or float(duration_sec or 0)
        self._ledger.record(
            UsageEntry(
                at=datetime.now(UTC),
                model=self._model,
                purpose=PURPOSE,
                input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
                output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
                ok=not error,
                error=error,
                duration_ms=round((time.perf_counter() - started) * 1000),
                provider=OPENAI,
                audio_seconds=0.0 if error else seconds,
            )
        )

    async def transcribe(self, request: TranscriptionRequest) -> str:
        return await self.transcribe_audio(
            request.audio, keywords(request.glossary), request.duration_sec
        )

    async def transcribe_audio(
        self, audio: AudioClip, terms: Sequence[str], duration_sec: float | None
    ) -> str:
        """녹음 하나를 받아쓴다(용어 힌트는 `keywords`로만). 넘겨줘 답하기도 이 길을 쓴다."""
        started = time.perf_counter()
        client = self._client.with_options(timeout=self._timeout, max_retries=0)
        try:
            result = await client.audio.transcriptions.create(**self._params(audio, terms))
        except openai.OpenAIError as exc:
            name = exc.__class__.__name__
            self._record(duration_sec, None, started, error=name)
            raise TranscriptionError(f"음성 인식 실패: {name}") from exc
        finally:
            logger.info(
                "STT model=%s %.0fms bytes=%d",
                self._model,
                (time.perf_counter() - started) * 1000,
                len(audio.content),
            )
        self._record(duration_sec, getattr(result, "usage", None), started)
        text = str(result.text or "").strip()
        if not plausible(text, duration_sec):
            logger.warning(
                "음성 인식 결과를 버립니다(녹음 %.1f초에 %d자, 한글 %s): %r",
                duration_sec or 0,
                len(text),
                bool(_HANGUL.search(text)),
                text[:80],
            )
            return ""
        return text
