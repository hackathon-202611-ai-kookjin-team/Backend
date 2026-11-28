from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from app.application.errors import AnswerInProgressError
from app.application.ports import (
    AiToolkitProvider,
    AudioStore,
    Clock,
    FollowUpContext,
    SessionRepository,
    TurnRecord,
)
from app.application.use_cases.answer_capture import AnswerInput, capture_answer
from app.domain.answer import Attempt, Turn
from app.domain.question import Question
from app.domain.session import FollowUpNeed, QuestionStatus

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SubmitTurnAnswerCommand:
    session_id: str
    question_id: str
    turn_id: str
    answer: AnswerInput
    client_attempt_id: str | None = (
        None  # 녹음마다 클라이언트가 만든 id(같은 답의 재전송을 알아본다)
    )


@dataclass(frozen=True, slots=True)
class TurnAnswerResult:
    question_id: str
    turn_id: str
    attempt: Attempt
    rerecords_left: int
    next_turn: Turn | None
    question_done: bool
    next_question_id: str | None


def fallback_follow_up(question: Question) -> str:
    """꼬리질문 생성이 아무것도 내놓지 못했을 때(필수 상황) 쓰는 예비 질문."""
    if question.follow_up_hint:
        return question.follow_up_hint
    # 위치 번호("1쪽 표 1")로 말하지 않는다 — 화면이 그 자리를 표시해 준다.
    return "방금 설명하신 내용을 표시한 부분과 연결해 조금 더 구체적으로 말씀해 주세요."


