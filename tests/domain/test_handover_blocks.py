"""넘겨줘 문서의 글 블록에서 질문이 짚을 곳 찾기(띄어쓰기 무시, 이어진 블록 합치기)."""

from __future__ import annotations

from app.domain.handover import DocumentBlock, HandoverDocument

DOC = HandoverDocument(
    id="d1",
    name="처리지침.pdf",
    blocks=[
        DocumentBlock(page=1, block=1, box=(0.1, 0.1, 0.9, 0.2), text="제5 조(이관)"),
        DocumentBlock(
            page=1,
            block=2,
            box=(0.1, 0.2, 0.6, 0.3),
            text="① 건축과 소관이 아닌 민원은 접수 후 3 일 이내 소관 부서로",
        ),
        DocumentBlock(page=1, block=3, box=(0.12, 0.3, 0.7, 0.35), text="이관한다."),
        DocumentBlock(page=2, block=1, kind="table", box=(0.1, 0.4, 0.9, 0.6), text="단계 | 기한"),
    ],
)


def test_finds_the_block_ignoring_spaces_and_line_breaks() -> None:
    found = DOC.find_block(1, "건축과 소관이\n아닌 민원은 접수 후 3일")
    assert found is not None
    assert (found.block, found.kind, found.box) == (2, "text", (0.1, 0.2, 0.6, 0.3))


def test_excerpt_across_adjacent_blocks_gets_the_joined_box() -> None:
    found = DOC.find_block(1, "접수 후 3일 이내 소관 부서로 이관한다.")
    assert found is not None
    assert found.block == 2 and found.box == (0.1, 0.2, 0.7, 0.35)


def test_table_kind_is_kept_and_other_pages_are_not_searched() -> None:
    table = DOC.find_block(2, "단계 | 기한")
    assert table is not None and table.kind == "table"
    assert DOC.find_block(2, "이관한다.") is None


def test_not_found_or_empty_excerpt_gives_none() -> None:
    assert DOC.find_block(1, "필요하면 관계 부서와 협의한다.") is None
    assert DOC.find_block(1, "   ") is None
    assert HandoverDocument().find_block(1, "이관한다.") is None
