"""루브릭 초안(규칙 기반, 체험 모드·실패 대비).

- 교수가 루브릭 글·표를 붙여 넣으면 줄을 기준·수준 문장으로 나눈다.
  표 한 줄(`기준 | 이해함 | 부분 | 설명 못함`, 탭 구분도 됨) 또는 기준 제목 줄 + `상:`·`중:`·`하:` 줄.
- 없으면 안내문에서 "확인하고 싶은 것" 초안을 만들고, 일반 수준 문장을 붙인다.
- 출제 틀(ask·lens·focus)은 기준 문장의 낱말로 고른다.
"""

from __future__ import annotations

import re

from app.domain.rubric import (
    MAX_CRITERIA,
    TEXT_MAX_CHARS,
    TITLE_MAX_CHARS,
    Blueprint,
    Criterion,
    Focus,
    Lens,
    LevelDescriptors,
)
from app.infrastructure.ai.goals import draft_goals
from app.infrastructure.ai.korean import josa

_BULLET = re.compile(r"^\s*(?:[-*•·▪◦]|\d+[.)]|[①-⑳]|[가-하][.)])\s*")
_CELL_SPLIT = re.compile(r"\s*(?:\||\t)\s*")
_LEVEL_LINE = re.compile(
    r"^\s*[\[(]?\s*(상|중|하|우수|보통|미흡|이해함|부분\s*이해|부분|설명\s*못함|[ABC])\s*[\])]?\s*[:：\-–)]\s*(.+)$"
)
_LEVEL_OF = {
    "상": "understood", "우수": "understood", "이해함": "understood", "A": "understood",
    "중": "partial", "보통": "partial", "부분": "partial", "부분이해": "partial", "B": "partial",
    "하": "not_explained", "미흡": "not_explained", "설명못함": "not_explained",
    "C": "not_explained",
}  # fmt: skip
_HEADER = re.compile(r"기준|평가\s*항목|항목|수준|척도")

_LENS_WORDS: tuple[tuple[re.Pattern[str], Lens], ...] = (
    (re.compile(r"비교|대안|다른 방법|장단점"), Lens.ALTERNATIVE),
    (re.compile(r"바꾸|바뀌|달라지|조건|만약"), Lens.WHAT_IF),
    (re.compile(r"과정|절차|방법|계산|풀이|단계|어떻게"), Lens.PROCESS),
    (re.compile(r"연결|관계|이어|영향|해석"), Lens.CONNECTION),
    (re.compile(r"근거|이유|왜|우선순위|판단|타당"), Lens.EVIDENCE),
)
_FOCUS_WORDS: tuple[tuple[re.Pattern[str], Focus], ...] = (
    (re.compile(r"코드|함수|변수|반복문|알고리즘"), Focus.CODE),
    (re.compile(r"손풀이|풀이 과정|풀이"), Focus.HANDWRITING),
    (re.compile(r"그래프|그림|도표|차트|추세"), Focus.FIGURE),
    (re.compile(r"표|사정 자료|측정값|수치|데이터|자료"), Focus.TABLE),
)
_ASK_BY_LENS: dict[Lens, str] = {
    Lens.EVIDENCE: "그렇게 판단한 근거를 묻는다",
    Lens.PROCESS: "거기에 이른 과정을 차례로 묻는다",
    Lens.WHAT_IF: "조건이 바뀌면 결론이 어떻게 달라지는지 묻는다",
    Lens.CONNECTION: "다른 부분과 어떻게 이어지는지 묻는다",
    Lens.ALTERNATIVE: "다른 방법과 비교해 왜 이것을 골랐는지 묻는다",
}
_FOCUS_PLACE: dict[Focus, str] = {
    Focus.ANY: "부분",
    Focus.TABLE: "표",
    Focus.FIGURE: "그림·그래프",
    Focus.TEXT: "문단",
    Focus.HANDWRITING: "풀이 줄",
    Focus.CODE: "코드 줄",
}


