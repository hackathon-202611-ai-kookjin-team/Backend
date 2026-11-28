"""루브릭 기준(Criterion)과 출제 틀(Blueprint).

교수가 무엇을 어떤 각도로 물을지 정한다. AI는 각 학생 과제 위 어디에 적용할지만 찾는다.
- `levels`: 이해함·부분 이해·설명 못함을 가르는 교수의 수준 문장(평가기가 이 문장에 맞춰 제안한다)
- `blueprint`: 출제 틀 — 무엇을 묻는지(`ask`), 각도(`lens`), 어디를 짚을지(`focus`),
  묻지 말 것(`avoid`), 모든 학생에게 그대로 쓸 질문(`fixed_question`)
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from app.domain.errors import InvalidAssignmentError
from app.domain.submission import Anchor, BlockKind, CodeAnchor, DocumentAnchor, RegionAnchor

MIN_CRITERIA = 1
MAX_CRITERIA = 4
TITLE_MAX_CHARS = 120
TEXT_MAX_CHARS = 300
WEIGHT_MIN = 1
WEIGHT_MAX = 100
WEIGHT_TOTAL = 100  # 배점을 비우면 이 값을 기준 수로 고르게 나눈다
WEIGHT_MIXED_MESSAGE = "배점은 모든 기준에 적거나 모두 비워 주세요."


class Lens(StrEnum):
    """질문이 어떤 각도로 묻는가. 질문들은 되도록 서로 다른 각도를 쓴다."""

    EVIDENCE = "근거"
    PROCESS = "과정"
    WHAT_IF = "바꿔 보기"
    CONNECTION = "연결"
    ALTERNATIVE = "대안"


class Focus(StrEnum):
    """출제 틀이 짚으라고 한 곳의 종류. `any`면 AI가 고른다."""

    ANY = "any"
    TABLE = "table"
    FIGURE = "figure"
    TEXT = "text"
    HANDWRITING = "handwriting"
    CODE = "code"


FOCUS_NAMES: dict[Focus, str] = {
    Focus.ANY: "아무 곳",
    Focus.TABLE: "표",
    Focus.FIGURE: "그림·그래프",
    Focus.TEXT: "글",
    Focus.HANDWRITING: "손풀이",
    Focus.CODE: "코드",
}


class ReviewMode(StrEnum):
    """auto: 질문을 만들면 바로 응시. review: 교수가 검수·승인한 뒤에 응시가 열린다."""

    AUTO = "auto"
    REVIEW = "review"


def _clean(text: str | None) -> str:
    return " ".join((text or "").split())


def _check_length(text: str, what: str, limit: int = TEXT_MAX_CHARS) -> str:
    if len(text) > limit:
        raise InvalidAssignmentError(f"{what}은(는) {limit}자 이내로 써 주세요.")
    return text


@dataclass(frozen=True, slots=True)
class LevelDescriptors:
    """수준 문장. 비어 있으면 평가기는 일반 기준(개념을 자기 말로 설명했나)을 쓴다."""

    understood: str = ""
    partial: str = ""
    not_explained: str = ""

    @classmethod
    def of(
        cls, understood: str = "", partial: str = "", not_explained: str = ""
    ) -> LevelDescriptors:
        return cls(
            understood=_check_length(_clean(understood), "수준 문장"),
            partial=_check_length(_clean(partial), "수준 문장"),
            not_explained=_check_length(_clean(not_explained), "수준 문장"),
        )

    @property
    def is_empty(self) -> bool:
        return not (self.understood or self.partial or self.not_explained)

    def items(self) -> tuple[tuple[str, str], ...]:
        """(verdict 값, 문장) — 비어 있는 수준도 포함."""
        return (
            ("understood", self.understood),
            ("partial", self.partial),
            ("not_explained", self.not_explained),
        )


@dataclass(frozen=True, slots=True)
class Blueprint:
    ask: str = ""
    lens: Lens | None = None
    focus: Focus = Focus.ANY
    avoid: str = ""
    fixed_question: str | None = None

    @classmethod
    def of(
        cls,
        *,
        ask: str = "",
        lens: Lens | None = None,
        focus: Focus = Focus.ANY,
        avoid: str = "",
        fixed_question: str | None = None,
    ) -> Blueprint:
        fixed = _clean(fixed_question)
        return cls(
            ask=_check_length(_clean(ask), "출제 틀의 '무엇을 묻나'"),
            lens=lens,
            focus=focus,
            avoid=_check_length(_clean(avoid), "출제 틀의 '묻지 않을 것'"),
            fixed_question=_check_length(fixed, "고정 질문") or None,
        )


@dataclass(frozen=True, slots=True)
class Criterion:
    """루브릭 기준 하나 = 질문 하나. `index`는 과제 안에서 0부터.

    `weight`는 교수가 정한 배점(1~100). 0은 "아직 안 정함"으로, `check_criteria`·
    `distribute_weights`가 고르게 나눈 값으로 채운다(예전 저장분·질문의 기준 사본은 0일 수 있다).
    """

    index: int
    title: str
    levels: LevelDescriptors = field(default_factory=LevelDescriptors)
    blueprint: Blueprint = field(default_factory=Blueprint)
    weight: int = 0

    @property
    def mandate(self) -> str:
        """교수가 묻게 한 것(기준 제목·ask·고정 질문). 여기서 시킨 유형은 질문의 흠으로 보지 않는다."""
        blueprint = self.blueprint
        return " ".join(t for t in (self.title, blueprint.ask, blueprint.fixed_question) if t)

    @classmethod
    def of(
        cls,
        index: int,
        title: str,
        levels: LevelDescriptors | None = None,
        blueprint: Blueprint | None = None,
        weight: int | None = None,
    ) -> Criterion:
        text = _clean(title)
        if not text:
            raise InvalidAssignmentError("기준 제목이 비어 있어요.")
        return cls(
            index=index,
            title=_check_length(text, "기준 제목", TITLE_MAX_CHARS),
            levels=levels or LevelDescriptors(),
            blueprint=blueprint or Blueprint(),
            weight=0 if weight is None else _check_weight(weight),
        )


def _check_weight(weight: int) -> int:
    if isinstance(weight, bool) or not isinstance(weight, int):
        raise InvalidAssignmentError(f"배점은 {WEIGHT_MIN}~{WEIGHT_MAX} 사이 정수로 적어 주세요.")
    if not WEIGHT_MIN <= weight <= WEIGHT_MAX:
        raise InvalidAssignmentError(f"배점은 {WEIGHT_MIN}~{WEIGHT_MAX} 사이로 적어 주세요.")
    return weight


def even_weights(count: int) -> list[int]:
    """100을 고르게 나눈다. 나머지는 앞 기준부터 1씩(3개 → 34·33·33)."""
    if count <= 0:
        return []
    base, rest = divmod(WEIGHT_TOTAL, count)
    return [base + (1 if i < rest else 0) for i in range(count)]


def distribute_weights(criteria: tuple[Criterion, ...]) -> tuple[Criterion, ...]:
    """배점을 채운다. 모두 비었으면(0) 고르게 나누고, 일부만 있으면 `InvalidAssignmentError`."""
    given = [c.weight for c in criteria if c.weight]
    if not given:
        weights = even_weights(len(criteria))
        return tuple(replace(c, weight=w) for c, w in zip(criteria, weights, strict=True))
    if len(given) != len(criteria):
        raise InvalidAssignmentError(WEIGHT_MIXED_MESSAGE)
    for weight in given:
        _check_weight(weight)
    return criteria


def criterion_from_mapping(index: int, data: Mapping[str, object]) -> Criterion:
    """JSON 모양(`{title, levels{...}, blueprint{...}}`) → 기준. 형식이 틀리면 `InvalidAssignmentError`."""
    levels = data.get("levels") or {}
    bp = data.get("blueprint") or {}
    if not isinstance(levels, Mapping) or not isinstance(bp, Mapping):
        raise InvalidAssignmentError("기준의 levels·blueprint 형식이 맞지 않아요.")
    lens, focus, fixed = bp.get("lens"), bp.get("focus") or "any", bp.get("fixed_question")
    weight = data.get("weight")
    if weight is not None and (isinstance(weight, bool) or not isinstance(weight, int)):
        raise InvalidAssignmentError("기준의 weight 형식이 맞지 않아요.")
    try:
        lens_value = Lens(str(lens)) if lens else None
        focus_value = Focus(str(focus))
    except ValueError as exc:
        raise InvalidAssignmentError(f"알 수 없는 lens·focus 값: {lens}, {focus}") from exc
    return Criterion.of(
        index,
        str(data.get("title") or ""),
        LevelDescriptors.of(
            understood=str(levels.get("understood") or ""),
            partial=str(levels.get("partial") or ""),
            not_explained=str(levels.get("not_explained") or ""),
        ),
        Blueprint.of(
            ask=str(bp.get("ask") or ""),
            lens=lens_value,
            focus=focus_value,
            avoid=str(bp.get("avoid") or ""),
            fixed_question=str(fixed) if fixed else None,
        ),
        weight=weight,
    )


def check_criteria(criteria: tuple[Criterion, ...]) -> tuple[Criterion, ...]:
    """1~4개, index는 0부터 차례로 다시 매기고 배점을 채운다(`distribute_weights`)."""
    if not MIN_CRITERIA <= len(criteria) <= MAX_CRITERIA:
        raise InvalidAssignmentError(
            f"루브릭 기준은 {MIN_CRITERIA}~{MAX_CRITERIA}개여야 해요(지금 {len(criteria)}개)."
        )
    return distribute_weights(tuple(replace(c, index=i) for i, c in enumerate(criteria)))


# ── 검수 점검(규칙) ─────────────────────────────────────────────────────────

# 질문이 겨냥한 루브릭 기준과 맞지 않아 보인다(검증 단계의 판단, 또는 다른 기준용 질문을 끌어다 씀).
ALIGNMENT_FLAG = "기준과 맞지 않을 수 있음"

_WORD = re.compile(r"[가-힣A-Za-z0-9]+")
_JOSA = (
    "으로",
    "에서",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "의",
    "에",
    "과",
    "와",
    "도",
    "만",
    "로",
)
_AVOID_STOP = {
    "묻지", "묻는다", "묻기", "묻지는", "않는다", "않음", "않기", "않습니다", "말고", "말기", "질문",
    "다루지", "금지", "하지", "마세요", "것", "등", "제외", "대신", "물어보지", "따로", "직접",
}  # fmt: skip


def _strip_josa(word: str) -> str:
    for josa in _JOSA:
        if word.endswith(josa) and len(word) - len(josa) >= 2:
            return word[: -len(josa)]
    return word


def avoid_terms(avoid: str) -> list[str]:
    """'약물 용량 계산은 묻지 않는다' → ['약물', '용량', '계산']."""
    terms: list[str] = []
    for word in _WORD.findall(avoid):
        if word in _AVOID_STOP:
            continue
        stem = _strip_josa(word)
        if len(stem) >= 2 and stem not in _AVOID_STOP and stem not in terms:
            terms.append(stem)
    return terms


def anchor_focus(anchor: Anchor) -> Focus:
    if isinstance(anchor, CodeAnchor):
        return Focus.CODE
    if isinstance(anchor, DocumentAnchor):
        return Focus.TEXT
    assert isinstance(anchor, RegionAnchor)
    return Focus(anchor.region_kind.value)


def focus_matches(focus: Focus, anchor: Anchor) -> bool:
    return focus is Focus.ANY or anchor_focus(anchor) is focus


def focus_block_kind(focus: Focus) -> BlockKind | None:
    try:
        return BlockKind(focus.value)
    except ValueError:
        return None


def review_flags(prompt: str, anchor: Anchor, criterion: Criterion | None) -> tuple[str, ...]:
    """출제 틀과 맞지 않는 점(규칙 검사). 판정이 아니라 교수가 먼저 볼 곳을 알려 주는 표시다."""
    if criterion is None:
        return ()
    blueprint = criterion.blueprint
    flags: list[str] = []
    if not focus_matches(blueprint.focus, anchor):
        flags.append(
            f"틀에서 벗어남: {FOCUS_NAMES[blueprint.focus]}가 아닌 "
            f"{FOCUS_NAMES[anchor_focus(anchor)]}을(를) 짚음"
        )
    terms = avoid_terms(blueprint.avoid)
    if terms:
        spaceless = prompt.replace(" ", "")
        hit = [t for t in terms if t in spaceless]
        if len(hit) >= min(2, len(terms)):
            flags.append(f"틀에서 벗어남: '{' '.join(hit)}'을(를) 물음")
    if blueprint.fixed_question and _clean(prompt) != blueprint.fixed_question:
        flags.append("고정 질문과 다름")
    return tuple(flags)
