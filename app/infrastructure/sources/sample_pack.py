"""시연 과제 꾸러미(sample_data/<폴더>) 읽기: blocks.json(상자)과 demo.json(과제 안내·시연 대본).

형식은 design/범용_플랫폼_계약.md C절을 따른다. 파일이 계약과 다르면 `SamplePackError`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.application.ports import AssignmentTemplate
from app.domain.assessment import Verdict
from app.domain.demo_script import (
    DemoProfile,
    ProfileScript,
    QuestionScript,
    ScriptedTurn,
    ScriptVariant,
)
from app.domain.errors import InvalidAssignmentError
from app.domain.question import Concept, InterjectionDraft, Lens
from app.domain.rubric import criterion_from_mapping
from app.domain.submission import BlockKind
from app.infrastructure.sources.pages.loader import ProvidedBlock, ProvidedPage


class SamplePackError(ValueError):
    """시연 과제 파일이 계약 형식과 다르다."""


@dataclass(frozen=True, slots=True)
class BlockFinder:
    """`page` 쪽 블록 중 `find` 글자를 포함하는 첫 블록(`kind`가 있으면 그 종류만)."""

    page: int
    find: str
    kind: BlockKind | None = None


@dataclass(frozen=True, slots=True)
class ScriptedTap:
    prompt: str
    target: BlockFinder


@dataclass(frozen=True, slots=True)
class ScriptedQuestion:
    goal_index: int | None
    lens: Lens | None
    topic: str
    anchor: BlockFinder
    prompt: str
    intent: str
    concepts: tuple[Concept, ...]
    interjections: tuple[InterjectionDraft, ...]
    tap: ScriptedTap | None
    script: QuestionScript
    evidence: tuple[str, ...] = ()  # 짚은 상자에서 그대로 옮긴 근거 인용(질문이 기대는 원문)


@dataclass(frozen=True, slots=True)
class DemoPack:
    id: str
    major: str | None
    title: str
    description: str
    assignment: AssignmentTemplate | None
    questions: tuple[ScriptedQuestion, ...]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SamplePackError(f"{path}: JSON을 읽지 못했습니다 ({exc})") from exc
    if not isinstance(data, dict):
        raise SamplePackError(f"{path}: 최상위가 객체가 아닙니다")
    return data


def parse_blocks(path: Path) -> tuple[ProvidedPage, ...]:
    data = _read_json(path)
    pages: list[ProvidedPage] = []
    try:
        for raw in data["pages"]:
            blocks = tuple(
                ProvidedBlock(
                    block=int(b["block"]),
                    kind=BlockKind(str(b["kind"])),
                    box=(
                        float(b["box"][0]),
                        float(b["box"][1]),
                        float(b["box"][2]),
                        float(b["box"][3]),
                    ),
                    text=str(b.get("text") or ""),
                    label=str(b["label"]) if b.get("label") else None,
                )
                for b in raw["blocks"]
            )
            pages.append(
                ProvidedPage(
                    page=int(raw["page"]),
                    blocks=blocks,
                    width=float(raw["width"]) if raw.get("width") else None,
                    height=float(raw["height"]) if raw.get("height") else None,
                )
            )
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        raise SamplePackError(f"{path}: blocks.json 형식 오류 ({exc!r})") from exc
    return tuple(pages)


def _finder(raw: dict[str, Any]) -> BlockFinder:
    kind = raw.get("kind")
    return BlockFinder(
        page=int(raw["page"]),
        find=str(raw["find"]),
        kind=BlockKind(str(kind)) if kind else None,
    )


def _turns(raw: list[dict[str, Any]]) -> tuple[ScriptedTurn, ...]:
    turns = tuple(
        ScriptedTurn(
            answer=str(t["answer"]),
            follow_up=str(t["follow_up"]) if t.get("follow_up") else None,
        )
        for t in raw
    )
    if not turns or turns[0].follow_up is not None:
        raise SamplePackError("turns[0]은 본 답(answer만)이어야 합니다")
    if any(t.follow_up is None for t in turns[1:]):
        raise SamplePackError("turns[1:]에는 follow_up이 있어야 합니다")
    return turns


def _goal_offset(questions: list[dict[str, Any]], goal_count: int) -> int:
    """goal 번호가 0부터인지 1부터인지 판정한다(계약 예시가 모호해 둘 다 받는다)."""
    values = [int(q["goal"]) for q in questions if q.get("goal") is not None]
    if values and 0 not in values and max(values) == goal_count:
        return 1
    return 0


def parse_demo(path: Path) -> DemoPack:
    data = _read_json(path)
    try:
        assignment_raw = data.get("assignment")
        assignment = (
            AssignmentTemplate(
                course=str(assignment_raw["course"]),
                title=str(assignment_raw["title"]),
                instructions=str(assignment_raw["instructions"]),
                goals=tuple(str(g) for g in assignment_raw["goals"]),
                criteria=tuple(
                    criterion_from_mapping(i, c)
                    for i, c in enumerate(assignment_raw.get("criteria") or [])
                ),
            )
            if isinstance(assignment_raw, dict)
            else None
        )
        goal_count = len(assignment.goals) if assignment else 0
        raw_questions: list[dict[str, Any]] = list(data.get("questions", []))
        offset = _goal_offset(raw_questions, goal_count)
        questions: list[ScriptedQuestion] = []
        for q in raw_questions:
            goal = q.get("goal")
            goal_index = int(goal) - offset if goal is not None else None
            if goal_index is not None and goal_count and not 0 <= goal_index < goal_count:
                raise SamplePackError(f"goal {goal}이(가) goals 범위를 벗어납니다")
            tap_raw = q.get("tap")
            profiles = tuple(
                (
                    DemoProfile(name),
                    ProfileScript(
                        verdict=Verdict(str(p["verdict"])),
                        summary=str(p.get("summary") or ""),
                        turns=_turns(list(p["turns"])),
                        variants=tuple(
                            ScriptVariant(summary=str(v["summary"]), turns=_turns(list(v["turns"])))
                            for v in p.get("variants") or []
                        ),
                    ),
                )
                for name, p in dict(q["profiles"]).items()
            )
            questions.append(
                ScriptedQuestion(
                    goal_index=goal_index,
                    lens=Lens(str(q["lens"])) if q.get("lens") else None,
                    topic=str(q["topic"]),
                    anchor=_finder(dict(q["anchor"])),
                    prompt=str(q["prompt"]),
                    intent=str(q.get("intent") or ""),
                    concepts=tuple(
                        Concept(
                            label=str(c["label"]),
                            keywords=tuple(str(k) for k in c.get("keywords", []) if k),
                        )
                        for c in q.get("concepts", [])
                    ),
                    interjections=tuple(
                        InterjectionDraft(
                            trigger_terms=tuple(str(t) for t in i["terms"] if t),
                            prompt=str(i["prompt"]),
                        )
                        for i in q.get("interjections", [])
                    ),
                    tap=ScriptedTap(
                        prompt=str(tap_raw["prompt"]), target=_finder(dict(tap_raw["target"]))
                    )
                    if isinstance(tap_raw, dict)
                    else None,
                    script=QuestionScript(profiles=profiles),
                    evidence=tuple(str(e) for e in q.get("evidence") or [] if str(e).strip()),
                )
            )
        return DemoPack(
            id=str(data["id"]),
            major=str(data["major"]) if data.get("major") else None,
            title=str(data["title"]),
            description=str(data.get("description") or ""),
            assignment=assignment,
            questions=tuple(questions),
        )
    except SamplePackError:
        raise
    except (KeyError, TypeError, ValueError, InvalidAssignmentError) as exc:
        raise SamplePackError(f"{path}: demo.json 형식 오류 ({exc!r})") from exc
