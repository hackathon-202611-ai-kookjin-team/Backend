"""질문 읽어 주기: 질문·꼬리질문 문장을 면접관의 목소리로.

- 읽는 말은 화면의 문장 그대로다. 같은 문장(고정 질문·시연 과제·다시 듣기)은 한 번만 만들고 보관한다.
- 질문이 정해지면(생성·승인·꼬리질문) 뒤에서 미리 만들어 두어, 화면이 요청하면 바로 나간다. 미리 만들지
  못했어도 요청이 오면 그때 만든다(같은 문장을 만드는 중이면 그 결과를 함께 기다린다).
- 실패는 시험을 막지 않는다: 소리가 없을 뿐, 글은 그대로 진행한다. 실패한 문장은 잠깐 동안 다시 시도하지
  않는다(음성 합성이 내려가 있을 때 요청마다 기다리지 않게).
- 볼 수 있는 질문만 들을 수 있다: 검수 대기 세션은 아무것도 주지 않고, 아직 차례가 오지 않은 질문도 주지 않는다.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Iterable

from app.application.errors import SpeechNotAvailableError, SpeechSynthesisError
from app.application.ports import SessionRepository, SpeechClip, SpeechStore, SpeechSynthesizer
from app.domain.answer import Turn
from app.domain.session import Session, SessionStatus

logger = logging.getLogger(__name__)

RETRY_AFTER_FAILURE_SEC = 30.0
# 학생이 듣는 고정 문장(화면의 문구와 글자까지 같아야 한다). 한 번 만들어 두고 계속 쓴다.
FIXED_LINES: dict[str, str] = {
    "practice": "오늘 아침에 무엇을 먹었는지, 생각나는 대로 말해 주세요.",
    "follow_up_lead": "이어서 물을게요.",
}


def _clean(text: str) -> str:
    return " ".join(text.split())


class QuestionSpeech:
    def __init__(
        self,
        *,
        synthesizer: SpeechSynthesizer | None,
        store: SpeechStore,
        sessions: SessionRepository,
    ) -> None:
        self._synthesizer = synthesizer
        self._store = store
        self._sessions = sessions
        self._making: dict[str, asyncio.Task[SpeechClip | None]] = {}
        self._failed_at: dict[str, float] = {}

    @property
    def available(self) -> bool:
        return self._synthesizer is not None

    # ── 키·길이 ───────────────────────────────────────────────────────────
    def key(self, text: str) -> str:
        voice = self._synthesizer.voice_key if self._synthesizer else "-"
        return hashlib.sha256(f"{voice}\x1f{_clean(text)}".encode()).hexdigest()[:32]

    def duration_ms(self, text: str) -> int | None:
        """이미 만들어 둔 소리의 길이. 아직 만들지 않았으면 None."""
        if not self.available:
            return None
        clip = self._store.get(self.key(text))
        return clip.duration_ms if clip else None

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

    def warm_session(self, session: Session) -> None:
        """학생이 곧 듣게 될 문장들: 모든 본 질문과 지금 답할 턴."""
        if not self.available or session.is_awaiting_review:
            return
        texts = [item.question.prompt for item in session.questions]
        texts += [t.prompt for item in session.questions for t in item.turns if not t.is_answered]
        self.warm(dict.fromkeys(texts))

    # ── 학생 화면이 듣는 길 ────────────────────────────────────────────────
    def visible_turn(self, session_id: str, question_id: str, turn_id: str) -> Turn:
        """그 턴을 지금 들어도 되나(글이 보이는 규칙과 같다). 안 되면 `SpeechNotAvailableError`."""
        session = self._sessions.get(session_id)
        if session.is_awaiting_review:
            raise SpeechNotAvailableError("교수가 질문을 검수하기 전입니다")
        item = session.progress(question_id)
        current = session.current_question
        reached = (
            session.preview
            or session.status is SessionStatus.COMPLETED
            or current is None
            or item.question.order <= current.question.order
        )
        if not reached:
            raise SpeechNotAvailableError("아직 차례가 오지 않은 질문입니다")
        return item.turn(turn_id)

    async def for_turn(self, session_id: str, question_id: str, turn_id: str) -> SpeechClip:
        turn = self.visible_turn(session_id, question_id, turn_id)
        return await self._required(turn.prompt)

    async def fixed_line(self, name: str) -> SpeechClip:
        text = FIXED_LINES.get(name)
        if text is None:
            raise SpeechNotAvailableError(f"그런 고정 문장은 없습니다: {name}")
        return await self._required(text)

    async def _required(self, text: str) -> SpeechClip:
        clip = await self.clip(text)
        if clip is None:
            raise SpeechNotAvailableError("읽어 줄 소리를 준비하지 못했습니다")
        return clip
