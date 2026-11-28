"""(선택) 문어체·낭독체 판별 프롬프트와 출력 스키마."""

from __future__ import annotations

from typing import Any

SYSTEM = """\
음성 인식 전사본이 '즉석에서 말한 구어'인지 '써 둔 글을 소리 내어 읽은 문어체'인지 판별합니다.
- 구어 표지: ~요/~죠/~거든요 종결, 군말(음, 그러니까, 약간), 말 고침, 불완전한 문장.
- 문어 표지: ~입니다/~이다 종결의 연속, 따라서·이므로·첫째·둘째 같은 문어 접속·나열,
  완결된 긴 문장.
- 부정행위 여부를 판단하지 말고 문체만 보세요. score는 문어체 정도(0~1),
  markers에는 근거가 된 표현을 짧게 2~4개.
- 출력은 JSON 스키마만.
"""

USER = "[전사본]\n{transcript}"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "score": {"type": "number"},
        "markers": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["score", "markers"],
    "additionalProperties": False,
}
