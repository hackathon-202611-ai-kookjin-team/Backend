"""Claude(Haiku) 꼬리질문 생성기 — 빠르게(목표 2초 이내), 짧은 프롬프트로."""

from __future__ import annotations

import logging
import time
from dataclasses import replace

from app.application.ports import FollowUpContext, FollowUpDraft, FollowUpPolicy, TurnRecord
from app.domain.code_lines import normalize_line_citations
from app.domain.grounding import (
    anchor_source_text,
    check_follow_up,
    leaked_answer_terms,
    stated_observations,
    submission_text,
)
from app.domain.question import Question
from app.domain.submission import CodeAnchor, student_label
from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient
from app.infrastructure.ai.korean import mentions
from app.infrastructure.ai.prompts import follow_up as prompts

logger = logging.getLogger(__name__)
EXCERPT_MAX_CHARS = 600
HISTORY_PROMPT_MAX_CHARS = 160
HISTORY_ANSWER_MAX_CHARS = 400
SAFE_FOLLOW_UP = "방금 설명하신 내용을 표시한 부분과 연결해 조금 더 구체적으로 말씀해 주세요."


def render_criterion(question: Question) -> str:
    criterion = question.criterion
    if criterion is None:
        return ""
    levels = criterion.levels
    return prompts.CRITERION.format(
        title=criterion.title,
        understood=levels.understood or "(없음)",
        partial=levels.partial or "(없음)",
        not_explained=levels.not_explained or "(없음)",
        avoid=criterion.blueprint.avoid or "(없음)",
    )


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render_history(turns: tuple[TurnRecord, ...]) -> str:
    """직전 턴보다 앞선 문답(짧게). 무엇이 이미 설명됐는지 모델이 판단하는 데 쓴다."""
    lines = [
        f"- Q: {_clip(t.prompt, HISTORY_PROMPT_MAX_CHARS)}\n"
        f"  A: {_clip(t.transcript, HISTORY_ANSWER_MAX_CHARS)}"
        for t in turns[:-1]
    ]
    return "\n".join(lines) or "(없음 — 직전 질문이 본 질문입니다)"


def render_points(question: Question, turns: tuple[TurnRecord, ...]) -> str:
    """질문이 물은 것(기대 개념, 중요한 순)과 학생 답에 그 단서가 나왔는지(결정적 표시).

    추가 호출 없이, 이미 있는 꼬리질문 프롬프트에 싣는다. 단서가 나왔다고 설명한 것은 아니므로
    최종 판단은 모델이 문답을 읽고 한다."""
    said = " ".join(t.transcript for t in turns)
    lines = []
    for number, concept in enumerate(question.concepts, start=1):
        heard = any(mentions(said, keyword) for keyword in concept.keywords)
        mark = "학생 답에 단서가 나옴(설명했는지는 문답으로 판단)" if heard else "아직 나오지 않음"
        lines.append(f"{number}. {concept.label} — {mark}")
    return "\n".join(lines) or "(없음)"


def hint_problems(context: FollowUpContext, prompt: str) -> list[str]:
    """꼬리질문이 답을 먼저 말했나: 기대 개념의 단서 가운데 학생이 아직 말하지 않았고 제출물·앞선
    질문에도 없는 낱말을 쓰면 안 된다(그 낱말은 학생이 스스로 말해야 한다)."""
    question = context.question
    known = (
        question.prompt,
        *(text for t in context.turns for text in (t.prompt, t.transcript, *t.interjections)),
        anchor_source_text(context.submission, question.anchor),
        submission_text(context.submission),
    )
    terms = (keyword for concept in question.concepts for keyword in concept.keywords)
    problems = [
        f"꼬리질문이 답을 먼저 말했습니다: '{term}'을(를) 쓰지 말고, 그 자리만 가리켜 학생이 말하게 하세요"
        for term in leaked_answer_terms(prompt, terms, known)
    ]
    # 그 자리에서 무엇이 일어나는지를 풀어 쓴 뒤 묻는 꼴("… 같은 i로 채우는 건 …"). 관찰을 담는 말은
    # 학생이 했거나 짚은 곳에 적혀 있을 때만 쓸 수 있다(제출물 어딘가에 있는 흔한 낱말로는 안 된다).
    observed = stated_observations(prompt, known[:-1])
    if observed:
        words = ", ".join(f"'{word}'" for word in observed)
        problems.append(
            f"꼬리질문이 그 자리에서 일어나는 일을 먼저 말했습니다({words}): 자리(줄 번호·화면에 보이는 "
            "이름)만 가리키고, 무엇이 일어나는지는 학생이 말하게 하세요"
        )
    return problems


