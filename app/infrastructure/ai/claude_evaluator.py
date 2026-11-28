"""Claude 답변 평가기. 전사본에 없는 인용은 걸러 내고, 실패하면 규칙 기반 평가로 대체한다."""

from __future__ import annotations

import logging
from dataclasses import replace

from app.application.ports import AnswerEvaluator, EvaluationContext
from app.domain.answer import TurnKind
from app.domain.assessment import (
    RULE_BASED_FLAG,
    SCOPE_FLAG,
    SUMMARY_FLAG,
    VERDICT_LABELS_KO,
    QuestionAssessment,
    Verdict,
)
from app.domain.code_lines import normalize_line_citations
from app.domain.grounding import asked_in, check_summary, cited_name_problems
from app.domain.question import Question
from app.domain.submission import CodeAnchor, DocumentChunk, Submission
from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient
from app.infrastructure.ai.korean import compact
from app.infrastructure.ai.prompts import evaluation as prompts

logger = logging.getLogger(__name__)


WHOLE_MAX_CHARS = 12_000


def submission_context(submission: Submission, limit: int = WHOLE_MAX_CHARS) -> str:
    """평가가 "원문에 없다"고 잘못 단정하지 않도록 제출물 전체 글을 함께 준다(길면 앞부분만)."""
    if submission.page_blocks:
        parts = [f"[{b.label}] {b.text}" for b in submission.page_blocks if b.text.strip()]
    else:
        parts = []
        for chunk in submission.chunks:
            if isinstance(chunk, DocumentChunk):
                parts.append(f"[{chunk.page}쪽 {chunk.paragraph}문단] {chunk.text}")
            else:
                numbered = "\n".join(f"{n.number}: {n.text}" for n in chunk.numbered())
                parts.append(f"[{chunk.path}]\n{numbered}")
    text = "\n".join(parts)
    return text if len(text) <= limit else text[:limit] + "\n…(이하 생략)"


def render_levels(question: Question) -> str:
    """교수가 정한 수준 문장(없으면 빈 문자열 — 일반 기준으로 평가)."""
    criterion = question.criterion
    if criterion is None or criterion.levels.is_empty:
        return ""
    levels = criterion.levels
    return prompts.LEVELS.format(
        title=criterion.title,
        understood=levels.understood or "(없음)",
        partial=levels.partial or "(없음)",
        not_explained=levels.not_explained or "(없음)",
    )


def asked_texts(context: EvaluationContext) -> tuple[str, ...]:
    """학생이 실제로 받은 질문 문장들: 본 질문, 꼬리질문, 답하는 도중 뜬 끼어들기.

    교수의 루브릭이 있으면 기준 제목과 수준 문장도 넣는다 — 수준 문장이 판정의 잣대이므로,
    수준 문장이 요구하는 것은 물은 것으로 본다."""
    question = context.question
    criterion = question.criterion
    levels = (
        (criterion.title, *(text for _, text in criterion.levels.items()))
        if criterion is not None and not criterion.levels.is_empty
        else ()
    )
    turns = tuple(text for t in context.turns for text in (t.prompt, *t.interjections))
    return tuple(text for text in (question.prompt, *turns, *levels) if text.strip())


def render_turns(context: EvaluationContext) -> str:
    lines: list[str] = []
    for turn in context.turns:
        kind = "본 질문" if turn.kind is TurnKind.MAIN else "꼬리질문"
        lines.append(f"- ({kind}) Q: {turn.prompt}")
        lines.extend(f"  (답하는 도중 끼어들기로 물음) Q: {text}" for text in turn.interjections)
        lines.append(f"  A: {turn.transcript}")
    return "\n".join(lines)


