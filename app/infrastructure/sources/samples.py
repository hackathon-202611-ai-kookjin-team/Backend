"""체험 모드용 내장 샘플 과제. 네트워크 없이 항상 동작한다.

- 코드 과제(word-count): 파일 하나
- 쪽 과제(nursing-care·chem-lab·biz-case·calc-handwriting): sample_data/<폴더>의
  submission.pdf|png + blocks.json(상자) + demo.json(과제 안내·시연 대본) + variants/NN
- sleep-report: 예전 글(문단) 과제. 목록에서는 내렸지만 하위 호환으로 읽을 수는 있다.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.application.errors import SourceNotFoundError
from app.application.ports import SampleInfo
from app.application.sources import SampleSource
from app.domain.submission import (
    CodeChunk,
    MaterialKind,
    SourceKind,
    SourceRef,
    Submission,
)
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.sources.pages.convert import image_to_pdf
from app.infrastructure.sources.pages.loader import PageDocumentReader
from app.infrastructure.sources.sample_pack import (
    DemoPack,
    SamplePackError,
    parse_blocks,
    parse_demo,
)
from app.infrastructure.sources.text import to_document_chunks

logger = logging.getLogger(__name__)

SAMPLE_DATA_DIR = Path(__file__).parent / "sample_data"
PAGE_BREAK = "\n---\n"


@dataclass(frozen=True, slots=True)
class _FileSample:
    info: SampleInfo
    build: Callable[[Path], Submission]
    listed: bool = True


@dataclass(frozen=True, slots=True)
class PageSampleSpec:
    folder: str
    id: str
    major: str


PAGE_SAMPLES: tuple[PageSampleSpec, ...] = (
    PageSampleSpec("nursing_care", "nursing-care", "간호학"),
    PageSampleSpec("chem_lab", "chem-lab", "화학"),
    PageSampleSpec("biz_case", "biz-case", "경영학"),
    PageSampleSpec("calc_handwriting", "calc-handwriting", "수학"),
)


def _word_count(data_dir: Path) -> Submission:
    path = data_dir / "word_count" / "word_count.py"
    lines = tuple(path.read_text(encoding="utf-8").splitlines())
    return Submission(
        title="단어 빈도 세기 (Python 과제 3)",
        source=SourceRef(kind=SourceKind.SAMPLE, label="word-count"),
        material=MaterialKind.CODE,
        chunks=(CodeChunk(path="word_count.py", lines=lines),),
    )


def _sleep_report(data_dir: Path) -> Submission:
    raw = (data_dir / "sleep_report" / "report.txt").read_text(encoding="utf-8")
    first_line, _, body = raw.partition("\n")
    title = first_line.lstrip("# ").strip()
    pages = body.split(PAGE_BREAK)
    return Submission(
        title=title,
        source=SourceRef(kind=SourceKind.SAMPLE, label="sleep-report"),
        material=MaterialKind.DOCUMENT,
        chunks=to_document_chunks(pages),
    )


WORD_COUNT_INFO = SampleInfo(
    id="word-count",
    title="단어 빈도 세기 (Python)",
    kind=MaterialKind.CODE,
    description="텍스트 파일의 단어를 딕셔너리로 세어 상위 N개를 출력하는 파이썬 과제",
    major="컴퓨터공학",
)

_FILE_SAMPLES: tuple[_FileSample, ...] = (
    _FileSample(info=WORD_COUNT_INFO, build=_word_count),
    _FileSample(
        info=SampleInfo(
            id="sleep-report",
            title="수면 시간과 학업 성취도 (보고서)",
            kind=MaterialKind.DOCUMENT,
            description="대학생 120명의 수면 기록과 평점을 비교한 2쪽 분량의 한국어 보고서",
            major="교양",
        ),
        build=_sleep_report,
        listed=False,
    ),
)


@dataclass(frozen=True, slots=True)
class _PageSample:
    spec: PageSampleSpec
    root: Path
    pack: DemoPack
    variants: tuple[Path, ...]

    @property
    def info(self) -> SampleInfo:
        assignment = self.pack.assignment
        description = self.pack.description or (
            f"{assignment.course} — {assignment.title}" if assignment else self.pack.title
        )
        return SampleInfo(
            id=self.spec.id,
            title=self.pack.title,
            kind=MaterialKind.PAGES,
            description=description,
            major=self.pack.major or self.spec.major,
            assignment=assignment,
            variants=len(self.variants),
        )


def _submission_file(folder: Path) -> Path | None:
    for name in ("submission.pdf", "submission.png", "submission.jpg"):
        if (folder / name).is_file():
            return folder / name
    return None


def _is_complete(folder: Path) -> bool:
    return (folder / "blocks.json").is_file() and _submission_file(folder) is not None


class SampleLibrary:
    """`SourceLoader[SampleSource]`와 `SampleCatalog`를 함께 구현하고, 체험 모드 대본도 내준다."""

    def __init__(
        self, data_dir: Path = SAMPLE_DATA_DIR, *, reader: PageDocumentReader | None = None
    ) -> None:
        self._data_dir = data_dir
        self._reader = reader or PageDocumentReader(InMemoryPageImageStore())
        self._files = {sample.info.id: sample for sample in _FILE_SAMPLES}
        self._pages: dict[str, _PageSample] = {}
        self._cache: dict[tuple[str, int | None], Submission] = {}
        self._lock = threading.Lock()
        self._scanned = False

    # ── 목록 ─────────────────────────────────────────────────────────────
    def _scan(self) -> None:
        """폴더를 훑어 완성된 쪽 과제를 찾는다(다른 작업자가 만드는 중일 수 있어 매번 확인)."""
        for spec in PAGE_SAMPLES:
            if spec.id in self._pages:
                continue
            root = self._data_dir / spec.folder
            if not _is_complete(root) or not (root / "demo.json").is_file():
                continue
            try:
                pack = parse_demo(root / "demo.json")
            except SamplePackError as exc:
                logger.warning("시연 과제 %s를 읽지 못했습니다: %s", spec.id, exc)
                continue
            variants_dir = root / "variants"
            variants = (
                tuple(sorted(p for p in variants_dir.iterdir() if p.is_dir() and _is_complete(p)))
                if variants_dir.is_dir()
                else ()
            )
            self._pages[spec.id] = _PageSample(spec=spec, root=root, pack=pack, variants=variants)

    def list_samples(self) -> list[SampleInfo]:
        with self._lock:
            self._scan()
            pages = [self._pages[s.id].info for s in PAGE_SAMPLES if s.id in self._pages]
        files = [s.info for s in self._files.values() if s.listed]
        return [*pages, *files]

    def demo_pack(self, sample_id: str) -> DemoPack | None:
        """체험 모드 대본(demo.json). 없는 샘플이면 None."""
        with self._lock:
            self._scan()
            sample = self._pages.get(sample_id)
        return sample.pack if sample else None

    # ── 읽기 ─────────────────────────────────────────────────────────────
    def get(self, sample_id: str) -> Submission:
        """파일 샘플(코드·글)은 바로, 쪽 샘플은 이벤트 루프 밖에서만 동기로 읽는다(테스트용)."""
        sample = self._files.get(sample_id)
        if sample is not None:
            return sample.build(self._data_dir)
        return asyncio.run(self.load(SampleSource(sample_id=sample_id)))

    async def load(self, request: SampleSource) -> Submission:
        file_sample = self._files.get(request.sample_id)
        if file_sample is not None:
            return file_sample.build(self._data_dir)
        key = (request.sample_id, request.variant)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        with self._lock:
            self._scan()
            sample = self._pages.get(request.sample_id)
        if sample is None:
            raise SourceNotFoundError(f"샘플 {request.sample_id}을(를) 찾을 수 없습니다")
        folder = sample.root
        if request.variant is not None:
            if not 1 <= request.variant <= len(sample.variants):
                raise SourceNotFoundError(
                    f"샘플 {request.sample_id}에 {request.variant}번 사본이 없습니다"
                )
            folder = sample.variants[request.variant - 1]
        submission = await self._build_pages(sample, folder)
        self._cache[key] = submission
        return submission

    async def _build_pages(self, sample: _PageSample, folder: Path) -> Submission:
        source = _submission_file(folder)
        assert source is not None
        content = await asyncio.to_thread(source.read_bytes)
        pdf = content if source.suffix == ".pdf" else await asyncio.to_thread(image_to_pdf, content)
        try:
            provided = parse_blocks(folder / "blocks.json")
        except SamplePackError as exc:
            raise SourceNotFoundError(
                f"샘플 {sample.spec.id}의 상자 정보가 잘못되었습니다"
            ) from exc
        _, sheets = await self._reader.with_blocks(pdf, provided)
        return Submission(
            title=sample.pack.title,
            source=SourceRef(kind=SourceKind.SAMPLE, label=sample.spec.id),
            material=MaterialKind.PAGES,
            chunks=(),
            sheets=sheets,
        )
