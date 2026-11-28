"""올린 문서 → PDF(`to_pdf`): 넘겨줘 문서 올리기가 쓰는 변환 규칙."""

from __future__ import annotations

import io

import pymupdf
import pytest
from PIL import Image

from app.application.errors import InvalidSourceError
from app.infrastructure.sources.pages.convert import OfficeConverter, to_pdf

NO_OFFICE = OfficeConverter(soffice_path="/no/soffice")


async def test_pdf_passes_through_and_a_photo_becomes_one_page() -> None:
    pdf = pymupdf.open()
    pdf.new_page()
    original = pdf.tobytes()
    assert await to_pdf("지침.pdf", original, NO_OFFICE) == original

    buffer = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(buffer, "PNG")
    converted = await to_pdf("사진.png", buffer.getvalue(), NO_OFFICE)
    with pymupdf.open(stream=converted, filetype="pdf") as doc:
        assert doc.page_count == 1
        assert doc[0].rect.height > doc[0].rect.width  # 세로 사진 → 세로 쪽


async def test_unsupported_and_unconvertible_files_explain_why() -> None:
    with pytest.raises(InvalidSourceError, match="올릴 수 있어요"):
        await to_pdf("notes.txt", b"hello", NO_OFFICE)
    with pytest.raises(InvalidSourceError, match="LibreOffice"):
        await to_pdf("업무분장표.hwpx", b"PK\x03\x04", NO_OFFICE)
    with pytest.raises(InvalidSourceError, match="사진을 읽지 못했어요"):
        await to_pdf("photo.jpg", b"\xff\xd8\xffbroken", NO_OFFICE)
    with pytest.raises(InvalidSourceError, match="빈 파일"):
        await to_pdf("빈.pdf", b"", NO_OFFICE)
