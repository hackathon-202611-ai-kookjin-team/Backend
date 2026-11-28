"""문서 쪽 위 상자(블록)의 종류·위치와, 글에 위치 번호가 들어 있는지 보는 검사."""

from __future__ import annotations

import re
from enum import StrEnum


class BlockKind(StrEnum):
    """쪽 위 상자의 종류."""

    TEXT = "text"
    TABLE = "table"
    FIGURE = "figure"
    HANDWRITING = "handwriting"


Box = tuple[float, float, float, float]
"""[x0, y0, x1, y1] — 쪽 크기에 대한 0~1 비율, 왼쪽 위가 원점."""


_ANY_POSITION = re.compile(
    r"\d+\s*(?:쪽|페이지)|\d+\s*번\s*슬라이드|\d+\s*번째\s*(?:문단|줄)|\d+\s*문단|"
    r"(?:첫|둘|셋|넷|다섯|여섯|일곱|여덟|아홉|열)째\s*문단"
)


def has_position_number(text: str) -> bool:
    """글에 쪽·문단·슬라이드·줄 번호 같은 위치 표기가 들어 있나(코드의 "19행"은 해당 없음)."""
    return _ANY_POSITION.search(text) is not None
