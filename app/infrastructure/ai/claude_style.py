"""(선택) Claude(Haiku) 문어체 판별기. 실패하면 규칙 기반 판별로 대체한다."""

from __future__ import annotations

import logging

from app.application.ports import StyleAssessment, WrittenStyleDetector
from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient
from app.infrastructure.ai.prompts import style as prompts

logger = logging.getLogger(__name__)


class ClaudeStyleDetector:
    """`WrittenStyleDetector` 구현."""

    def __init__(
        self, client: ClaudeJsonClient, *, model: str, fallback: WrittenStyleDetector
    ) -> None:
        self._client = client
        self._model = model
        self._fallback = fallback

    async def assess(self, transcript: str) -> StyleAssessment:
        try:
            data = await self._client.complete_json(
                model=self._model,
                system=prompts.SYSTEM,
                user=prompts.USER.format(transcript=transcript),
                schema=prompts.SCHEMA,
                max_tokens=400,
                effort="low",
                timeout_sec=8.0,
                purpose="문체 판별",
            )
            score = max(0.0, min(1.0, float(data["score"])))
        except (ClaudeCallError, KeyError, TypeError, ValueError) as exc:
            logger.warning("문체 판별 실패(%s) → 규칙 기반으로 대체", exc)
            return await self._fallback.assess(transcript)
        markers = tuple(f"'{m}'" for m in data.get("markers", []) if str(m).strip())[:4]
        return StyleAssessment(score=round(score, 2), markers=markers)
