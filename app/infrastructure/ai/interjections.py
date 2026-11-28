"""끼어들기 질문 미리 만들기.

학생이 답하는 도중 특정 용어를 말하면 클라이언트가 브라우저 음성 인식(키워드 감지)으로
알아채고 바로 띄우는 짧은 질문이다. 서버 왕복이 없도록 질문 생성 시점에 만들어 둔다.
트리거 용어는 제출물 용어집(식별자)과 질문의 기대 개념에서 고른다.
"""

from __future__ import annotations

import re

from app.domain.glossary import Glossary
from app.domain.question import Concept, InterjectionDraft
from app.domain.submission import Anchor, CodeAnchor, RegionAnchor
from app.infrastructure.ai.korean import josa, spoken_label

MIN_INTERJECTIONS = 2
MAX_INTERJECTIONS = 4

# 학생이 한국어·영어 어느 쪽으로 말해도 잡히도록 한 짝으로 묶는다.
ALIASES: dict[str, tuple[str, ...]] = {
    "해시": ("hash", "해쉬"),
    "딕셔너리": ("dict", "dictionary", "사전"),
    "리스트": ("list", "배열"),
    "정렬": ("sort", "sorted"),
    "람다": ("lambda",),
    "키": ("key",),
    "소문자": ("lower", "lowercase"),
    "예외": ("exception", "에러"),
    "반복문": ("for", "루프", "loop"),
    "슬라이싱": ("slice", "slicing"),
}
_STEM_ENDINGS = "찾닫쌓내아려해세받"
_FUNCTION_WORDS = frozenset(
    {"그래서", "때문", "보다", "바꿔", "왜냐하면", "하나씩", "각각", "앞에서", "이어", "직접",
     "처음부터", "전부", "있는 만큼", "없으면", "없을", "동작", "대상"}
)  # fmt: skip
_ALIAS_OF = {alias.lower(): main for main, aliases in ALIASES.items() for alias in aliases}

CODE_TEMPLATES = (
    "방금 말한 '{term}'{i_ga} {where}에서 실제로 어떻게 쓰이는지 이어서 말해 주세요.",
    "잠깐요, '{term}'{eul} 쓰지 않으면 {where}의 동작이 어떻게 달라지는지도 말해 주세요.",
    "'{term}' 얘기가 나왔는데, 그게 여기서 왜 필요한지 한 문장으로 덧붙여 주세요.",
    "방금 '{term}'{rago} 하셨죠. {where}에서 그 부분을 짚어 가며 이어서 설명해 주세요.",
)
DOCUMENT_TEMPLATES = (
    "방금 말한 '{term}'{i_ga} {where}의 주장과 어떻게 이어지는지 계속 말해 주세요.",
    "'{term}' 얘기가 나왔는데, 그 근거가 {where}의 어느 부분인지 덧붙여 주세요.",
    "방금 '{term}'{rago} 하셨죠. 그게 결론에 어떤 영향을 주는지 이어서 말해 주세요.",
    "잠깐요, '{term}'{i_ga} 없다면 {where}의 주장은 어떻게 달라질까요?",
)
REGION_TEMPLATES = (
    "방금 말한 '{term}'{i_ga} {where}에서 어디에 드러나는지 이어서 말해 주세요.",
    "'{term}' 얘기가 나왔는데, 그게 {where}의 어느 부분과 이어지는지 덧붙여 주세요.",
    "방금 '{term}'{rago} 하셨죠. 그게 판단에 어떤 영향을 줬는지 이어서 말해 주세요.",
    "잠깐요, '{term}'{eul} 빼고 생각하면 {where}에서 내린 결론은 어떻게 달라질까요?",
)


def pointer(anchor: Anchor) -> str:
    """글·쪽 제출물에서 질문이 가리킨 곳을 부르는 말("표시한 표")."""
    if isinstance(anchor, RegionAnchor):
        return {"table": "표시한 표", "figure": "표시한 그림", "handwriting": "표시한 줄"}.get(
            anchor.region_kind.value, "표시한 문단"
        )
    return "표시한 문단"


def _spoken_variants(identifier: str) -> tuple[str, ...]:
    """count_words → ("count_words", "count words")."""
    spaced = re.sub(r"[_\-]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", identifier)).lower()
    return (identifier,) if spaced == identifier else (identifier, spaced)


def _concept_terms(concepts: tuple[Concept, ...]) -> list[str]:
    terms: list[str] = []
    for concept in concepts:
        for keyword in concept.keywords:
            usable = (
                " " not in keyword
                and keyword[-1] not in _STEM_ENDINGS
                and len(keyword) >= 2
                and keyword not in _FUNCTION_WORDS
            )
            if usable and keyword not in terms:
                terms.append(keyword)
    return terms


def _anchor_identifiers(anchor: Anchor, glossary: Glossary) -> list[str]:
    if not isinstance(anchor, CodeAnchor):
        return []
    text = "\n".join(line.text for line in anchor.snippet)
    return [t for t in glossary.terms if len(t) >= 3 and re.search(rf"\b{re.escape(t)}\b", text)]


def build_interjections(
    anchor: Anchor, concepts: tuple[Concept, ...], glossary: Glossary
) -> tuple[InterjectionDraft, ...]:
    # 코드는 줄·함수 이름이 화면에 보이지만, 글·쪽 제출물은 쪽·문단 번호 대신 표시한 곳을 가리킨다
    where = (
        spoken_label(anchor.short_label()) if isinstance(anchor, CodeAnchor) else pointer(anchor)
    )
    concept_terms = _concept_terms(concepts)
    # 우선순위: 한·영 별칭이 있는 개념 용어 → 질문 줄의 식별자(2개까지) → 나머지 개념 용어 → 용어집
    aliased = [t for t in concept_terms if t in ALIASES]
    plain = [t for t in concept_terms if t not in ALIASES]
    candidates: list[tuple[str, tuple[str, ...]]] = [
        (term, (term, *ALIASES[term])) for term in aliased
    ]
    candidates += [
        (identifier, _spoken_variants(identifier))
        for identifier in _anchor_identifiers(anchor, glossary)[:2]
    ]
    candidates += [(term, (term,)) for term in plain]
    for term in glossary.terms:
        if len(candidates) >= MIN_INTERJECTIONS:
            break
        if len(term) >= 3:
            candidates.append((term, _spoken_variants(term)))

    if isinstance(anchor, CodeAnchor):
        templates = CODE_TEMPLATES
    elif isinstance(anchor, RegionAnchor):
        templates = REGION_TEMPLATES
    else:
        templates = DOCUMENT_TEMPLATES
    drafts: list[InterjectionDraft] = []
    seen: set[str] = set()
    for term, triggers in candidates:
        key = _ALIAS_OF.get(term.lower(), term).lower()
        if key in seen:
            continue
        seen.add(key)
        prompt = templates[len(drafts) % len(templates)].format(
            term=term,
            where=where,
            i_ga=josa(term, "이", "가"),
            eul=josa(term, "을", "를"),
            rago=josa(term, "이라고", "라고"),
        )
        drafts.append(
            InterjectionDraft(trigger_terms=tuple(dict.fromkeys(triggers)), prompt=prompt)
        )
        if len(drafts) >= MAX_INTERJECTIONS:
            break
    return tuple(drafts)
