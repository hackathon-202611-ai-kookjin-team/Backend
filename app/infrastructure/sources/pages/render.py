"""쪽 그림 그리기와, 글자가 없는 쪽(손풀이 사진)을 가로 띠로 나누기."""

from __future__ import annotations

import io

import pymupdf
from PIL import Image

from app.domain.submission import Box

DEFAULT_LONG_SIDE_PX = 1600
BAND_SAMPLE_WIDTH = 400
INK_THRESHOLD = 150  # 0(검정)~255(흰색): 이보다 어두우면 잉크
MIN_INK_SHARE = 0.004  # 한 줄(행) 픽셀 중 잉크 비율이 이보다 크면 "글씨가 있는 행"
MIN_BANDS = 3
MAX_BANDS = 6


def render_png(page: pymupdf.Page, long_side_px: int = DEFAULT_LONG_SIDE_PX) -> bytes:
    """긴 변이 `long_side_px`가 되도록 쪽을 PNG로 그린다."""
    longest = max(float(page.rect.width), float(page.rect.height), 1.0)
    zoom = long_side_px / longest
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    return bytes(pixmap.tobytes("png"))


BLANK_RANGE = 12  # 가장 어두운 점과 가장 밝은 점의 차이가 이보다 작으면 빈 쪽


def is_blank(png: bytes) -> bool:
    """아무것도 없는 쪽인가(한 가지 색). 흐린 연필 사진은 종이 결·그림자가 있어 여기에 걸리지 않는다."""
    with Image.open(io.BytesIO(png)) as opened:
        low, high = opened.convert("L").getextrema()
    return float(high) - float(low) < BLANK_RANGE  # type: ignore[arg-type]


def ink_bands(png: bytes, *, min_bands: int = MIN_BANDS, max_bands: int = MAX_BANDS) -> list[Box]:
    """글씨가 있는 가로 띠 3~6개(0~1 비율 상자). 손풀이 한 줄 한 줄을 대신한다.

    행마다 잉크 비율을 재서 글씨가 있는 행 묶음을 찾고, 가까운 묶음끼리 합쳐 `max_bands`개
    이하로, 모자라면 가장 높은 띠를 나눠 `min_bands`개 이상으로 맞춘다. 잉크를 못 찾으면
    쪽을 고르게 나눈다.
    """
    with Image.open(io.BytesIO(png)) as opened:
        gray = opened.convert("L")
        height = max(1, round(gray.height * BAND_SAMPLE_WIDTH / max(1, gray.width)))
        small = gray.resize((BAND_SAMPLE_WIDTH, height))
    width = small.width
    pixels = small.load()
    assert pixels is not None
    inked_rows: list[bool] = []
    columns: list[tuple[int, int]] = []
    for y in range(height):
        xs = [x for x in range(width) if _value(pixels[x, y]) < INK_THRESHOLD]
        inked_rows.append(len(xs) > width * MIN_INK_SHARE)
        columns.append((min(xs), max(xs)) if xs else (width, 0))

    runs: list[list[int]] = []  # [start, end) 행 구간
    for y, inked in enumerate(inked_rows):
        if inked and runs and y - runs[-1][1] <= 1:
            runs[-1][1] = y + 1
        elif inked:
            runs.append([y, y + 1])
    runs = [r for r in runs if r[1] - r[0] >= max(2, height // 200)]
    if not runs:
        step = 1 / min_bands
        return [
            (0.04, round(i * step, 4), 0.96, round((i + 1) * step, 4)) for i in range(min_bands)
        ]

    while len(runs) > max_bands:  # 가장 좁은 틈부터 합친다
        gaps = [runs[i + 1][0] - runs[i][1] for i in range(len(runs) - 1)]
        i = gaps.index(min(gaps))
        runs[i : i + 2] = [[runs[i][0], runs[i + 1][1]]]
    while len(runs) < min_bands:  # 가장 높은 띠를 반으로
        i = max(range(len(runs)), key=lambda k: runs[k][1] - runs[k][0])
        start, end = runs[i]
        if end - start < 4:
            break
        middle = (start + end) // 2
        runs[i : i + 1] = [[start, middle], [middle, end]]

    boxes: list[Box] = []
    pad = max(2, height // 150)
    for start, end in runs:
        spans = [columns[y] for y in range(start, end) if columns[y][0] <= columns[y][1]]
        left = min((c[0] for c in spans), default=0)
        right = max((c[1] for c in spans), default=width - 1)
        boxes.append(
            (
                round(max(0, left - pad) / width, 4),
                round(max(0, start - pad) / height, 4),
                round(min(width, right + pad + 1) / width, 4),
                round(min(height, end + pad) / height, 4),
            )
        )
    return boxes


def _value(pixel: float | tuple[int, ...]) -> float:
    return float(pixel[0]) if isinstance(pixel, tuple) else float(pixel)
