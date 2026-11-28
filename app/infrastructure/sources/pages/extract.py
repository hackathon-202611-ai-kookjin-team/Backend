"""PDF 한 쪽에서 상자(블록)를 뽑는다: 글 문단, 표, 그림.

- 글: PyMuPDF 글 블록을 문단으로 묶는다(줄 간격이 좁고 왼쪽이 맞으면 한 문단).
- 표: `page.find_tables()`(2행·2열 이상)
- 그림: 끼워 넣은 그림 + 벡터 그림 묶음(`cluster_drawings`) — 표 테두리·밑줄은 뺀다.
- 머리말·꼬리말·쪽 번호 같은 잡음은 버리고, 표·그림 안에 든 글 블록은 그 상자에 흡수해
  상자끼리 겹치지 않게 한다.
- 이름표는 한국어로: "1쪽 표 1", "2쪽 셋째 문단", "1쪽 그림 1", 가로 쪽은 "3번 슬라이드 …".

글자가 거의 없는 쪽(사진·스캔)은 여기서 상자를 만들지 않고 `PageLayout.text_poor`로 알린다.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass, field
from statistics import median
from typing import Any

import pymupdf

from app.domain.submission import BlockKind, Box

Rect = tuple[float, float, float, float]

TEXT_POOR_CHARS = 30
MIN_TABLE_AREA = 0.01
MIN_FIGURE_AREA = 0.015
MIN_FIGURE_SIDE = 0.04
MARGIN_BAND = 0.06
ABSORB_SHARE = 0.5
CAPTION_GAP = 0.05
_PAGE_NUMBER = re.compile(r"^[\s\-–—(]*\d+[\s\-–—)]*(/\s*\d+)?\s*(쪽|페이지|page)?\s*$", re.I)
_CAPTION = re.compile(r"^\s*(그림|도표|사진|figure|fig\.?|chart|graph|그래프)\s*\d*", re.I)
_HEADING_NUMBER = re.compile(r"^\s*(\d+|[IVX]+|[가-하])[.)]\s+\S")
_CAPTION_NUMBER = re.compile(r"^\s*(?:표|그림|table|figure|fig\.?)\s*(\d+)", re.I)
_TABLE_CAPTION = re.compile(r"^\s*(표|table)\s*\d+", re.I)
_ORDINALS = (
    "첫째",
    "둘째",
    "셋째",
    "넷째",
    "다섯째",
    "여섯째",
    "일곱째",
    "여덟째",
    "아홉째",
    "열째",
)


@dataclass(slots=True)
class RawBlock:
    kind: BlockKind
    rect: Rect
    text: str
    font_size: float = 0.0
    heading: bool = False
    bold: bool = False


@dataclass(slots=True)
class PageLayout:
    width: float
    height: float
    blocks: list[RawBlock] = field(default_factory=list)
    text_poor: bool = False


def clean_text(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s+([,.!?:;)\]%])", r"\1", text)


def _area(r: Rect) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _intersection(a: Rect, b: Rect) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def _union(a: Rect, b: Rect) -> Rect:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _share_inside(inner: Rect, outer: Rect) -> float:
    area = _area(inner)
    return _intersection(inner, outer) / area if area else 0.0


def _rect(value: Any) -> Rect:
    x0, y0, x1, y1 = (float(v) for v in tuple(value)[:4])
    return (x0, y0, x1, y1)


def _clip(r: Rect, width: float, height: float) -> Rect:
    return (max(0.0, r[0]), max(0.0, r[1]), min(width, r[2]), min(height, r[3]))


def to_box(r: Rect, width: float, height: float) -> Box:
    x0, y0, x1, y1 = _clip(r, width, height)
    return (
        round(x0 / width, 4),
        round(y0 / height, 4),
        round(x1 / width, 4),
        round(y1 / height, 4),
    )


# ── 글 ────────────────────────────────────────────────────────────────────


def _text_blocks(page: pymupdf.Page) -> list[RawBlock]:
    data: dict[str, Any] = page.get_text("dict")
    blocks: list[RawBlock] = []
    for raw in data.get("blocks", []):
        if raw.get("type") != 0:
            continue
        lines = [
            "".join(span.get("text", "") for span in line.get("spans", []))
            for line in raw.get("lines", [])
        ]
        text = clean_text(" ".join(lines))
        if not text:
            continue
        spans = [span for line in raw.get("lines", []) for span in line.get("spans", [])]
        sizes = [float(span.get("size", 0)) for span in spans]
        bold = all(
            int(span.get("flags", 0)) & 16 or "bold" in str(span.get("font", "")).lower()
            for span in spans
            if str(span.get("text", "")).strip()
        )
        blocks.append(
            RawBlock(
                BlockKind.TEXT, _rect(raw["bbox"]), text, max(sizes) if sizes else 0.0, bold=bold
            )
        )
    return blocks


def _is_noise(block: RawBlock, width: float, height: float) -> bool:
    y0, y1 = block.rect[1], block.rect[3]
    in_margin = y1 < height * MARGIN_BAND or y0 > height * (1 - MARGIN_BAND)
    if _PAGE_NUMBER.match(block.text):
        return True
    if in_margin and len(block.text) < 60:
        return True
    return _area(block.rect) < width * height * 0.001 and len(block.text) < 3


def _merge_paragraphs(blocks: list[RawBlock], width: float) -> list[RawBlock]:
    """줄마다 따로 나온 블록을 문단으로 묶는다."""
    ordered = sorted(blocks, key=lambda b: (b.rect[1], b.rect[0]))
    merged: list[RawBlock] = []
    for block in ordered:
        if merged:
            last = merged[-1]
            size = max(last.font_size, block.font_size, 1.0)
            gap = block.rect[1] - last.rect[3]
            aligned = abs(block.rect[0] - last.rect[0]) < width * 0.03
            same_size = abs(last.font_size - block.font_size) <= size * 0.12
            joinable = not last.heading and not block.heading
            if aligned and same_size and joinable and -size * 0.3 < gap < size * 0.75:
                last.rect = _union(last.rect, block.rect)
                last.text = clean_text(f"{last.text} {block.text}")
                continue
        merged.append(block)
    return merged


def _mark_headings(blocks: list[RawBlock]) -> None:
    sizes = [b.font_size for b in blocks if b.font_size > 0 and len(b.text) >= 40]
    body = median(sizes) if sizes else median([b.font_size for b in blocks] or [0.0])
    for block in blocks:
        bigger = body > 0 and block.font_size >= body * 1.15
        numbered = bool(_HEADING_NUMBER.match(block.text))
        block.heading = len(block.text) <= 60 and (
            bigger or (block.bold and len(block.text) <= 40) or (numbered and len(block.text) <= 30)
        )


# ── 표·그림 ──────────────────────────────────────────────────────────────


def _tables(page: pymupdf.Page, width: float, height: float) -> list[RawBlock]:
    try:
        found = page.find_tables()
    except Exception:  # 표 감지 실패는 표 없음으로 본다
        return []
    tables: list[RawBlock] = []
    for table in getattr(found, "tables", []):
        if table.row_count < 2 or table.col_count < 2:
            continue
        rect = _clip(_rect(table.bbox), width, height)
        if _area(rect) < width * height * MIN_TABLE_AREA:
            continue
        rows = [" | ".join(cell for cell in row if cell) for row in _table_cells(page, table)]
        tables.append(RawBlock(BlockKind.TABLE, rect, "\n".join(r for r in rows if r)))
    return tables


def _table_cells(page: pymupdf.Page, table: Any) -> list[list[str]]:
    """표의 칸 글자를 칸 상자마다 쪽에서 다시 읽는다.

    `table.extract()`는 글자 조각을 다시 조립하면서 소수점·띄어쓰기·아래첨자를 잃는다
    ("38.4℃" → "384℃", "SpO2 91%" → "SpO 91%"). 질문·근거 인용이 표의 숫자에 기대므로
    칸 상자로 잘라 읽은 글(`get_text(clip=칸)`)을 원문으로 삼는다. 칸 상자를 못 얻으면 extract()로.
    """
    try:
        return [
            [
                clean_text(page.get_text("text", clip=pymupdf.Rect(cell))) if cell else ""
                for cell in row.cells
            ]
            for row in table.rows
        ]
    except Exception:  # 칸 상자가 없는 표(구버전·병합 칸 이상)는 조립된 글이라도 쓴다
        return [
            [clean_text(str(cell)) if cell is not None else "" for cell in row]
            for row in table.extract()
        ]


def _figure_rects(
    page: pymupdf.Page, width: float, height: float, tables: list[RawBlock]
) -> list[Rect]:
    candidates: list[Rect] = [_rect(info["bbox"]) for info in page.get_image_info()]
    cluster = getattr(page, "cluster_drawings", None)
    if callable(cluster):
        with contextlib.suppress(Exception):  # 벡터 그림 묶기 실패는 그림 없음으로 본다
            candidates += [_rect(r) for r in cluster()]
    rects: list[Rect] = []
    for raw in candidates:
        r = _clip(raw, width, height)
        w, h = r[2] - r[0], r[3] - r[1]
        if w < width * MIN_FIGURE_SIDE or h < height * MIN_FIGURE_SIDE:
            continue  # 밑줄·구분선
        if _area(r) < width * height * MIN_FIGURE_AREA:
            continue
        if any(
            _share_inside(r, t.rect) > ABSORB_SHARE or _share_inside(t.rect, r) > 0.8
            for t in tables
        ):
            continue  # 표 테두리
        rects.append(r)
    # 겹치는 그림은 하나로
    merged: list[Rect] = []
    for r in sorted(rects, key=_area, reverse=True):
        for i, kept in enumerate(merged):
            if _intersection(r, kept) > 0:
                merged[i] = _union(kept, r)
                break
        else:
            merged.append(r)
    return merged


TABLE_TEXT_SHARE = 0.2
TABLE_MIN_CELLS = 4


def _straight_only_regions(page: pymupdf.Page, figures: list[RawBlock]) -> set[int]:
    """곡선·사선 없이 가로·세로 선과 사각형만으로 그린 그림 묶음(표 테두리일 가능성)."""
    if not figures:
        return set()
    try:
        drawings = page.get_drawings()
    except Exception:  # 그림 정보를 못 읽으면 표로 바꾸지 않는다
        return set()
    bent: set[int] = set()
    for d in drawings:
        r = _rect(d.get("rect"))
        for f in figures:
            if _share_inside(r, f.rect) < 0.9:
                continue
            for item in d.get("items", []):
                op = item[0]
                if op in ("c", "qu"):
                    bent.add(id(f))
                elif op == "l":
                    a, b = item[1], item[2]
                    if abs(a.x - b.x) > 0.5 and abs(a.y - b.y) > 0.5:
                        bent.add(id(f))
    return {id(f) for f in figures} - bent


def _looks_like_grid(rect: Rect, inner: list[RawBlock]) -> bool:
    if len(inner) < TABLE_MIN_CELLS:
        return False
    share = sum(_area(b.rect) for b in inner) / max(_area(rect), 1.0)
    rows = {round(b.rect[1] / 4) for b in inner}
    cols = {round(b.rect[0] / 8) for b in inner}
    return share >= TABLE_TEXT_SHARE and len(rows) >= 2 and len(cols) >= 2


def _rows(inner: list[RawBlock]) -> list[list[RawBlock]]:
    rows: list[list[RawBlock]] = []
    for b in sorted(inner, key=lambda x: (x.rect[1], x.rect[0])):
        if rows and abs(rows[-1][0].rect[1] - b.rect[1]) < 4:
            rows[-1].append(b)
        else:
            rows.append([b])
    return [sorted(r, key=lambda x: x.rect[0]) for r in rows]


# ── 쪽 전체 ──────────────────────────────────────────────────────────────


def analyze_page(page: pymupdf.Page) -> PageLayout:
    width, height = float(page.rect.width), float(page.rect.height)
    layout = PageLayout(width=width, height=height)
    texts = [b for b in _text_blocks(page) if not _is_noise(b, width, height)]
    if sum(len(b.text) for b in texts) < TEXT_POOR_CHARS:
        layout.text_poor = True
        return layout

    tables = _tables(page, width, height)
    figures = [
        RawBlock(BlockKind.FIGURE, r, "") for r in _figure_rects(page, width, height, tables)
    ]
    regions = [*tables, *figures]

    kept: list[RawBlock] = []
    absorbed: dict[int, list[RawBlock]] = {}
    for block in texts:
        owner = next((r for r in regions if _share_inside(block.rect, r.rect) > ABSORB_SHARE), None)
        if owner is None:
            kept.append(block)
        elif owner.kind is BlockKind.FIGURE:
            owner.text = clean_text(f"{owner.text} {block.text}")  # 그래프 축 글자 등
            absorbed.setdefault(id(owner), []).append(block)
    texts = kept
    # 테두리가 얇아 find_tables가 놓친 표: 직선만으로 된 묶음 안에 글자가 칸마다 빽빽하면 표로 본다.
    lines = _straight_only_regions(page, [f for f in figures if absorbed.get(id(f))])
    for figure in figures:
        inner = absorbed.get(id(figure), [])
        if id(figure) in lines and _looks_like_grid(figure.rect, inner):
            figure.kind = BlockKind.TABLE
            figure.text = "\n".join(
                " | ".join(clean_text(b.text) for b in row) for row in _rows(inner)
            )
    _attach_captions(texts, regions, height)
    _mark_headings(texts)
    texts = _merge_paragraphs(texts, width)
    layout.blocks = sorted(
        [*regions, *texts], key=lambda b: (round(b.rect[1] / height, 2), b.rect[0])
    )
    return layout


def _attach_captions(texts: list[RawBlock], regions: list[RawBlock], height: float) -> None:
    """그림 바로 아래·위의 "그림 1. …", 표 바로 위의 "표 1. …"을 그 상자의 캡션으로 붙인다."""
    for region in regions:
        pattern = _CAPTION if region.kind is BlockKind.FIGURE else _TABLE_CAPTION
        for block in list(texts):
            near_below = 0 <= block.rect[1] - region.rect[3] < height * CAPTION_GAP
            near_above = 0 <= region.rect[1] - block.rect[3] < height * CAPTION_GAP
            if (near_below or near_above) and pattern.match(block.text) and len(block.text) < 120:
                region.rect = _union(region.rect, block.rect)
                if region.kind is BlockKind.TABLE:
                    region.text = f"{block.text}\n{region.text}".strip()
                else:
                    region.text = block.text  # 그림 안 글자보다 캡션이 그림을 더 잘 설명한다
                texts.remove(block)
                break


# ── 이름표 ───────────────────────────────────────────────────────────────


def ordinal(n: int) -> str:
    return _ORDINALS[n - 1] if 1 <= n <= len(_ORDINALS) else f"{n}번째"


def page_prefix(page: int, landscape: bool) -> str:
    return f"{page}번 슬라이드" if landscape else f"{page}쪽"


def label_blocks(
    blocks: list[RawBlock],
    page: int,
    landscape: bool,
    counters: dict[BlockKind, int] | None = None,
) -> list[str]:
    """블록마다 사람이 읽는 위치 이름표.

    표·그림 번호는 캡션("표 3.")에 번호가 있으면 그것을, 없으면 문서 전체에서 센 번호를 쓴다
    (`counters`를 쪽마다 넘겨 이어 센다).
    """
    prefix = page_prefix(page, landscape)
    counters = counters if counters is not None else {}
    paragraphs = 0
    labels: list[str] = []
    titled = page != 1  # 문서 제목은 1쪽 첫 제목뿐, 나머지는 소제목
    for block in blocks:
        if block.kind in (BlockKind.TABLE, BlockKind.FIGURE):
            counters[block.kind] = counters.get(block.kind, 0) + 1
            name = "표" if block.kind is BlockKind.TABLE else "그림"
            numbered = _CAPTION_NUMBER.match(block.text)
            number = int(numbered.group(1)) if numbered else counters[block.kind]
            counters[block.kind] = max(counters[block.kind], number)
            labels.append(f"{prefix} {name} {number}")
        elif block.heading:
            labels.append(
                f"{prefix} {'소제목' if titled else '제목'}"
                + (f" '{_short(block.text)}'" if titled else "")
            )
            titled = True
        else:
            paragraphs += 1
            labels.append(f"{prefix} {ordinal(paragraphs)} 문단")
    return labels


def _short(text: str, width: int = 12) -> str:
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"
