"""Claude로 루브릭 초안(기준·수준 문장·출제 틀) 만들기. 실패하면 규칙 기반으로."""

from __future__ import annotations

import logging
from typing import Any

from app.application.ports import RubricDrafter
from app.domain.errors import InvalidAssignmentError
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
from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient

logger = logging.getLogger(__name__)

SYSTEM = """\
당신은 대학 교수의 구술 확인 과제를 돕는 조교입니다. 학생은 과제를 낸 뒤, AI가 그 과제의 한 곳을
짚어 묻는 질문에 말로 답합니다. 교수가 무엇을 어떤 각도로 물을지 정할 수 있도록 루브릭 초안을 씁니다.

- 기준(criteria)은 1~4개. 기준 하나가 질문 하나가 됩니다.
- [교수 루브릭]이 있으면 그 표·글을 기준과 수준으로 나누세요. 교수의 문장을 되도록 그대로 쓰고
  새 기준을 지어내지 마세요. 없으면 [과제 안내문]에서 학생이 말로 설명할 수 있어야 하는 것을 고르세요.
- title: "~을 설명할 수 있다"처럼 학생이 할 수 있어야 하는 일, 60자 이내.
- levels: understood(이해함)·partial(부분 이해)·not_explained(설명 못함)을 가르는, 관찰 가능한
  한 문장씩. 예: "사정 자료 두 개 이상을 진단과 연결해 우선순위 이유를 말한다".
  점수·배점은 쓰지 않습니다.
- blueprint: 이 기준을 확인하려면 학생 과제의 어디를 짚어 무엇을 물을지.
  - ask: 한 문장. 예: "학생이 1순위로 둔 진단을 짚어, 그 순위를 정한 근거가 된 사정 자료를 묻는다"
  - lens: 근거·과정·바꿔 보기·연결·대안 중 하나
  - focus: any·table·figure·text·handwriting·code 중 하나(학생 과제에서 짚을 곳의 종류)
  - avoid: 이 기준과 상관없어 묻지 않을 것(없으면 빈 문자열)
- 출력은 JSON 스키마만.
"""

_LENSES = [lens.value for lens in Lens]
_FOCUSES = [focus.value for focus in Focus]

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "levels": {
                        "type": "object",
                        "properties": {
                            "understood": {"type": "string"},
                            "partial": {"type": "string"},
                            "not_explained": {"type": "string"},
                        },
                        "required": ["understood", "partial", "not_explained"],
                        "additionalProperties": False,
                    },
                    "blueprint": {
                        "type": "object",
                        "properties": {
                            "ask": {"type": "string"},
                            "lens": {"type": "string", "enum": _LENSES},
                            "focus": {"type": "string", "enum": _FOCUSES},
                            "avoid": {"type": "string"},
                        },
                        "required": ["ask", "lens", "focus", "avoid"],
                        "additionalProperties": False,
                    },
                },
                "required": ["title", "levels", "blueprint"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["criteria"],
    "additionalProperties": False,
}


def _text(value: object, limit: int = TEXT_MAX_CHARS) -> str:
    return " ".join(str(value or "").split())[:limit]


def parse_criteria(data: dict[str, Any]) -> list[Criterion]:
    criteria: list[Criterion] = []
    for raw in data.get("criteria", [])[:MAX_CRITERIA]:
        if not isinstance(raw, dict):
            continue
        levels = raw.get("levels") if isinstance(raw.get("levels"), dict) else {}
        bp = raw.get("blueprint") if isinstance(raw.get("blueprint"), dict) else {}
        assert isinstance(levels, dict) and isinstance(bp, dict)
        lens = bp.get("lens")
        focus = bp.get("focus")
        try:
            criteria.append(
                Criterion.of(
                    len(criteria),
                    _text(raw.get("title"), TITLE_MAX_CHARS),
                    LevelDescriptors.of(
                        understood=_text(levels.get("understood")),
                        partial=_text(levels.get("partial")),
                        not_explained=_text(levels.get("not_explained")),
                    ),
                    Blueprint.of(
                        ask=_text(bp.get("ask")),
                        lens=Lens(lens) if lens in _LENSES else None,
                        focus=Focus(focus) if focus in _FOCUSES else Focus.ANY,
                        avoid=_text(bp.get("avoid")),
                    ),
                )
            )
        except InvalidAssignmentError:
            continue
    return criteria


class ClaudeRubricDrafter:
    """`RubricDrafter` 구현."""

    def __init__(self, client: ClaudeJsonClient, *, model: str, fallback: RubricDrafter) -> None:
        self._client = client
        self._model = model
        self._fallback = fallback

    async def draft(self, instructions: str, rubric_text: str | None = None) -> list[Criterion]:
        user = f"[과제 안내문]\n{instructions or '(없음)'}"
        if rubric_text:
            user += f"\n\n[교수 루브릭]\n{rubric_text}"
        try:
            data = await self._client.complete_json(
                model=self._model,
                system=SYSTEM,
                user=user,
                schema=SCHEMA,
                max_tokens=4_000,
                effort="low",
                purpose="루브릭 초안",
            )
        except ClaudeCallError as exc:
            logger.warning("루브릭 초안 실패(%s) → 규칙 기반", exc)
            return await self._fallback.draft(instructions, rubric_text)
        criteria = parse_criteria(data)
        if not criteria:
            return await self._fallback.draft(instructions, rubric_text)
        return criteria
