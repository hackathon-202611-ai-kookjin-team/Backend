"""올린 파일을 PDF로 바꾼다.

- PDF: 그대로
- 한글(hwp·hwpx)·워드(docx)·발표(pptx) 등: LibreOffice(`soffice --headless --convert-to pdf`)
- 사진(png·jpg·webp, Pillow가 읽을 수 있으면 heic): 한 쪽짜리 PDF
"""

from __future__ import annotations

import asyncio
import io
import logging
import shutil
import tempfile
from pathlib import Path, PurePath

import pymupdf
from PIL import Image, ImageOps, UnidentifiedImageError

from app.application.errors import InvalidSourceError

logger = logging.getLogger(__name__)

OFFICE_EXTENSIONS = frozenset(
    {".hwp", ".hwpx", ".doc", ".docx", ".ppt", ".pptx", ".odt", ".odp", ".rtf", ".xls", ".xlsx"}
)
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".gif", ".bmp"})
IMAGE_MAX_SIDE = 2400  # 휴대폰 사진은 크다: 이 정도면 손글씨도 충분히 읽힌다
A4_WIDTH_PT = 595.3
FORMAT_NAMES = {
    ".hwp": "한글(hwp)",
    ".hwpx": "한글(hwpx)",
    ".doc": "워드",
    ".docx": "워드",
    ".ppt": "발표 자료",
    ".pptx": "발표 자료",
}


def extension_of(filename: str) -> str:
    return PurePath(filename).suffix.lower()


def is_pdf(content: bytes) -> bool:
    return content[:1024].lstrip().startswith(b"%PDF")


def image_to_pdf(content: bytes) -> bytes:
    """사진 한 장 → 한 쪽짜리 PDF. 휴대폰 사진의 회전(EXIF)을 바로잡고 너무 크면 줄인다."""
    try:
        with Image.open(io.BytesIO(content)) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise InvalidSourceError(
            "사진을 읽지 못했어요. JPG나 PNG로 바꿔 올려 주세요(아이폰 HEIC는 '호환성 우선' 설정)."
        ) from exc
    image.thumbnail((IMAGE_MAX_SIDE, IMAGE_MAX_SIDE))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88)
    width = A4_WIDTH_PT
    height = round(A4_WIDTH_PT * image.height / image.width, 1)
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=width, height=height)
        page.insert_image(page.rect, stream=buffer.getvalue())
        return bytes(doc.tobytes())
    finally:
        doc.close()


class OfficeConverter:
    """LibreOffice로 문서를 PDF로 바꾼다. 실행마다 따로 프로필을 써서 열려 있는 LibreOffice와
    부딪히지 않는다."""

    def __init__(self, *, soffice_path: str | None = None, timeout_sec: float = 60.0) -> None:
        self._soffice = soffice_path or shutil.which("soffice") or "/opt/homebrew/bin/soffice"
        self._timeout = timeout_sec
        self._available = Path(self._soffice).exists()

    async def to_pdf(self, filename: str, content: bytes) -> bytes:
        extension = extension_of(filename)
        name = FORMAT_NAMES.get(extension, extension.lstrip(".") or "문서")
        missing = InvalidSourceError(
            f"{name} 파일을 바꿀 변환기(LibreOffice)가 서버에 설치되어 있지 않아요. "
            "PDF로 저장해 올려 주세요."
        )
        if not self._available:
            raise missing
        with tempfile.TemporaryDirectory(prefix="neomgyeojwo-") as tmp:
            workdir = Path(tmp)
            source = workdir / f"submission{extension}"
            source.write_bytes(content)
            try:
                process = await asyncio.create_subprocess_exec(
                    self._soffice,
                    f"-env:UserInstallation={(workdir / 'profile').as_uri()}",
                    "--headless",
                    "--norestore",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(workdir),
                    str(source),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as exc:
                raise missing from exc
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), timeout=self._timeout)
            except TimeoutError as exc:
                process.kill()
                await process.wait()
                raise InvalidSourceError(
                    f"{name} 파일을 PDF로 바꾸는 데 너무 오래 걸려요. PDF로 저장해 올려 주세요."
                ) from exc
            if process.returncode in (126, 127):  # 실행 파일이 없다(앱 없이 남은 래퍼 등)
                raise missing
            target = workdir / "submission.pdf"
            if process.returncode != 0 or not target.exists() or target.stat().st_size == 0:
                logger.warning(
                    "문서 변환 실패 ext=%s code=%s stderr=%s",
                    extension,
                    process.returncode,
                    stderr.decode(errors="replace")[:300],
                )
                raise InvalidSourceError(
                    f"{name} 파일을 PDF로 바꾸지 못했어요. 한글·워드에서 'PDF로 저장'한 뒤 올려 주세요."
                )
            return target.read_bytes()


async def to_pdf(filename: str, content: bytes, office: OfficeConverter) -> bytes:
    """어떤 파일이든 PDF 바이트로. 모르는 형식이면 `InvalidSourceError`."""
    if not content:
        raise InvalidSourceError("빈 파일입니다")
    if is_pdf(content):
        return content
    extension = extension_of(filename)
    if extension in IMAGE_EXTENSIONS or _looks_like_image(content):
        return await asyncio.to_thread(image_to_pdf, content)
    if extension in OFFICE_EXTENSIONS:
        return await office.to_pdf(filename, content)
    raise InvalidSourceError(
        "PDF·한글(hwp·hwpx)·워드(docx)·발표(pptx)·사진(jpg·png)만 올릴 수 있어요."
    )


def _looks_like_image(content: bytes) -> bool:
    return content.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")) or (
        content[:4] == b"RIFF" and content[8:12] == b"WEBP"
    )
