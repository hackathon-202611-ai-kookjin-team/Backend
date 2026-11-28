"""제출물 요청 타입과 로더 레지스트리.

새 제출물 종류(예: Notion)를 추가하려면
  1) 요청 dataclass(`kind = "notion"`)와 2) `SourceLoader` 어댑터를 만들고
  3) 컴포지션 루트에서 `registry.register("notion", NotionLoader(...))` 한 줄을 더하면 된다.
유스케이스는 고치지 않는다(개방-폐쇄 원칙).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from app.application.errors import UnsupportedSourceError
from app.application.ports import SourceLoader, SourceRequest
from app.domain.submission import Submission


@dataclass(frozen=True, slots=True)
class GithubSource:
    kind: ClassVar[str] = "github"
    url: str


@dataclass(frozen=True, slots=True)
class PdfSource:
    kind: ClassVar[str] = "pdf"
    filename: str
    content: bytes


@dataclass(frozen=True, slots=True)
class FileSource:
    """올린 파일 하나(PDF·한글·워드·발표·사진). PDF로 바꿔 쪽 그림 + 상자로 읽는다."""

    kind: ClassVar[str] = "file"
    filename: str
    content: bytes
    content_type: str = "application/octet-stream"
    offline: bool = False  # 체험 모드: 비전 모델 없이(손풀이 사진은 가로 띠로) 읽는다


@dataclass(frozen=True, slots=True)
class SampleSource:
    """`variant`는 반 전체 시드용 사본 번호(1부터). None이면 대표 제출물."""

    kind: ClassVar[str] = "sample"
    sample_id: str
    variant: int | None = None


class SourceLoaderRegistry:
    """`kind` → 로더 매핑. `SubmissionLoader` 포트를 구현한다."""

    def __init__(self) -> None:
        self._loaders: dict[str, SourceLoader[Any]] = {}

    def register(self, kind: str, loader: SourceLoader[Any]) -> SourceLoaderRegistry:
        self._loaders[kind] = loader
        return self

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(self._loaders)

    async def load(self, request: SourceRequest) -> Submission:
        loader = self._loaders.get(request.kind)
        if loader is None:
            raise UnsupportedSourceError(f"지원하지 않는 제출물 종류입니다: {request.kind}")
        return await loader.load(request)
