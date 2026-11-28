"""넘겨줘 문서 변환 어댑터를 실제 시연 PDF로: 쪽 수·쪽 글자·글 블록·쪽 그림. LibreOffice는 쓰지 않는다."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from app.domain.handover import HandoverDocument
from app.infrastructure.ai.scripted_handover import DEFAULT_DEMO_DIR
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.sources.pages.convert import OfficeConverter
from app.infrastructure.sources.pages.handover_pages import PdfDocumentPages

MANUAL_PDF = Path(DEFAULT_DEMO_DIR) / "처리지침.pdf"
Q9_EXCERPT = "접수 후 3일 이내 소관 부서로 이관한다."


def converter() -> PdfDocumentPages:
    # 없는 경로: LibreOffice가 필요한 형식은 늘 실패한다(이 PC에 있든 없든 같은 결과)
    office = OfficeConverter(soffice_path="/nonexistent/soffice")
    return PdfDocumentPages(InMemoryPageImageStore(), office)


async def test_demo_manual_has_three_pages_and_q9_gets_a_box_on_page_1() -> None:
    pages = converter()
    result = await pages.convert(
        "h1/documents/d2", "위반건축물_처리지침.pdf", MANUAL_PDF.read_bytes()
    )
    assert result is not None and result.pages == 3
    assert "제5 조(이관)" in result.page_texts[0] and "제9 조(현장조사)" in result.page_texts[1]
    doc = HandoverDocument(id="d2", blocks=list(result.blocks))
    found = doc.find_block(1, Q9_EXCERPT)
    assert found is not None and found.kind == "text"
    x0, y0, x1, y1 = found.box
    assert 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1
    assert 0.4 < y0 < 0.7  # 1쪽 가운데쯤(제5조)
    assert doc.find_block(2, Q9_EXCERPT) is None


async def test_page_images_are_stored_per_document_key_and_resized() -> None:
    pages = converter()
    content = MANUAL_PDF.read_bytes()
    assert await pages.convert("h1/documents/d1", "a.pdf", content) is not None
    # 같은 내용을 다른 인수인계에 다시: 분석은 기억해 둔 것을 쓰고 쪽 그림은 새 키로 그린다
    assert await pages.convert("h2/documents/d1", "a.pdf", content) is not None
    for key in ("h1/documents/d1", "h2/documents/d1"):
        png = pages.image(key, 3)
        assert png is not None and png.startswith(b"\x89PNG")
    small = pages.image("h1/documents/d1", 1, 360)
    assert small is not None
    with Image.open(io.BytesIO(small)) as image:
        assert image.width == 360
    assert pages.image("h1/documents/d1", 4) is None
    assert pages.image("h3/documents/d1", 1) is None


async def test_unreadable_documents_give_none() -> None:
    pages = converter()
    assert await pages.convert("k1", "깨진.pdf", b"%PDF-1.7 broken") is None
    assert await pages.convert("k2", "업무분장표.hwp", b"HWP Document File") is None  # 변환기 없음
    assert await pages.convert("k3", "모르는.xyz", b"hello") is None
    assert await pages.convert("k4", "빈.pdf", b"") is None
    assert pages.image("k1", 1) is None