def split_by_scope(
    raw_missing: object, raw_unasked: object, asked: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...], int, tuple[tuple[str, str], ...]]:
    """모델이 "빠졌다"고 적은 것을 물은 것과 묻지 않은 것으로 가른다(결정적).

    `asked_quote`가 학생이 받은 질문 문장에 글자 그대로 있어야 빠진 것으로 남는다. 구절을 대지 못했거나
    질문에 없는 구절이면 참고(`concepts_unasked`)로 옮긴다.
    돌려주는 값: (빠진 것, 묻지 않은 것, 옮긴 수, 빠진 것마다 (개념, 물은 구절) — 같은 개념은 처음 것).
    """
    missing: list[str] = []
    moved: list[str] = []
    quotes: dict[str, str] = {}
    for item in raw_missing if isinstance(raw_missing, list) else []:
        if isinstance(item, dict):
            concept = str(item.get("concept") or "").strip()
            quote = str(item.get("asked_quote") or "")
        else:  # 구절 없이 온 항목은 물었다는 근거가 없다
            concept, quote = str(item).strip(), ""
        if not concept:
            continue
        if asked_in(quote, asked):
            missing.append(concept)
            quotes.setdefault(concept, quote.strip())
        else:
            moved.append(concept)
    noted = [str(c).strip() for c in (raw_unasked if isinstance(raw_unasked, list) else [])]
    unasked = tuple(dict.fromkeys(c for c in (*moved, *noted) if c and c not in missing))
    kept = tuple(dict.fromkeys(missing))
    return kept, unasked, len(moved), tuple((c, quotes[c]) for c in kept)