def _clip(text: str, limit: int = TEXT_MAX_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def guess_lens(text: str) -> Lens:
    for pattern, lens in _LENS_WORDS:
        if pattern.search(text):
            return lens
    return Lens.EVIDENCE


def guess_focus(text: str) -> Focus:
    for pattern, focus in _FOCUS_WORDS:
        if pattern.search(text):
            return focus
    return Focus.ANY


def _core(title: str) -> str:
    """'사정 자료를 근거로 우선순위를 설명할 수 있다' → '사정 자료를 근거로 우선순위'."""
    core = re.sub(r"자기\s*말로\s*", "", title)
    core = re.sub(r"\s*\S+\s+수\s*있다\.?$", "", core).strip()
    core = re.sub(r"(?<=\S)(?:을|를)$", "", core).strip()
    return core or title


def blueprint_for(title: str) -> Blueprint:
    lens = guess_lens(title)
    focus = guess_focus(title)
    place = _FOCUS_PLACE[focus]
    core = _core(title)
    ask = (
        f"학생 과제에서 '{core}'{josa(core, '이', '가')} 드러난 {place}{josa(place, '을', '를')} "
        f"짚어, {_ASK_BY_LENS[lens]}"
    )
    return Blueprint.of(ask=_clip(ask), lens=lens, focus=focus)


def default_levels(title: str) -> LevelDescriptors:
    core = _core(title)
    eul = josa(core, "을", "를")
    return LevelDescriptors.of(
        understood=_clip(f"{core}{eul} 자기 과제의 구체적인 내용·값과 이어 자기 말로 설명한다"),
        partial=_clip(f"{core}{eul} 말하지만 근거가 하나뿐이거나 과제 내용과의 연결이 약하다"),
        not_explained=_clip(f"일반론만 말하고 {core}{eul} 자기 과제 내용과 잇지 못한다"),
    )


def criterion_for(index: int, title: str, levels: LevelDescriptors | None = None) -> Criterion:
    title = _clip(title, TITLE_MAX_CHARS)
    found = levels if levels is not None and not levels.is_empty else default_levels(title)
    return Criterion.of(index, title, found, blueprint_for(title))


def parse_rubric(rubric_text: str) -> list[tuple[str, dict[str, str]]]:
    """붙여 넣은 루브릭 → [(기준 제목, {verdict: 문장})]. 최대 4개."""
    rows: list[tuple[str, dict[str, str]]] = []
    for raw in rubric_text.splitlines():
        line = raw.strip().strip("|").strip()
        if not line or set(line) <= set("-|: "):
            continue
        cells = [c for c in _CELL_SPLIT.split(line) if c]
        if len(cells) >= 3:
            if _HEADER.search(cells[0]) and len(cells[0]) <= 10:
                continue  # 머리글 줄
            title, *levels = cells
            rows.append(
                (
                    _BULLET.sub("", title),
                    dict(zip(("understood", "partial", "not_explained"), levels, strict=False)),
                )
            )
            continue
        level = _LEVEL_LINE.match(line)
        if level and rows:
            key = _LEVEL_OF.get(level.group(1).replace(" ", ""))
            if key:
                rows[-1][1][key] = level.group(2).strip()
                continue
        title = _BULLET.sub("", line)
        if title:
            rows.append((title, {}))
    return rows[:MAX_CRITERIA]


def draft_rubric(instructions: str, rubric_text: str | None = None) -> list[Criterion]:
    if rubric_text and rubric_text.strip():
        parsed = parse_rubric(rubric_text)
        if parsed:
            return [
                criterion_for(i, title, LevelDescriptors.of(**{k: _clip(v) for k, v in lv.items()}))
                for i, (title, lv) in enumerate(parsed)
            ]
    goals = draft_goals(instructions)[:MAX_CRITERIA]
    return [criterion_for(i, goal) for i, goal in enumerate(goals)]


class RuleBasedRubricDrafter:
    """`RubricDrafter` 구현(네트워크 없음)."""

    async def draft(self, instructions: str, rubric_text: str | None = None) -> list[Criterion]:
        return draft_rubric(instructions, rubric_text)
