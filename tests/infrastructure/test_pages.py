"""쪽 제출물: 변환 → 쪽 그림 → 상자 추출·이름표, 시연 과제 blocks.json, 그림 보관소."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest
from PIL import Image

from app.application.errors import InvalidSourceError
from app.application.sources import FileSource, SampleSource
from app.domain.submission import BlockKind, MaterialKind, SourceKind
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.sources.pages.convert import OfficeConverter, to_pdf
from app.infrastructure.sources.pages.loader import PageDocumentReader, PageFileLoader
from app.infrastructure.sources.pages.render import ink_bands
from app.infrastructure.sources.samples import SAMPLE_DATA_DIR, SampleLibrary
from tests.infrastructure.pages_fixture import (
    handwriting_png,
    report_pdf,
    slides_pdf,
)


@pytest.fixture
def store() -> InMemoryPageImageStore:
    return InMemoryPageImageStore()


@pytest.fixture
def loader(store: InMemoryPageImageStore) -> PageFileLoader:
    return PageFileLoader(
        PageDocumentReader(store), OfficeConverter(soffice_path="/nonexistent/soffice")
    )


async def test_pdf_becomes_pages_with_table_figure_and_text(
    loader: PageFileLoader, store: InMemoryPageImageStore
) -> None:
    submission = await loader.load(FileSource(filename="report.pdf", content=report_pdf()))
    assert submission.material is MaterialKind.PAGES
    assert submission.source.kind is SourceKind.PDF
    assert submission.title == "폐렴 환자 간호과정 보고서"
    first, second = submission.sheets
    kinds = [b.kind for b in first.blocks]
    assert BlockKind.TABLE in kinds and BlockKind.FIGURE in kinds and BlockKind.TEXT in kinds
    labels = [b.label for b in first.blocks]
    assert labels[0] == "1쪽 제목"
    assert "1쪽 표 1" in labels and "1쪽 그림 1" in labels and "1쪽 첫째 문단" in labels
    assert not any("- 1 -" in b.text for b in first.blocks)  # 쪽 번호는 잡음으로 버린다
    table = next(b for b in first.blocks if b.kind is BlockKind.TABLE)
    assert "비효과적 기도청결" in table.text and "SpO2 89%" in table.text
    figure = next(b for b in first.blocks if b.kind is BlockKind.FIGURE)
    assert figure.text.startswith("Figure 1")  # 캡션이 그림 상자에 붙는다
    assert any(b.kind is BlockKind.FIGURE for b in second.blocks)  # 벡터 막대그래프
    for sheet in submission.sheets:
        for block in sheet.blocks:
            assert all(0 <= v <= 1 for v in block.box)
        for a in sheet.blocks:  # 상자끼리 크게 겹치지 않는다(표 안의 글은 표에 흡수)
            for b in sheet.blocks:
                if a is not b:
                    overlap_w = min(a.box[2], b.box[2]) - max(a.box[0], b.box[0])
                    overlap_h = min(a.box[3], b.box[3]) - max(a.box[1], b.box[1])
                    area = (a.box[2] - a.box[0]) * (a.box[3] - a.box[1])
                    assert max(0, overlap_w) * max(0, overlap_h) < area * 0.5
        png = store.get(sheet.image_key)
        assert png is not None
        with Image.open(io.BytesIO(png)) as image:
            assert max(image.size) == 1600
    resized = store.get(first.image_key, 360)
    assert resized is not None
    with Image.open(io.BytesIO(resized)) as image:
        assert image.width == 360


async def test_landscape_pages_are_labelled_as_slides(loader: PageFileLoader) -> None:
    submission = await loader.load(FileSource(filename="deck.pdf", content=slides_pdf()))
    labels = [b.label for b in submission.page_blocks]
    assert labels[0] == "1번 슬라이드 제목"
    assert "1번 슬라이드 첫째 문단" in labels


async def test_photo_becomes_one_page_split_into_handwriting_bands(
    loader: PageFileLoader,
) -> None:
    submission = await loader.load(
        FileSource(filename="풀이.png", content=handwriting_png(), offline=True)
    )
    assert submission.source.kind is SourceKind.FILE
    (sheet,) = submission.sheets
    assert sheet.height > sheet.width  # 세로 사진 → 세로 쪽
    assert 3 <= len(sheet.blocks) <= 6
    assert {b.kind for b in sheet.blocks} == {BlockKind.HANDWRITING}
    assert sheet.blocks[0].label == "풀이 1번째 줄"
    tops = [b.box[1] for b in sheet.blocks]
    assert tops == sorted(tops)


def test_ink_bands_fall_back_to_even_bands_on_blank_page() -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (300, 400), "white").save(buffer, "PNG")
    assert len(ink_bands(buffer.getvalue())) == 3


async def test_unsupported_and_unconvertible_files_explain_why(loader: PageFileLoader) -> None:
    with pytest.raises(InvalidSourceError, match="올릴 수 있어요"):
        await loader.load(FileSource(filename="notes.txt", content=b"hello"))
    with pytest.raises(InvalidSourceError, match="LibreOffice"):
        await to_pdf("보고서.hwpx", b"PK\x03\x04", OfficeConverter(soffice_path="/no/soffice"))
    with pytest.raises(InvalidSourceError, match="사진을 읽지 못했어요"):
        await loader.load(FileSource(filename="photo.jpg", content=b"\xff\xd8\xffbroken"))
    small = PageFileLoader(
        PageDocumentReader(InMemoryPageImageStore()), OfficeConverter(), max_bytes=10
    )
    with pytest.raises(InvalidSourceError, match="MB 이하"):
        await small.load(FileSource(filename="big.pdf", content=b"%PDF" + b"0" * 20))


def test_page_image_store_shares_renders_by_content_hash(store: InMemoryPageImageStore) -> None:
    reader = PageDocumentReader(store)
    pdf = report_pdf()
    _, first = asyncio.run(reader.read(pdf))
    _, again = asyncio.run(reader.read(pdf))
    assert [s.image_key for s in first] == [s.image_key for s in again]


@pytest.mark.parametrize("folder", ["nursing_care", "chem_lab"])
async def test_extractor_finds_tables_or_figures_in_sample_pdfs(folder: str) -> None:
    path = SAMPLE_DATA_DIR / folder / "submission.pdf"
    if not path.exists():
        pytest.skip(f"{folder} 시연 과제가 아직 없다")
    reader = PageDocumentReader(InMemoryPageImageStore())
    _, sheets = await reader.read(path.read_bytes())
    kinds = {b.kind for s in sheets for b in s.blocks}
    assert kinds & {BlockKind.TABLE, BlockKind.FIGURE}
    assert BlockKind.TEXT in kinds


async def test_table_cells_keep_decimal_points_spaces_and_subscripts() -> None:
    """표 칸은 칸 상자로 잘라 읽는다: extract()가 내던 "384℃"·"SpO 91%"가 아니라 원문 그대로."""
    path = SAMPLE_DATA_DIR / "nursing_care" / "submission.pdf"
    if not path.exists():
        pytest.skip("간호 시연 과제가 아직 없다")
    _, sheets = await PageDocumentReader(InMemoryPageImageStore()).read(path.read_bytes())
    tables = [b.text for s in sheets for b in s.blocks if b.kind is BlockKind.TABLE]
    vitals = next(t for t in tables if t.startswith("표 1."))
    assert "체온 | 38.4℃ (고막) | 36.5~37.5℃ | 상승" in vitals
    assert "산소포화도(SpO2) | 91% (실내공기)" in vitals and "384" not in vitals
    priorities = next(t for t in tables if t.startswith("표 3."))
    assert "SpO2 91%(실내공기), PaO2 62 mmHg" in priorities
    assert "누렇고 끈적한 화농성 객담" in "\n".join(tables)  # 띄어쓰기가 살아 있다


def _ready(folder: str) -> bool:
    return (Path(SAMPLE_DATA_DIR) / folder / "demo.json").is_file()


@pytest.mark.skipif(not _ready("nursing_care"), reason="간호 시연 과제가 아직 없다")
async def test_sample_pages_use_blocks_json_and_variants() -> None:
    library = SampleLibrary()
    info = next(s for s in library.list_samples() if s.id == "nursing-care")
    assert info.kind is MaterialKind.PAGES and info.major == "간호학"
    assert info.assignment is not None and len(info.assignment.goals) == 3
    assert info.variants == 6
    submission = await library.load(SampleSource(sample_id="nursing-care"))
    assert submission.material is MaterialKind.PAGES
    assert submission.sheets[0].blocks[0].label == "1쪽 제목"  # blocks.json의 이름표 그대로
    variant = await library.load(SampleSource(sample_id="nursing-care", variant=2))
    assert variant.sheets[0].image_key != submission.sheets[0].image_key
    again = await library.load(SampleSource(sample_id="nursing-care", variant=2))
    assert again is variant  # 사본도 한 번만 읽는다