class SubmitTurnAnswer:
    """턴 하나의 답(또는 재녹음)을 받아 전사하고, 학생의 말로 다음 꼬리질문을 만든다."""

    def __init__(
        self,
        *,
        repository: SessionRepository,
        ai: AiToolkitProvider,
        audio_store: AudioStore,
        clock: Clock,
    ) -> None:
        self._repository = repository
        self._ai = ai
        self._audio_store = audio_store
        self._clock = clock
        # 지금 처리 중인 턴 → (그 요청의 client_attempt_id, 처리 작업)
        self._processing: dict[
            tuple[str, str, str], tuple[str | None, asyncio.Future[TurnAnswerResult]]
        ] = {}

    async def execute(self, command: SubmitTurnAnswerCommand) -> TurnAnswerResult:
        """같은 답이 두 번 와도(두 번 누름·네트워크 재시도) 한 번만 처리한다.

        - 같은 `client_attempt_id`가 이미 기록돼 있으면 그 결과를 그대로 돌려준다(재녹음으로 세지 않는다).
        - 같은 턴을 처리하는 중에 또 오면: 같은 id면 그 결과를 함께 기다리고, 아니면 음성 인식·꼬리질문을
          부르기 전에 `AnswerInProgressError`로 돌려보낸다(비용을 두 번 쓰지 않는다).
        """
        attempt_id = command.client_attempt_id
        if attempt_id:
            replay = self._replay(command, attempt_id)
            if replay is not None:
                return replay
        key = (command.session_id, command.question_id, command.turn_id)
        running = self._processing.get(key)
        if running is not None:
            running_id, task = running
            if attempt_id and running_id == attempt_id:
                return await asyncio.shield(task)
            raise AnswerInProgressError("이 턴의 답을 처리하는 중입니다")
        task = asyncio.ensure_future(self._process(command))
        self._processing[key] = (attempt_id, task)
        task.add_done_callback(lambda _: self._processing.pop(key, None))
        return await asyncio.shield(task)

    def _replay(self, command: SubmitTurnAnswerCommand, attempt_id: str) -> TurnAnswerResult | None:
        """이미 기록된 같은 답이면 그때의 결과(지금 상태 기준)."""
        session = self._repository.get(command.session_id)
        item = session.progress(command.question_id)
        for index, turn in enumerate(item.turns):
            if turn.id != command.turn_id:
                continue
            attempt = next((a for a in turn.attempts if a.client_attempt_id == attempt_id), None)
            if attempt is None:
                return None
            following = item.turns[index + 1] if index + 1 < len(item.turns) else None
            current = session.current_question
            return TurnAnswerResult(
                question_id=item.question.id,
                turn_id=turn.id,
                attempt=attempt,
                rerecords_left=item.rerecords_left(session.rules),
                next_turn=following,
                question_done=item.status is QuestionStatus.DONE,
                next_question_id=current.question.id if current else None,
            )
        return None

    async def _process(self, command: SubmitTurnAnswerCommand) -> TurnAnswerResult:
        session = self._repository.get(command.session_id)
        # 음성 인식(비용·시간이 드는 호출) 전에 규칙 위반부터 거른다.
        slot = session.slot_for(command.question_id, command.turn_id, command.answer.duration_sec)
        item = session.progress(command.question_id)
        toolkit = self._ai.for_answers(session.answer_handling)
        profile = session.profile_for(command.question_id)
        index = item.turns.index(slot.turn)

        captured = await capture_answer(
            toolkit=toolkit,
            submission=session.submission,
            question=item.question,
            turn=slot.turn,
            answer=command.answer,
            scenario=session.scenario,
            now_ms=int(self._clock.now().timestamp() * 1000),
            turn_index=index,
            profile=profile,
        )

        earlier = [
            TurnRecord(kind=t.kind, prompt=t.prompt, transcript=t.latest.transcript)
            for t in item.turns[:index]
            if t.latest is not None
        ]
        current_turn = TurnRecord(
            kind=slot.turn.kind, prompt=slot.turn.prompt, transcript=captured.transcript
        )
        history = (*earlier, current_turn)

        next_prompt: str | None = None
        next_reason: str | None = None
        if slot.follow_up_need is not FollowUpNeed.NONE:
            required = slot.follow_up_need is FollowUpNeed.REQUIRED
            started = time.perf_counter()
            draft = await toolkit.follow_up_policy.decide(
                FollowUpContext(
                    submission=session.submission,
                    question=item.question,
                    turns=history,
                    required=required,
                    follow_up_number=index + 1,
                    profile=profile,
                    is_final=index + 1 >= session.rules.max_follow_ups,
                )
            )
            logger.info(
                "꼬리질문 생성 %.0fms session=%s question=%s number=%d made=%s",
                (time.perf_counter() - started) * 1000,
                session.id,
                item.question.id,
                index + 1,
                draft is not None,
            )
            if draft is not None:
                next_prompt, next_reason = draft.prompt, draft.reason
            elif required:
                next_prompt = fallback_follow_up(item.question)
                next_reason = "이어 물을 표현을 찾지 못해 같은 곳을 다시 확인"

        audio_id = (
            f"{slot.turn.id}-a{len(slot.turn.attempts) + 1}-{session.id}"
            if command.answer.audio is not None
            else None
        )
        attempt, new_turn = session.record_turn_answer(
            command.question_id,
            command.turn_id,
            transcript=captured.transcript,
            duration_sec=command.answer.duration_sec,
            channel=captured.channel,
            recorded_at=self._clock.now(),
            telemetry=captured.telemetry,
            audio_id=audio_id,
            next_follow_up_prompt=next_prompt,
            next_follow_up_reason=next_reason,
            from_device_transcript=captured.from_device_transcript,
            client_attempt_id=command.client_attempt_id,
        )
        self._repository.save(session)
        if audio_id is not None and command.answer.audio is not None:
            self._audio_store.put(audio_id, command.answer.audio)

        current = session.current_question
        return TurnAnswerResult(
            question_id=item.question.id,
            turn_id=slot.turn.id,
            attempt=attempt,
            rerecords_left=item.rerecords_left(session.rules),
            next_turn=new_turn,
            question_done=item.status is QuestionStatus.DONE,
            next_question_id=current.question.id if current else None,
        )
