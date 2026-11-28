"""글 제출물(PDF·샘플)을 문단 단위로 나누는 공용 도구."""

from __future__ import annotations

import re

from app.domain.submission import DocumentChunk

_BLANK_LINE = re.compile(r"\n\s*\n")
_SENTENCE_END = re.compile(r"[.!?。…]['\")\]]?$|다\.?$|요\.?$")
MIN_PARAGRAPH_CHARS = 12


def _join_lines(lines: list[str]) -> str:
    return re.sub(r"\s+", " ", " ".join(line.strip() for line in lines)).strip()


def split_paragraphs(page_text: str) -> list[str]:
    """한 쪽 분량의 텍스트를 문단 목록으로 나눈다.

    빈 줄이 있으면 빈 줄 기준으로, 없으면(PDF 추출에서 흔함) 문장이 끝나는 줄에서 끊는다.
    쪽 번호처럼 너무 짧은 조각은 버린다.
    """
    text = page_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    blocks = [b for b in _BLANK_LINE.split(text) if b.strip()]
    paragraphs: list[str] = []
    if len(blocks) > 1:
        paragraphs = [_join_lines(b.splitlines()) for b in blocks]
    else:
        # 문단의 마지막 줄은 보통 짧다: "문장이 끝나고 + 줄이 꽉 차지 않은" 곳에서 끊는다.
        lines = [line for line in text.splitlines() if line.strip()]
        full_width = max(len(line.strip()) for line in lines)
        current: list[str] = []
        for line in lines:
            current.append(line)
            stripped = line.strip()
            if _SENTENCE_END.search(stripped) and len(stripped) < full_width * 0.85:
                paragraphs.append(_join_lines(current))
                current = []
        if current:
            paragraphs.append(_join_lines(current))
    return [p for p in paragraphs if len(p) >= MIN_PARAGRAPH_CHARS]


def to_document_chunks(pages: list[str]) -> tuple[DocumentChunk, ...]:
    """쪽 목록 → (쪽, 문단) 번호가 붙은 문단 청크. 번호는 1부터."""
    chunks: list[DocumentChunk] = []
    for page_number, page_text in enumerate(pages, start=1):
        for paragraph_number, paragraph in enumerate(split_paragraphs(page_text), start=1):
            chunks.append(
                DocumentChunk(page=page_number, paragraph=paragraph_number, text=paragraph)
            )
    return tuple(chunks)
