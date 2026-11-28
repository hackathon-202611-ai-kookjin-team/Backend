"""PDF 제출물 로더(pypdf). 쪽·문단 단위 청크를 만든다."""

from __future__ import annotations

import asyncio
import io
import logging
from pathlib import PurePath

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.application.errors import EmptySourceError, InvalidSourceError
from app.application.sources import PdfSource
from app.domain.submission import MaterialKind, SourceKind, SourceRef, Submission
from app.infrastructure.sources.text import to_document_chunks

logger = logging.getLogger(__name__)


class PdfLoader:
    """`SourceLoader[PdfSource]` 구현."""

    def __init__(self, *, max_bytes: int = 20_000_000, max_pages: int = 60) -> None:
        self._max_bytes = max_bytes
        self._max_pages = max_pages

    async def load(self, request: PdfSource) -> Submission:
        if not request.content:
            raise InvalidSourceError("빈 파일입니다")
        if len(request.content) > self._max_bytes:
            raise InvalidSourceError(
                f"PDF는 {self._max_bytes // 1_000_000}MB 이하만 받을 수 있습니다"
            )
        if not request.content.lstrip().startswith(b"%PDF"):
            raise InvalidSourceError("PDF 파일이 아닙니다")
        # pypdf 파싱은 CPU를 쓰므로 이벤트 루프를 막지 않게 스레드에서 돌린다.
        title, pages = await asyncio.to_thread(self._extract, request.content)
        chunks = to_document_chunks(pages)
        if not chunks:
            raise EmptySourceError("PDF에서 글자를 추출하지 못했습니다(스캔 이미지일 수 있어요)")
        return Submission(
            title=title or PurePath(request.filename).stem or "제출 문서",
            source=SourceRef(kind=SourceKind.PDF, label=request.filename),
            material=MaterialKind.DOCUMENT,
            chunks=chunks,
        )

    def _extract(self, content: bytes) -> tuple[str | None, list[str]]:
        try:
            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted:
                raise InvalidSourceError("암호가 걸린 PDF는 읽을 수 없습니다")
            if len(reader.pages) > self._max_pages:
                logger.info("PDF 쪽 수 %d → 앞 %d쪽만 사용", len(reader.pages), self._max_pages)
            pages = [page.extract_text() or "" for page in reader.pages[: self._max_pages]]
            metadata = reader.metadata
            title = metadata.title if metadata and metadata.title else None
        except InvalidSourceError:
            raise
        except (PdfReadError, ValueError, KeyError, TypeError) as exc:
            raise InvalidSourceError("손상된 PDF 파일입니다") from exc
        return (str(title).strip() if title else None), pages
