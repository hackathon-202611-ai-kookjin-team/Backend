"""쪽 그림 그리기(PDF 한 쪽 → PNG)."""

from __future__ import annotations

import pymupdf

DEFAULT_LONG_SIDE_PX = 1600


def render_png(page: pymupdf.Page, long_side_px: int = DEFAULT_LONG_SIDE_PX) -> bytes:
    """긴 변이 `long_side_px`가 되도록 쪽을 PNG로 그린다."""
    longest = max(float(page.rect.width), float(page.rect.height), 1.0)
    zoom = long_side_px / longest
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    return bytes(pixmap.tobytes("png"))
