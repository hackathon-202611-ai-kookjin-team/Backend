"""Claude 비전으로 손풀이 사진을 줄 단위 상자로 나누고 글자를 읽는다(live 모드)."""

from __future__ import annotations

import io
import logging
from typing import Any

from PIL import Image

from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient, image_block
from app.infrastructure.sources.pages.loader import ReadRegion

logger = logging.getLogger(__name__)

MAX_SIDE_PX = 1200
SYSTEM = """\
당신은 학생의 손풀이 사진을 읽는 조교입니다. 풀이를 한 단계(보통 한 줄)씩 3~8개 상자로 나누고,
상자마다 적힌 글자와 식을 그대로 옮깁니다(고치거나 채점하지 않습니다).
box는 사진 크기에 대한 0~1 비율 [x0, y0, x1, y1](왼쪽 위 원점)이고, 위에서 아래 순서로 씁니다.
출력은 JSON 스키마만.
"""
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "box": {"type": "array", "items": {"type": "number"}},
                    "text": {"type": "string"},
                },
                "required": ["box", "text"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["lines"],
    "additionalProperties": False,
}


def _shrink(png: bytes) -> bytes:
    with Image.open(io.BytesIO(png)) as image:
        if max(image.size) <= MAX_SIDE_PX:
            return png
        image.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="PNG")
        return buffer.getvalue()


class ClaudeHandwritingReader:
    """`HandwritingReader` 구현. 실패하면 None(로더가 가로 띠로 나눈다)."""

    def __init__(self, client: ClaudeJsonClient, *, model: str) -> None:
        self._client = client
        self._model = model

    async def read(self, png: bytes, page: int) -> list[ReadRegion] | None:
        try:
            data = await self._client.complete_json(
                model=self._model,
                system=SYSTEM,
                user=[
                    image_block(_shrink(png)),
                    {"type": "text", "text": f"{page}쪽 손풀이입니다."},
                ],
                schema=SCHEMA,
                max_tokens=4_000,
                effort="low",
                purpose="손풀이 상자",
            )
        except ClaudeCallError as exc:
            logger.warning("손풀이 상자 읽기 실패(%s) → 가로 띠", exc)
            return None
        regions: list[ReadRegion] = []
        for line in data.get("lines", []):
            box = line.get("box")
            if not isinstance(box, list) or len(box) != 4:
                continue
            try:
                x0, y0, x1, y1 = (float(v) for v in box)
            except (TypeError, ValueError):
                continue
            regions.append(ReadRegion(box=(x0, y0, x1, y1), text=str(line.get("text") or "")))
        return regions or None
