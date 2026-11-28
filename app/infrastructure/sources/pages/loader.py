"""쪽 그림 공통 값: 쪽 수 한도와 쪽 그림 보관 키.

쪽 그림은 원본 PDF 내용의 해시 + 쪽 번호를 키로 보관소에 둔다. 같은 파일을 다시 올리면 그림을 나눠 쓰고,
다시 그리지도 않는다(`handover_pages.PdfDocumentPages`).
"""

from __future__ import annotations

import hashlib

DEFAULT_MAX_PAGES = 30


def content_key(pdf: bytes) -> str:
    return hashlib.sha256(pdf).hexdigest()[:24]