class ClaudeFollowUpPolicy:
    """`FollowUpPolicy` 구현. 실패하거나 느리면 규칙 기반 정책으로 대체한다."""

    def __init__(
        self,
        client: ClaudeJsonClient,
        *,
        model: str,
        fallback: FollowUpPolicy,
        timeout_sec: float = 6.0,
    ) -> None:
        self._client = client
        self._model = model
        self._fallback = fallback
        self._timeout = timeout_sec

    async def decide(self, context: FollowUpContext) -> FollowUpDraft | None:
        last = context.turns[-1]
        question = context.question
        started = time.perf_counter()
        # 코드는 줄 번호가 화면에 보인다. 글·쪽 제출물은 위치 번호를 뺀 이름으로만 알려 준다.
        anchor = question.anchor
        where = (
            anchor.short_label()
            if isinstance(anchor, CodeAnchor)
            else student_label(anchor.short_label(), context.submission.anchor_text(anchor))
        )
        problems: list[str] = []
        for attempt in (1, 2):
            user = prompts.USER.format(
                where=where,
                excerpt=context.submission.anchor_text(question.anchor)[:EXCERPT_MAX_CHARS],
                question=question.prompt,
                history=render_history(context.turns),
                last_prompt=last.prompt,
                last_answer=last.transcript,
                required=str(context.required).lower(),
                final=str(context.is_final).lower(),
                points=render_points(question, context.turns),
                criterion=render_criterion(context.question),
                problems=prompts.RETRY.format(problems="\n".join(problems)) if problems else "",
            )
            try:
                data = await self._client.complete_json(
                    model=self._model,
                    system=prompts.SYSTEM,
                    user=user,
                    schema=prompts.SCHEMA,
                    max_tokens=600,
                    effort="low",
                    timeout_sec=self._timeout,
                    purpose=f"꼬리질문#{attempt}" if attempt > 1 else "꼬리질문",
                    fast=True,  # 학생이 기다린다: 재시도 없이, 빠른 차선으로
                )
            except ClaudeCallError as exc:
                logger.warning("꼬리질문 생성 실패(%s) → 규칙 기반으로 대체", exc)
                return await self._grounded_fallback(context)
            finally:
                logger.info("꼬리질문 소요 %.0fms", (time.perf_counter() - started) * 1000)

            need = bool(data.get("need_follow_up")) or context.required
            if not need:
                return None
            prompt = " ".join(str(data.get("prompt", "")).split())
            if isinstance(anchor, CodeAnchor):
                # 여러 줄 문장의 이어 쓴 줄을 가리켰으면 그 문장의 첫 줄로(학생이 화면에서 찾는 줄)
                prompt = normalize_line_citations(
                    prompt, context.submission.code_chunks, anchor.path
                )
            quoted = str(data.get("quoted_phrase", "")).strip()
            problems = ["꼬리질문 문장이 비어 있습니다"] if not prompt else []
            problems += check_follow_up(
                context.submission, question.anchor, prompt, last.transcript, quoted
            )
            problems += hint_problems(context, prompt)
            if not problems:
                return FollowUpDraft(prompt=prompt, reason=str(data.get("reason", "")))
            logger.info("꼬리질문 근거 문제: %s", problems)
            # 시간이 넉넉할 때만 한 번 더(답을 기다리는 학생이 있다)
            if time.perf_counter() - started > self._timeout / 2:
                break
        # 모델은 이어 물어야 한다고 보았지만 문장을 쓸 수 없었다 → 규칙 기반으로 반드시 하나 만든다
        return await self._grounded_fallback(replace(context, required=True))

    async def _grounded_fallback(self, context: FollowUpContext) -> FollowUpDraft | None:
        """규칙 기반 꼬리질문도 같은 검사를 거친다. 그래도 안 되면 기준 안의 안전한 일반 질문."""
        draft = await self._fallback.decide(context)
        if draft is None:
            return None
        last = context.turns[-1]
        anchor = context.question.anchor
        if not check_follow_up(context.submission, anchor, draft.prompt, last.transcript):
            return draft
        hint = context.question.follow_up_hint
        if hint and not check_follow_up(context.submission, anchor, hint, last.transcript):
            return FollowUpDraft(prompt=hint, reason="예비 꼬리질문(근거 확인됨)")
        return FollowUpDraft(prompt=SAFE_FOLLOW_UP, reason="학생 말을 다시 짚는 일반 질문")
