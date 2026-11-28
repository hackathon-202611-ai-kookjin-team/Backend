"""넘겨줘 문서 → 쪽 그림 + 쪽 글자 + 글 블록(`DocumentPages` 구현).

설명해봐 제출물과 같은 부품을 쓴다: `to_pdf`(PDF 그대로, 한글·워드는 LibreOffice, 사진은 한 쪽 PDF),
`render_png`(쪽 그림), `analyze_page`(문단·표·그림 상자). 쪽 그림은 `PageImageStore`에
`{key}/pages/{쪽}`으로 둔다 — 키에 인수인계·문서 id가 들어가 다른 문서·세션 그림과 겹치지 않는다.
바꾸지 못하면 None을 돌려주고 까닭은 로그에만 남긴다(그 문서만 failed, 요청은 계속, SPEC §7).

상자 찾기(`analyze_page`, 표 찾기가 쪽마다 0.5초 안팎)는 PDF 내용 해시로 몇 개 기억해 둔다 — 시연
시드를 다시 만들 때(`reset`)는 쪽 그림만 새 키로 다시 그린다.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import OrderedDict

import pymupdf

from app.application.errors import EmptySourceError, InvalidSourceError
from app.application.handover_ports import ConvertedDocument
from app.application.ports import PageImageStore
from app.domain.handover import DocumentBlock
from app.domain.submission import BlockKind
from app.infrastructure.sources.pages.convert import OfficeConverter, to_pdf
from app.infrastructure.sources.pages.extract import analyze_page, to_box
from app.infrastructure.sources.pages.loader import DEFAULT_MAX_PAGES, content_key
from app.infrastructure.sources.pages.render import DEFAULT_LONG_SIDE_PX, render_png

logger = logging.getLogger(__name__)

ANALYSIS_CACHE_SIZE = 16


def page_image_key(key: str, page: int) -> str:
    return f"{key}/pages/{page}"


class PdfDocumentPages:
    def __init__(
        self,
        images: PageImageStore,
        office: OfficeConverter,
        *,
        long_side_px: int = DEFAULT_LONG_SIDE_PX,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> None:
        self._images = images
        self._office = office
        self._long_side = long_side_px
        self._max_pages = max_pages
        self._lock = threading.Lock()
        self._analyzed: OrderedDict[str, ConvertedDocument] = OrderedDict()

    async def convert(self, key: str, name: str, content: bytes) -> ConvertedDocument | None:
        try:
            pdf = await to_pdf(name, content, self._office)
            return await asyncio.to_thread(self._render, key, pdf)
        except (InvalidSourceError, EmptySourceError) as exc:
            logger.info("넘겨줘 문서 변환 실패 name=%s: %s", name, exc)
        except Exception:  # 깨진 파일이 변환기 안에서 낸 예상 밖 오류도 그 문서만 실패로 둔다
            logger.exception("넘겨줘 문서 변환 중 예상 밖 오류 name=%s", name)
        return None

    def image(self, key: str, page: int, width: int | None = None) -> bytes | None:
        return self._images.get(page_image_key(key, page), width)

    def _render(self, key: str, pdf: bytes) -> ConvertedDocument:
        digest = content_key(pdf)
        with self._lock:
            known = self._analyzed.get(digest)
            if known is not None:
                self._analyzed.move_to_end(digest)
        try:
            doc = pymupdf.open(stream=pdf, filetype="pdf")
        except (RuntimeError, ValueError) as exc:
            raise InvalidSourceError("손상된 PDF 파일입니다") from exc
        try:
            if doc.needs_pass:
                raise InvalidSourceError("암호가 걸린 PDF는 읽을 수 없습니다")
            if doc.page_count == 0:
                raise EmptySourceError("쪽이 없는 PDF입니다")
            texts: list[str] = []
            blocks: list[DocumentBlock] = []
            for index in range(min(doc.page_count, self._max_pages)):
                page = doc[index]
                number = index + 1
                self._images.put(page_image_key(key, number), render_png(page, self._long_side))
                if known is not None:
                    continue
                texts.append(str(page.get_text("text")).strip())
                layout = analyze_page(page)
                if layout.text_poor:
                    continue  # 글자가 없는 쪽(사진·스캔): 짚을 글 블록이 없다
                blocks.extend(
                    DocumentBlock(
                        page=number,
                        block=n,
                        kind=raw.kind.value if raw.kind is not BlockKind.HANDWRITING else "text",
                        box=to_box(raw.rect, layout.width, layout.height),
                        text=raw.text,
                    )
                    for n, raw in enumerate(layout.blocks, start=1)
                )
            if known is not None:
                return known
            converted = ConvertedDocument(page_texts=tuple(texts), blocks=tuple(blocks))
            with self._lock:
                self._analyzed[digest] = converted
                while len(self._analyzed) > ANALYSIS_CACHE_SIZE:
                    self._analyzed.popitem(last=False)
            return converted
        finally:
            doc.close()
