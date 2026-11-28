"""넘겨줘 문서 → 쪽 그림 변환을 가짜 포트로 바꾼 유스케이스: 쪽 수·쪽 글자, 실패 문서, 짚을 곳 상자, 쪽 그림."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

import pytest

from app.application.errors import PageNotFoundError
from app.application.handover_ports import ConvertedDocument
from app.application.use_cases.handover import (
    CreateHandoverCommand,
    HandoverService,
    NewDocument,
)
from app.container import build_handover
from app.domain.handover import (
    DocumentBlock,
    DocumentKind,
    DocumentStatus,
    NotApprovedYetError,
)
from tests.handover_fixture import LIVE_PROMPT, HandoverClock, write_demo

MANUAL = "위반건축물_처리지침.pdf"
BROKEN = "깨진문서.hwp"
Q9_EXCERPT = "접수 후 3일 이내 소관 부서로 이관한다."
Q9_BOX = (0.1189, 0.5288, 0.6474, 0.5856)


class FakePages:
    """이름으로 결과를 정한다. `BROKEN`은 바꾸지 못한다(None)."""

    def __init__(self) -> None:
        self.converted: list[tuple[str, str]] = []

    async def convert(self, key: str, name: str, content: bytes) -> ConvertedDocument | None:
        self.converted.append((key, name))
        if name == BROKEN:
            return None
        return ConvertedDocument(
            page_texts=("1쪽 글자", "2쪽 글자", "3쪽 글자"),
            blocks=(
                DocumentBlock(page=1, block=1, box=(0.1, 0.1, 0.9, 0.2), text="제5 조(이관)"),
                DocumentBlock(
                    page=1,
                    block=2,
                    box=Q9_BOX,
                    text="① 건축과 소관이 아닌 민원은 접수 후 3 일 이내 소관 부서로 이관한다.",
                ),
            ),
        )

    def image(self, key: str, page: int, width: int | None = None) -> bytes | None:
        return f"png:{key}:{page}:{width}".encode()


@pytest.fixture
def pages() -> FakePages:
    return FakePages()


@pytest.fixture
def service(tmp_path: Path, pages: FakePages) -> HandoverService:
    return build_handover(HandoverClock(), write_demo(tmp_path / "demo"), pages=pages)


def command(*names: str) -> CreateHandoverCommand:
    return CreateHandoverCommand(
        title="자리",
        owner_name="이서준",
        departure_date=date(2026, 12, 20),
        documents=tuple(
            NewDocument(n, DocumentKind.MANUAL, b"bytes", "application/pdf") for n in names
        ),
    )


async def test_create_fills_pages_and_texts_and_keeps_going_when_one_fails(
    service: HandoverService, pages: FakePages
) -> None:
    handover = await service.create(command(BROKEN, MANUAL))
    broken, manual = handover.documents
    assert (broken.status, broken.pages, broken.page_texts) == (DocumentStatus.FAILED, 0, [])
    assert manual.status is DocumentStatus.READY and manual.pages == 3
    assert manual.page_texts == ["1쪽 글자", "2쪽 글자", "3쪽 글자"]
    assert [b.block for b in manual.blocks] == [1, 2]
    # 실패한 문서가 있어도 업무 뽑기는 계속된다
    assert handover.tasks and handover.tasks_status.value == "ready"
    # 쪽 그림 키는 인수인계·문서마다 다르다
    assert [k for k, _ in pages.converted] == [d.key for d in handover.documents]
    assert len({k for k, _ in pages.converted}) == 2
    assert all(handover.id in k for k, _ in pages.converted)


async def test_start_fills_anchor_box_where_the_excerpt_is_found(service: HandoverService) -> None:
    handover = await service.create(command(MANUAL))
    started = await service.start(handover.id, handover.owner_token)
    anchored = {q.turns[0].prompt: q.anchor for q in started.questions if q.anchor}
    live = anchored[LIVE_PROMPT]
    assert live is not None and live.excerpt == Q9_EXCERPT
    assert (live.page, live.block, live.box, live.region_kind) == (1, 2, Q9_BOX, "text")
    assert live.label == "위반건축물_처리지침 1쪽"
    # 블록에 없는 인용은 상자 없이 질문만 그대로
    missing = [a for p, a in anchored.items() if p != LIVE_PROMPT]
    assert missing and all(a is not None and a.box is None and a.block is None for a in missing)


async def test_seed_converts_demo_documents_and_boxes_anchors(service: HandoverService) -> None:
    seeded = (await service.seed()).handover
    assert all(d.status is DocumentStatus.READY and d.pages == 3 for d in seeded.documents)
    live = next(q for q in seeded.questions if q.prompt == LIVE_PROMPT)
    assert live.anchor is not None and live.anchor.box == Q9_BOX


async def test_seed_requests_at_the_same_time_make_one_seed(service: HandoverService) -> None:
    first, second = await asyncio.gather(service.seed(), service.seed())
    assert sorted([first.created, second.created]) == [False, True]
    assert first.handover.id == second.handover.id


async def test_page_image_access_and_missing_pages(service: HandoverService) -> None:
    handover = await service.create(command(BROKEN, MANUAL))
    broken, manual = handover.documents
    owner = handover.owner_token
    png = service.page_image(handover.id, owner, manual.id, 2, 360)
    assert png == f"png:{manual.key}:2:360".encode()
    for doc_id, page in ((manual.id, 0), (manual.id, 4), (broken.id, 1), ("d99", 1)):
        with pytest.raises(PageNotFoundError):
            service.page_image(handover.id, owner, doc_id, page)
    with pytest.raises(NotApprovedYetError):
        service.page_image(handover.id, handover.successor_token, manual.id, 1)


async def test_default_converter_marks_unreadable_bytes_failed(tmp_path: Path) -> None:
    service = build_handover(HandoverClock(), write_demo(tmp_path / "demo"))
    handover = await service.create(command("fake.pdf"))
    # 기본 변환기(실제 PDF 변환)는 가짜 바이트를 바꾸지 못한다 → 그 문서만 failed
    assert handover.documents[0].status is DocumentStatus.FAILED