def _clamp(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return round(max(0.0, min(1.0, number)), 2)


class ClaudeAnswerEvaluator:
    """`AnswerEvaluator` 구현."""

    def __init__(self, client: ClaudeJsonClient, *, model: str, fallback: AnswerEvaluator) -> None:
        self._client = client
        self._model = model
        self._fallback = fallback

    async def evaluate(self, context: EvaluationContext) -> QuestionAssessment:
        question = context.question
        turns_text = render_turns(context)
        concepts = "\n".join(
            f"- {c.label} (단서: {', '.join(c.keywords)})" for c in question.concepts
        )
        user = prompts.USER.format(
            where=question.anchor.describe(),
            excerpt=context.submission.anchor_text(question.anchor),
            question=question.prompt,
            intent=question.intent,
            concepts=concepts,
            levels=render_levels(question),
            turns=turns_text,
            whole=submission_context(context.submission),
        )
        try:
            data = await self._client.complete_json(
                model=self._model,
                system=prompts.SYSTEM,
                user=user,
                schema=prompts.SCHEMA,
                max_tokens=4_000,
                effort="medium",
                purpose="답변 평가",
            )
            verdict = Verdict(str(data["verdict"]))
        except (ClaudeCallError, KeyError, ValueError) as exc:
            logger.warning("답변 평가 실패(%s) → 규칙 기반으로 대체", exc)
            rough = await self._fallback.evaluate(context)
            # 낱말 맞추기로 낸 판정임을 교수에게 보인다(다시 평가할 수 있다)
            return replace(rough, flags=tuple(dict.fromkeys((*rough.flags, RULE_BASED_FLAG))))

        transcripts = compact(" ".join(t.transcript for t in context.turns))
        quotes = tuple(
            str(q).strip()
            for q in data.get("evidence_quotes", [])
            if str(q).strip() and compact(str(q)) in transcripts
        )[:3]
        has_follow_up = any(t.kind is TurnKind.FOLLOW_UP for t in context.turns)
        follow_up_raw = data.get("follow_up_coverage", -1)
        raw_missing, raw_unasked, moved, raw_asked = split_by_scope(
            data.get("concepts_missing"), data.get("concepts_unasked"), asked_texts(context)
        )
        if moved:
            logger.warning(
                "평가: 묻지 않은 것을 빠진 것으로 적음 → 참고로 옮김(%d개) 질문=%r",
                moved,
                question.prompt,
            )
        summary, explained, missing, unasked, flags = grounded_summary(
            context,
            str(data.get("summary", "")).strip(),
            tuple(str(c) for c in data.get("concepts_explained", [])),
            raw_missing,
            raw_unasked,
        )
        if moved:
            flags = (*flags, SCOPE_FLAG)
        return QuestionAssessment(
            verdict=verdict,
            summary=summary,
            evidence_quotes=quotes,
            concepts_explained=explained,
            concepts_missing=missing,
            main_coverage=_clamp(data.get("main_coverage")),
            follow_up_coverage=_clamp(follow_up_raw) if has_follow_up else None,
            flags=flags,
            concepts_unasked=unasked,
            missing_asked=kept_asked(context, raw_asked, missing),
        )


def kept_asked(
    context: EvaluationContext, asked: tuple[tuple[str, str], ...], missing: tuple[str, ...]
) -> tuple[tuple[str, str], ...]:
    """사후 검사(`grounded_summary`)를 지나 남은 빠진 개념에만 물은 구절을 붙인다.

    사후 검사는 코드의 줄 번호 표기를 고쳐 적으므로 같은 방식으로 고친 이름으로 맞춘다."""
    anchor = context.question.anchor
    by_concept: dict[str, str] = {}
    for raw, quote in asked:
        concept = (
            normalize_line_citations(raw, context.submission.code_chunks, anchor.path)
            if isinstance(anchor, CodeAnchor)
            else raw
        )
        by_concept.setdefault(concept, quote)
    return tuple((c, by_concept[c]) for c in missing if c in by_concept)


def grounded_summary(
    context: EvaluationContext,
    summary: str,
    explained: tuple[str, ...],
    missing: tuple[str, ...],
    unasked: tuple[str, ...] = (),
) -> tuple[str, tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """요약·개념 목록의 사후 검사. 답변·제출물·질문에 없는 사실을 말하면 보수적으로 고쳐 쓰고 표시한다.

    돌려주는 값: (요약, 설명한 것, 빠진 것, 묻지 않은 것, 표시)."""
    question = context.question
    transcript = " ".join(t.transcript for t in context.turns)
    criterion = question.criterion
    anchor = question.anchor
    if isinstance(anchor, CodeAnchor):
        # 요약이 여러 줄 문장의 이어 쓴 줄을 가리켰으면 그 문장의 첫 줄로 고쳐 적는다
        chunks = context.submission.code_chunks
        summary = normalize_line_citations(summary, chunks, anchor.path)
        explained = tuple(normalize_line_citations(c, chunks, anchor.path) for c in explained)
        missing = tuple(normalize_line_citations(c, chunks, anchor.path) for c in missing)
        unasked = tuple(normalize_line_citations(c, chunks, anchor.path) for c in unasked)
    extra = (
        question.prompt,
        question.intent,
        *(c.label for c in question.concepts),
        *(text for t in context.turns for text in (t.prompt, *t.interjections)),
        # 판정 이름과 교수의 루브릭(기준 제목·수준 문장)은 요약이 그대로 옮겨도 되는 말이다.
        *VERDICT_LABELS_KO.values(),
        *(v.value for v in Verdict),
        *((criterion.title, *(text for _, text in criterion.levels.items())) if criterion else ()),
    )

    def problems_in(text: str) -> list[str]:
        # 줄 번호에 붙여 말한 이름("33행의 upper")은 그 줄이 속한 문장에 있어야 한다
        return [
            *check_summary(text, transcript, context.submission, extra),
            *cited_name_problems(text, context.submission, anchor, "요약"),
        ]

    def ok(text: str) -> bool:
        return not problems_in(text)

    kept_explained = tuple(c for c in explained if ok(c))
    kept_missing = tuple(c for c in missing if ok(c))
    kept_unasked = tuple(c for c in unasked if ok(c))
    problems = problems_in(summary)
    kept = (*kept_explained, *kept_missing, *kept_unasked)
    dropped = len(explained) + len(missing) + len(unasked) - len(kept)
    if not problems and not dropped:
        return summary, kept_explained, kept_missing, kept_unasked, ()
    logger.warning(
        "평가 요약 근거 문제 → %s: %s | 요약=%r | 뺀 개념=%s",
        "요약을 버리고 보수적으로 고쳐 씀" if problems else "개념만 뺌",
        problems or f"개념 {dropped}개",
        summary,
        [c for c in (*explained, *missing, *unasked) if c not in kept],
    )
    if problems:
        said = ", ".join(kept_explained) or "없음"
        not_said = ", ".join(kept_missing) or "없음"
        summary = (
            f"설명한 개념: {said} / 빠진 개념: {not_said} (자동 요약은 근거가 확인되지 않아 생략)"
        )
    return summary, kept_explained, kept_missing, kept_unasked, (SUMMARY_FLAG,)
