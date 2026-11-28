"""쪽 제출물 로더: 올린 파일 → PDF → 쪽 그림(보관소) + 상자 → `Submission(material=PAGES)`.

쪽 그림은 원본 PDF 내용의 해시 + 쪽 번호를 키로 보관소에 둔다. 같은 파일을 낸 학생들(시연의
반 전체 시드)은 그림을 나눠 쓰고, 다시 그리지도 않는다.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import dataclass
from pathlib import PurePath
from typing import Protocol

import pymupdf

from app.application.errors import EmptySourceError, InvalidSourceError
from app.application.ports import PageImageStore
from app.application.sources import FileSource
from app.domain.errors import AnchorNotFoundError
from app.domain.submission import (
    BlockKind,
    Box,
    MaterialKind,
    Page,
    PageBlock,
    SourceKind,
    SourceRef,
    Submission,
    normalize_box,
)
from app.infrastructure.sources.pages.convert import OfficeConverter, to_pdf
from app.infrastructure.sources.pages.extract import (
    PageLayout,
    analyze_page,
    label_blocks,
    page_prefix,
    to_box,
)
from app.infrastructure.sources.pages.render import (
    DEFAULT_LONG_SIDE_PX,
    ink_bands,
    is_blank,
    render_png,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_PAGES = 30


@dataclass(frozen=True, slots=True)
class ReadRegion:
    """비전 모델이 읽어 낸 손풀이 한 줄(상자와 글자)."""

    box: Box
    text: str


class HandwritingReader(Protocol):
    """글자가 거의 없는 쪽(사진·스캔)의 그림을 보고 풀이 줄 상자를 정한다(live 모드)."""

    async def read(self, png: bytes, page: int) -> list[ReadRegion] | None: ...


@dataclass(frozen=True, slots=True)
class ProvidedBlock:
    """blocks.json처럼 미리 정해 둔 상자(시연 과제)."""

    block: int
    kind: BlockKind
    box: Box
    text: str
    label: str | None = None


@dataclass(frozen=True, slots=True)
class ProvidedPage:
    page: int
    blocks: tuple[ProvidedBlock, ...]
    width: float | None = None
    height: float | None = None


@dataclass(slots=True)
class _RenderedPage:
    page: int
    width: float
    height: float
    image_key: str
    layout: PageLayout
    png: bytes | None  # 글자 없는 쪽만 들고 있는다(띠 나누기·비전 모델용)


def content_key(pdf: bytes) -> str:
    return hashlib.sha256(pdf).hexdigest()[:24]


class PageDocumentReader:
    """PDF 바이트 → 쪽 목록. 로더와 샘플 라이브러리가 같이 쓴다."""

    def __init__(
        self,
        images: PageImageStore,
        *,
        long_side_px: int = DEFAULT_LONG_SIDE_PX,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> None:
        self._images = images
        self._long_side = long_side_px
        self._max_pages = max_pages

    def _render(self, pdf: bytes, *, analyze: bool) -> tuple[str | None, list[_RenderedPage]]:
        key = content_key(pdf)
        try:
            doc = pymupdf.open(stream=pdf, filetype="pdf")
        except (RuntimeError, ValueError) as exc:
            raise InvalidSourceError("손상된 PDF 파일입니다") from exc
        try:
            if doc.needs_pass:
                raise InvalidSourceError("암호가 걸린 PDF는 읽을 수 없습니다")
            if doc.page_count == 0:
                raise EmptySourceError("쪽이 없는 PDF입니다")
            if doc.page_count > self._max_pages:
                logger.info("PDF 쪽 수 %d → 앞 %d쪽만 사용", doc.page_count, self._max_pages)
            pages: list[_RenderedPage] = []
            for index in range(min(doc.page_count, self._max_pages)):
                page = doc[index]
                image_key = f"{key}-{index + 1}"
                png: bytes | None = None
                if not self._images.has(image_key):
                    png = render_png(page, self._long_side)
                    self._images.put(image_key, png)
                layout = (
                    analyze_page(page)
                    if analyze
                    else PageLayout(width=float(page.rect.width), height=float(page.rect.height))
                )
                if analyze and layout.text_poor and png is None:
                    png = self._images.get(image_key)
                pages.append(
                    _RenderedPage(
                        page=index + 1,
                        width=layout.width,
                        height=layout.height,
                        image_key=image_key,
                        layout=layout,
                        png=png if layout.text_poor else None,
                    )
                )
            metadata = doc.metadata or {}
            title = str(metadata.get("title") or "").strip() or None
            return title, pages
        finally:
            doc.close()

    async def read(
        self, pdf: bytes, *, handwriting: HandwritingReader | None = None
    ) -> tuple[str | None, tuple[Page, ...]]:
        """상자를 직접 뽑는다. 글자 없는 쪽은 `handwriting`(있으면) 또는 가로 띠로 나눈다."""
        title, rendered = await asyncio.to_thread(self._render, pdf, analyze=True)
        single = len(rendered) == 1
        counters: dict[BlockKind, int] = {}
        sheets: list[Page] = []
        for item in rendered:
            if item.layout.text_poor:
                blocks = await self._handwriting_blocks(item, single, handwriting)
            else:
                landscape = item.width > item.height
                labels = label_blocks(item.layout.blocks, item.page, landscape, counters)
                blocks = tuple(
                    PageBlock(
                        page=item.page,
                        block=n,
                        kind=raw.kind,
                        box=to_box(raw.rect, item.width, item.height),
                        text=raw.text,
                        label=label,
                    )
                    for n, (raw, label) in enumerate(
                        zip(item.layout.blocks, labels, strict=True), start=1
                    )
                )
            sheets.append(
                Page(item.page, round(item.width, 1), round(item.height, 1), blocks, item.image_key)
            )
        if not any(sheet.blocks for sheet in sheets):
            raise EmptySourceError(
                "제출물에서 글이나 풀이를 찾지 못했어요. 내용이 보이는 파일로 다시 올려 주세요."
            )
        heading = next(
            (b.text for b in sheets[0].blocks if b.label.endswith("제목") and b.text), None
        )
        return title or heading, tuple(sheets)

    async def _handwriting_blocks(
        self, item: _RenderedPage, single: bool, reader: HandwritingReader | None
    ) -> tuple[PageBlock, ...]:
        assert item.png is not None
        regions: list[ReadRegion] | None = None
        if reader is not None:
            regions = await reader.read(item.png, item.page)
        if not regions:
            if await asyncio.to_thread(is_blank, item.png):
                return ()  # 빈 쪽에는 물을 것이 없다(고르게 나눈 띠를 만들지 않는다)
            boxes = await asyncio.to_thread(ink_bands, item.png)
            regions = [ReadRegion(box=b, text="") for b in boxes]
        prefix = "풀이" if single else f"{item.page}쪽 풀이"
        blocks: list[PageBlock] = []
        for region in regions:
            try:
                box = normalize_box(region.box)
            except AnchorNotFoundError:
                continue  # 넓이가 없는 상자는 건너뛴다
            blocks.append(
                PageBlock(
                    page=item.page,
                    block=len(blocks) + 1,
                    kind=BlockKind.HANDWRITING,
                    box=box,
                    text=region.text.strip(),
                    label=f"{prefix} {len(blocks) + 1}번째 줄",
                )
            )
        return tuple(blocks)

    async def with_blocks(
        self, pdf: bytes, provided: tuple[ProvidedPage, ...]
    ) -> tuple[str | None, tuple[Page, ...]]:
        """쪽 그림만 그리고, 상자는 미리 정해 둔 것(blocks.json)을 쓴다."""
        title, rendered = await asyncio.to_thread(self._render, pdf, analyze=False)
        by_page = {p.page: p for p in provided}
        sheets: list[Page] = []
        for item in rendered:
            given = by_page.get(item.page)
            if given is None:
                continue
            landscape = item.width > item.height
            prefix = page_prefix(item.page, landscape)
            blocks = tuple(
                PageBlock(
                    page=item.page,
                    block=b.block,
                    kind=b.kind,
                    box=normalize_box(b.box),
                    text=b.text,
                    label=b.label or f"{prefix} {b.block}번 상자",
                )
                for b in given.blocks
            )
            sheets.append(
                Page(
                    item.page,
                    round(given.width or item.width, 1),
                    round(given.height or item.height, 1),
                    blocks,
                    item.image_key,
                )
            )
        return title, tuple(sheets)


class PageFileLoader:
    """`SourceLoader[FileSource]` 구현."""

    def __init__(
        self,
        reader: PageDocumentReader,
        office: OfficeConverter,
        *,
        max_bytes: int = 25_000_000,
        handwriting: HandwritingReader | None = None,
    ) -> None:
        self._reader = reader
        self._office = office
        self._max_bytes = max_bytes
        self._handwriting = handwriting

    async def load(self, request: FileSource) -> Submission:
        if len(request.content) > self._max_bytes:
            raise InvalidSourceError(
                f"파일은 {self._max_bytes // 1_000_000}MB 이하만 받을 수 있어요."
            )
        pdf = await to_pdf(request.filename, request.content, self._office)
        handwriting = None if request.offline else self._handwriting
        title, sheets = await self._reader.read(pdf, handwriting=handwriting)
        is_pdf_upload = pdf is request.content
        return Submission(
            title=title or PurePath(request.filename).stem or "제출물",
            source=SourceRef(
                kind=SourceKind.PDF if is_pdf_upload else SourceKind.FILE, label=request.filename
            ),
            material=MaterialKind.PAGES,
            chunks=(),
            sheets=sheets,
        )
