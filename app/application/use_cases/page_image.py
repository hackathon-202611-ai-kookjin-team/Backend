from __future__ import annotations

from app.application.errors import PageNotFoundError
from app.application.ports import PageImageStore, SessionRepository


class GetPageImage:
    """세션 제출물의 쪽 그림(PNG). `width`를 주면 그 너비로 줄인다."""

    def __init__(self, *, repository: SessionRepository, images: PageImageStore) -> None:
        self._repository = repository
        self._images = images

    def execute(self, session_id: str, page: int, width: int | None = None) -> bytes:
        sheet = self._repository.get(session_id).submission.sheet(page)
        if sheet is None:
            raise PageNotFoundError(f"{page}쪽이 제출물에 없습니다")
        png = self._images.get(sheet.image_key, width)
        if png is None:
            raise PageNotFoundError(f"{page}쪽 그림이 보관소에 없습니다")
        return png
