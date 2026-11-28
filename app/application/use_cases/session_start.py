"""세션 시작의 접수: 멱등 키와, 질문 생성을 뒤에서 돌리는 비동기 시작.

질문 생성은 수십 초가 걸린다. 그동안 요청 하나를 붙잡고 있으면 휴대폰 화면이 꺼지거나 연결이
끊겼을 때 학생이 다시 보내고, 서버는 같은 제출물로 질문을 두 번 만든다.

- 멱등 키: 같은 키로 다시 온 시작 요청은 새 세션을 만들지 않고 처음 것(진행 중이면 그 결과)을 준다.
- 비동기 시작: 접수 즉시 `generating` 상태의 접수 기록(`PendingStart`)을 돌려주고 생성은 뒤에서 돈다.
  끝나면 같은 id의 세션이 저장소에 생기고 접수 기록은 사라진다. 실패하면 `generation_failed`로
  남아 다시 시도할 수 있다(제출물을 들고 있다). 서버가 생성 도중 꺼졌다 켜지면 저장소가
  `generating`으로 남은 기록을 실패로 돌려 영원히 멈춘 접수가 없게 한다.

키도 비동기도 쓰지 않는 요청은 `StartSession`을 그대로 부른다(동작이 바뀌지 않는다).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from app.application.errors import GenerationInterruptedError
from app.application.ports import (
    Clock,
    IdGenerator,
    SessionRepository,
    StartRegistry,
    TokenGenerator,
)
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.domain.answer import AnswerRules
from app.domain.session import Session

logger = logging.getLogger(__name__)


class PendingStatus(StrEnum):
    GENERATING = "generating"
    FAILED = "generation_failed"


@dataclass(frozen=True, slots=True)
class StartFailure:
    """실패한 예외의 클래스 이름과 메시지(예외 객체는 디스크에 적기 어렵다)."""

    error: str
    detail: str


@dataclass(slots=True)
class PendingStart:
    """아직 세션이 되지 않은 접수. `command.session_id`가 나중에 생길 세션의 id다."""

    command: StartSessionCommand
    created_at: datetime
    status: PendingStatus = PendingStatus.GENERATING
    failure: StartFailure | None = None
    attempts: int = 1

    @property
    def session_id(self) -> str:
        assert self.command.session_id is not None
        return self.command.session_id

    def fail(self, exc: BaseException) -> None:
        self.status = PendingStatus.FAILED
        self.failure = StartFailure(error=type(exc).__name__, detail=str(exc))

    def interrupted(self) -> None:
        self.fail(GenerationInterruptedError("서버가 다시 켜져 질문 만들기가 멈췄습니다"))


class SessionStartFlow:
    def __init__(
        self,
        *,
        start: StartSession,
        sessions: SessionRepository,
        registry: StartRegistry,
        ids: IdGenerator,
        clock: Clock,
        rules: AnswerRules,
        timeout_sec: float = 240.0,
        on_started: Callable[[Session], None] | None = None,
        tokens: TokenGenerator | None = None,
    ) -> None:
        self._tokens = tokens  # 비동기 시작은 접수할 때 세션 토큰을 정해 접수 응답에 싣는다
        self._on_started = on_started  # 세션이 만들어진 뒤 한 번(예: 질문 읽어 주기 미리 만들기)
        self._start = start
        self._sessions = sessions
        self._registry = registry
        self._ids = ids
        self._clock = clock
        self.rules = rules
        self._timeout_sec = timeout_sec
        self._tasks: dict[str, asyncio.Task[Session]] = {}

    # ── 조회 ─────────────────────────────────────────────────────────────
    def pending(self, session_id: str) -> PendingStart | None:
        return self._registry.pending(session_id)

    def _known(self, key: str | None) -> str | None:
        return self._registry.session_for_key(key) if key else None

    # ── 동기 시작(응답이 곧 세션) ──────────────────────────────────────────
    async def run(self, command: StartSessionCommand, key: str | None = None) -> Session:
        """멱등 키가 없으면 예전과 똑같이 바로 시작한다. 있으면 같은 키의 요청끼리 결과를 나눈다."""
        if key is None:
            return self._started(await self._start.execute(command))
        session_id = self._known(key)
        if session_id is not None:
            task = self._tasks.get(session_id)
            if task is not None:
                return await asyncio.shield(task)
            if self._sessions.exists(session_id):
                return self._sessions.get(session_id)
            self._registry.drop_pending(session_id)  # 실패한 접수: 새로 시작한다
        session_id = self._ids.new_id()
        self._registry.bind_key(key, session_id)
        task = self._spawn(replace(command, session_id=session_id))
        try:
            return await asyncio.shield(task)
        except Exception:
            self._registry.unbind_key(key)  # 만들어진 것이 없다: 다시 보내면 새로 시도
            raise

    # ── 비동기 시작(접수 먼저) ─────────────────────────────────────────────
    def begin(self, command: StartSessionCommand, key: str | None = None) -> PendingStart | Session:
        session_id = self._known(key)
        if session_id is not None:
            pending = self._registry.pending(session_id)
            if pending is not None:
                return pending
            if self._sessions.exists(session_id):
                return self._sessions.get(session_id)
        session_id = self._ids.new_id()
        if key is not None:
            self._registry.bind_key(key, session_id)
        pending = PendingStart(
            command=replace(
                command,
                session_id=session_id,
                session_token=self._tokens.new_token() if self._tokens else None,
            ),
            created_at=self._clock.now(),
        )
        self._registry.save_pending(pending)
        self._launch(pending)
        return pending

    def retry(self, session_id: str) -> PendingStart | Session:
        """실패한 접수를 다시 돌린다. 이미 돌고 있으면 그대로, 이미 세션이 됐으면 그 세션."""
        pending = self._registry.pending(session_id)
        if pending is None:
            return self._sessions.get(session_id)  # 없으면 SessionNotFoundError
        if pending.status is PendingStatus.GENERATING and session_id in self._tasks:
            return pending
        pending.status = PendingStatus.GENERATING
        pending.failure = None
        pending.attempts += 1
        self._registry.save_pending(pending)
        self._launch(pending)
        return pending

    # ── 내부 ─────────────────────────────────────────────────────────────
    def _spawn(self, command: StartSessionCommand) -> asyncio.Task[Session]:
        assert command.session_id is not None
        session_id = command.session_id
        task = asyncio.create_task(
            asyncio.wait_for(self._execute(command), timeout=self._timeout_sec)
        )
        self._tasks[session_id] = task
        task.add_done_callback(lambda _: self._tasks.pop(session_id, None))
        return task

    async def _execute(self, command: StartSessionCommand) -> Session:
        return self._started(await self._start.execute(command))

    def _started(self, session: Session) -> Session:
        if self._on_started is not None:
            try:
                self._on_started(session)
            except Exception:  # 곁가지 일이 세션 시작을 막지 않는다
                logger.warning("세션 시작 뒤처리 실패", exc_info=True)
        return session

    def _launch(self, pending: PendingStart) -> None:
        task = self._spawn(pending.command)
        task.add_done_callback(lambda done: self._settle(pending, done))

    def _settle(self, pending: PendingStart, task: asyncio.Task[Session]) -> None:
        if task.cancelled():
            pending.interrupted()
        elif (exc := task.exception()) is not None:
            logger.warning(
                "비동기 세션 시작 실패 id=%s: %s: %s", pending.session_id, type(exc).__name__, exc
            )
            pending.fail(exc)
        else:
            self._registry.drop_pending(pending.session_id)
            return
        self._registry.save_pending(pending)
