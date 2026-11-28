"""Claude로 "확인하고 싶은 것" 초안 만들기. 실패하면 규칙 기반으로."""

from __future__ import annotations

import logging
from typing import Any

from app.application.ports import GoalDrafter
from app.domain.assignment import GOAL_MAX_CHARS, MAX_GOALS, MIN_GOALS
from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient

logger = logging.getLogger(__name__)

SYSTEM = """\
당신은 대학 교수의 구술 확인 과제를 돕는 조교입니다. 교수가 학생에게 준 과제 안내문을 읽고,
학생이 과제를 정말 이해했다면 말로 설명할 수 있어야 하는 것("확인하고 싶은 것")을 2~4개 뽑습니다.
- 각 문장은 "~을 자기 말로 설명할 수 있다", "~의 근거를 댈 수 있다"처럼 학생이 할 수 있어야 하는
  일로 씁니다. 60자 이내, 한국어.
- 안내문에 실제로 요구된 내용만 씁니다. 점수·채점 기준은 쓰지 않습니다.
- 출력은 JSON 스키마만.
"""
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"goals": {"type": "array", "items": {"type": "string"}}},
    "required": ["goals"],
    "additionalProperties": False,
}


class ClaudeGoalDrafter:
    """`GoalDrafter` 구현."""

    def __init__(self, client: ClaudeJsonClient, *, model: str, fallback: GoalDrafter) -> None:
        self._client = client
        self._model = model
        self._fallback = fallback

    async def draft(self, instructions: str) -> list[str]:
        try:
            data = await self._client.complete_json(
                model=self._model,
                system=SYSTEM,
                user=f"[과제 안내문]\n{instructions}",
                schema=SCHEMA,
                max_tokens=2_000,
                effort="low",
                purpose="goal 초안",
            )
        except ClaudeCallError as exc:
            logger.warning("goal 초안 실패(%s) → 규칙 기반", exc)
            return await self._fallback.draft(instructions)
        goals = [
            " ".join(str(g).split())[:GOAL_MAX_CHARS]
            for g in data.get("goals", [])
            if str(g).strip()
        ]
        goals = list(dict.fromkeys(goals))[:MAX_GOALS]
        if len(goals) < MIN_GOALS:
            return await self._fallback.draft(instructions)
        return goals
