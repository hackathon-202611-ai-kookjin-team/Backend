"""응시 전 질문 손보기: 하나 다시 만들기(같은 기준·출제 틀 안에서)와 문장 고치기.

검수 대기 또는 아직 답·탭이 없는 미리 보기 세션에서만 된다(아니면 `QuestionLockedError`).
미리 보기에서 고친 내용은 과제의 출제 틀을 바꾸지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from app.application.blueprints import apply_blueprint, ground_draft
from app.application.errors import QuestionGenerationError
from app.application.ports import (
    AiToolkitProvider,
    AssignmentRepository,
    Clock,
    QuestionBrief,
    SessionRepository,
)
from app.domain.errors import InvalidSessionError
from app.domain.question import Question, QuestionDraft, QuestionEditKind
from app.domain.rubric import Criterion, review_flags

PROMPT_MAX_CHARS = 200
INSTRUCTION_MAX_CHARS = 200


@dataclass(frozen=True, slots=True)
class RegenerateQuestionCommand:
    session_id: str
    question_id: str
    instruction: str | None = None


class RegenerateQuestion:
    def __init__(
        self,
        *,
        sessions: SessionRepository,
        assignments: AssignmentRepository,
        ai: AiToolkitProvider,
        clock: Clock,
    ) -> None:
        self._sessions = sessions
        self._assignments = assignments
        self._ai = ai
        self._clock = clock

    async def execute(self, command: RegenerateQuestionCommand) -> Question:
        session = self._sessions.get(command.session_id)
        session.ensure_questions_editable()  # 생성 호출(비용)을 쓰기 전에 먼저 거른다
        current = session.progress(command.question_id).question
        instruction = " ".join((command.instruction or "").split())[:INSTRUCTION_MAX_CHARS]
        instructions = ""
        sample_id: str | None = None
        if session.assignment_id is not None:
            assignment = self._assignments.get(session.assignment_id)
            instructions, sample_id = assignment.instructions, assignment.sample_id
        criterion = current.criterion or Criterion(index=0, title=current.intent or current.topic)
        brief = QuestionBrief.for_criteria(
            instructions,
            (criterion,),
            sample_id=sample_id,
            instruction=instruction,
            exclude=(current.anchor.short_label(), current.prompt),
        )
        toolkit = self._ai.for_mode(session.mode)
        drafts = await toolkit.question_generator.generate(session.submission, 1, brief)
        draft = _pick(drafts, current)
        if draft is None:
            raise QuestionGenerationError("질문을 다시 만들지 못했습니다")
        if current.criterion is not None:
            draft = apply_blueprint(draft, current.criterion)
        draft = ground_draft(
            session.submission, replace(draft, goal_index=current.goal_index), current.criterion
        )
        question = Question.from_draft(
            draft, question_id=current.id, order=current.order, criterion=current.criterion
        )
        session.replace_question(
            current.id, question, self._clock.now(), QuestionEditKind.REGENERATE
        )
        self._sessions.save(session)
        return session.progress(current.id).question


def _pick(drafts: list[QuestionDraft], current: Question) -> QuestionDraft | None:
    """지금 질문과 다른 초안을 먼저(같은 곳·같은 문장은 뒤로)."""
    different = [
        d for d in drafts if d.anchor != current.anchor or d.prompt.strip() != current.prompt
    ]
    found = different or drafts
    return found[0] if found else None


@dataclass(frozen=True, slots=True)
class EditQuestionPromptCommand:
    session_id: str
    question_id: str
    prompt: str
    record_edit: bool = True  # 내부용(시드): 손본 흔적을 남기지 않는다


class EditQuestionPrompt:
    """교수가 질문 문장을 직접 고친다. 짚은 곳·탭 과제는 그대로, 검수 표시는 다시 계산한다."""

    def __init__(self, *, sessions: SessionRepository, clock: Clock) -> None:
        self._sessions = sessions
        self._clock = clock

    def execute(self, command: EditQuestionPromptCommand) -> Question:
        prompt = " ".join(command.prompt.split())
        if not prompt:
            raise InvalidSessionError("질문 문장이 비어 있어요.")
        if len(prompt) > PROMPT_MAX_CHARS:
            raise InvalidSessionError(f"질문 문장은 {PROMPT_MAX_CHARS}자 이내로 써 주세요.")
        session = self._sessions.get(command.session_id)
        session.ensure_questions_editable()
        current = session.progress(command.question_id).question
        question = replace(
            current,
            prompt=prompt,
            flags=review_flags(prompt, current.anchor, current.criterion),
        )
        session.replace_question(
            current.id,
            question,
            self._clock.now(),
            QuestionEditKind.PROMPT if command.record_edit else None,
        )
        self._sessions.save(session)
        return session.progress(current.id).question
