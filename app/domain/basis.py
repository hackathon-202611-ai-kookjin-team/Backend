"""리포트 항목의 판단 근거(`basis`): AI가 왜 그 수준을 제안했는지 학생 말·질문 문장으로 보인다.

새 AI 호출은 없다. 평가가 이미 낸 것(제안 판정·설명한 개념·빠진 개념과 그것을 물은 구절)을
학생의 전사본·질문 문장에 이어 붙일 뿐이다. 인용은 모두 원문 그대로이고, 찾지 못하면 None이다.
I/O 없는 순수 함수만 둔다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.domain.assessment import QuestionAssessment, Verdict
from app.domain.grounding import asked_in
from app.domain.session import QuestionProgress

_SENTENCE_BREAK = re.compile(r"(?<=[.?!。…])\s+|\n+")
_WORD = re.compile(r"\w+")
MIN_WORD_CHARS = 2
STEM_CHARS = 2  # 조사·어미가 달라도 맞추려고 앞 두 글자만 견준다(분비물이/분비물을)


@dataclass(frozen=True, slots=True)
class SaidBasis:
    concept: str
    quote: str | None  # 학생 전사본에 글자 그대로 있는 문장
    turn_id: str | None


@dataclass(frozen=True, slots=True)
class MissingBasis:
    concept: str
    asked_quote: str | None  # 그것을 물은 질문 구절(질문 문장에 글자 그대로)
    asked_turn_id: (
        str | None
    )  # 그 구절이 든 본 질문·꼬리질문의 턴. 끼어들기·수준 문장에만 있으면 None


@dataclass(frozen=True, slots=True)
class Basis:
    level: Verdict  # AI 제안 판정
    level_sentence: str | None  # 질문이 든 기준 사본의 그 수준 문장
    said: tuple[SaidBasis, ...]
    missing: tuple[MissingBasis, ...]
    unasked: tuple[str, ...]


def split_sentences(text: str) -> list[str]:
    """문장 끝 부호 뒤·줄바꿈에서 나눈다. 조각은 원문의 부분 문자열 그대로다(앞뒤 공백만 걷음)."""
    return [part.strip() for part in _SENTENCE_BREAK.split(text) if part.strip()]


def _stems(text: str) -> set[str]:
    return {w.lower()[:STEM_CHARS] for w in _WORD.findall(text) if len(w) >= MIN_WORD_CHARS}


def overlap(concept: str, sentence: str) -> int:
    """개념의 낱말(2글자 이상) 가운데 문장에 앞 두 글자가 같은 낱말로 나오는 수."""
    return len(_stems(concept) & _stems(sentence))


def _counted(item: QuestionProgress) -> list[tuple[str, str]]:
    """(턴 id, 평가에 쓰인 시도의 전사본) — 본 답 → 꼬리 답."""
    return [(t.id, t.latest.transcript) for t in item.turns if t.latest is not None]


def _said(concept: str, candidates: list[str], transcripts: list[tuple[str, str]]) -> SaidBasis:
    best: str | None = None
    best_score = 0
    for candidate in candidates:
        score = overlap(concept, candidate)
        if score > best_score:  # 같으면 앞의 것(평가가 고른 근거 구절이 먼저)
            best, best_score = candidate, score
    if best is None:
        return SaidBasis(concept=concept, quote=None, turn_id=None)
    turn_id = next((tid for tid, text in transcripts if best in text), None)
    return SaidBasis(concept=concept, quote=best, turn_id=turn_id)


def _verbatim(quote: str, text: str) -> str | None:
    """`quote`를 띄어쓰기·대소문자를 무시하고 `text`에서 찾아, 찾은 원문 부분을 그대로 돌려준다."""
    target = quote.strip().strip("…").strip(".?!").strip()
    chars = [c for c in target if not c.isspace()]
    if not chars:
        return None
    pattern = r"\s*".join(re.escape(c) for c in chars)
    found = re.search(pattern, text, flags=re.IGNORECASE)
    return found.group(0) if found else None


def _missing(concept: str, quote: str | None, item: QuestionProgress) -> MissingBasis:
    if not quote:
        return MissingBasis(concept=concept, asked_quote=None, asked_turn_id=None)
    for turn in item.turns:  # 본 질문 → 꼬리질문
        if asked_in(quote, (turn.prompt,)) and (exact := _verbatim(quote, turn.prompt)):
            return MissingBasis(concept=concept, asked_quote=exact, asked_turn_id=turn.id)
    criterion = item.question.criterion
    others: Iterable[str] = (
        *(i.prompt for i in item.question.interjections),
        *((criterion.title, *(t for _, t in criterion.levels.items())) if criterion else ()),
    )
    for text in others:
        if text and (exact := _verbatim(quote, text)):
            return MissingBasis(concept=concept, asked_quote=exact, asked_turn_id=None)
    return MissingBasis(concept=concept, asked_quote=None, asked_turn_id=None)


def build_basis(item: QuestionProgress, assessment: QuestionAssessment) -> Basis:
    criterion = item.question.criterion
    sentence = dict(criterion.levels.items()).get(assessment.verdict.value) if criterion else None
    transcripts = _counted(item)
    candidates = [
        *(q for q in assessment.evidence_quotes if any(q in text for _, text in transcripts)),
        *(s for _, text in transcripts for s in split_sentences(text)),
    ]
    asked = dict(reversed(assessment.missing_asked))  # 같은 개념이 여럿이면 앞의 것
    return Basis(
        level=assessment.verdict,
        level_sentence=sentence or None,
        said=tuple(_said(c, candidates, transcripts) for c in assessment.concepts_explained),
        missing=tuple(_missing(c, asked.get(c), item) for c in assessment.concepts_missing),
        unasked=tuple(assessment.concepts_unasked),
    )
