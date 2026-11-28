"""질문 읽어 주기: 질문·꼬리질문 문장을 면접관의 목소리로(넘겨줘 `QuestionVoice` 구현).

- 읽는 말은 화면의 문장 그대로다. 같은 문장(다시 듣기 포함)은 한 번만 만들고 보관한다.
- 질문이 정해지면(오늘 몫·꼬리질문) 뒤에서 미리 만들어 두어, 화면이 요청하면 바로 나간다. 미리 만들지
  못했어도 요청이 오면 그때 만든다(같은 문장을 만드는 중이면 그 결과를 함께 기다린다).
- 실패는 인터뷰를 막지 않는다: 소리가 없을 뿐, 글은 그대로 진행한다. 실패한 문장은 잠깐 동안 다시 시도하지
  않는다(음성 합성이 내려가 있을 때 요청마다 기다리지 않게).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Iterable

from app.application.errors import SpeechSynthesisError
from app.application.ports import SpeechClip, SpeechStore, SpeechSynthesizer

logger = logging.getLogger(__name__)

RETRY_AFTER_FAILURE_SEC = 30.0


def _clean(text: str) -> str:
    return " ".join(text.split())


class QuestionSpeech:
    def __init__(
        self,
        *,
        synthesizer: SpeechSynthesizer | None,
        store: SpeechStore,
    ) -> None:
        self._synthesizer = synthesizer
        self._store = store
        self._making: dict[str, asyncio.Task[SpeechClip | None]] = {}
        self._failed_at: dict[str, float] = {}

    @property
    def available(self) -> bool:
        return self._synthesizer is not None

    # ── 키 ───────────────────────────────────────────────────────────
    def key(self, text: str) -> str:
        voice = self._synthesizer.voice_key if self._synthesizer else "-"
        return hashlib.sha256(f"{voice}\x1f{_clean(text)}".encode()).hexdigest()[:32]

    # ── 만들기 ────────────────────────────────────────────────────────────
    async def clip(self, text: str) -> SpeechClip | None:
        """문장의 소리. 보관해 둔 것이 있으면 그것, 없으면 만든다. 못 만들면 None."""
        if self._synthesizer is None or not _clean(text):
            return None
        key = self.key(text)
        cached = self._store.get(key)
        if cached is not None:
            return cached
        failed = self._failed_at.get(key)
        if failed is not None and time.monotonic() - failed < RETRY_AFTER_FAILURE_SEC:
            return None
        task = self._making.get(key)
        if task is None:
            task = asyncio.create_task(self._make(key, _clean(text)))
            self._making[key] = task
            task.add_done_callback(lambda _: self._making.pop(key, None))
        return await asyncio.shield(task)

    async def _make(self, key: str, text: str) -> SpeechClip | None:
        assert self._synthesizer is not None
        try:
            clip = await self._synthesizer.synthesize(text)
        except SpeechSynthesisError as exc:
            logger.warning("질문 읽어 주기 실패(%s) → 글로만 진행합니다", exc)
            self._failed_at[key] = time.monotonic()
            return None
        self._store.put(key, clip)
        self._failed_at.pop(key, None)
        return clip

    def warm(self, texts: Iterable[str]) -> None:
        """뒤에서 미리 만들어 둔다(기다리지 않는다). 이벤트 루프가 없는 곳에서는 아무 일도 하지 않는다."""
        if self._synthesizer is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for text in texts:
            if _clean(text) and self._store.get(self.key(text)) is None:
                loop.create_task(self.clip(text))  # noqa: RUF006 — 끝나면 보관소에 남는다
