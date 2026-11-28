"""넘겨줘 문서의 글 블록에서 질문이 짚을 곳 찾기(띄어쓰기 무시, 이어진 블록 합치기).

handover_to_blocks 단위 테스트도 포함한다.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from app.domain.handover import (
    DocumentBlock,
    Handover,
    HandoverDocument,
    HandoverSentence,
    HandoverTask,
    Section,
    handover_to_blocks,
)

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


# ── handover_to_blocks 단위 테스트 ────────────────────────────────────────


def _make_handover(*, approved: bool = False) -> Handover:
    h = Handover(
        id="h1",
        title="위반건축물 민원 인수인계",
        owner_name="한도윤",
        departure_date=date(2026, 12, 20),
        created_at=datetime(2026, 12, 3, 1, 0, tzinfo=UTC),
        owner_token="owner-tok",
        successor_token="succ-tok",
    )
    if approved:
        h.approved_at = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
    t1 = HandoverTask(id="t1", name="위반건축물 민원 접수", order=1)
    h.tasks.append(t1)
    s1 = HandoverSentence(
        id="s1", task_id="t1", section=Section.PROCEDURE, text="접수 후 3일 이내 이관한다."
    )
    h.sentences.append(s1)
    return h


def _types(blocks: list[dict]) -> list[str]:
    return [b["type"] for b in blocks]


def test_blocks_start_with_style_then_title() -> None:
    h = _make_handover()
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    assert blocks[0] == {
        "type": "style",
        "title": {"face": "나눔고딕", "size": 1600},
        "heading": {"face": "나눔고딕", "size": 1200},
        "body": {"face": "나눔고딕", "size": 1000},
        "margins_mm": 25,
    }
    assert blocks[1] == {"type": "title", "text": "인수인계서"}


def test_blocks_contain_draft_warning_when_not_approved() -> None:
    h = _make_handover(approved=False)
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    draft_blocks = [b for b in blocks if b.get("text") == "초안 — 전임자 승인 전"]
    assert draft_blocks, "승인 전 초안 경고 블록이 없습니다"
    assert draft_blocks[0]["bold"] is True


def test_blocks_no_draft_warning_when_approved() -> None:
    h = _make_handover(approved=True)
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    draft_blocks = [b for b in blocks if b.get("text") == "초안 — 전임자 승인 전"]
    assert not draft_blocks, "승인 후에 초안 경고가 있으면 안 됩니다"


def test_blocks_have_task_heading() -> None:
    h = _make_handover()
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    headings = [b for b in blocks if b["type"] == "heading"]
    assert any("위반건축물 민원 접수" in b["text"] for b in headings)


def test_blocks_have_no_answer_placeholder() -> None:
    """문장이 없는 칸은 '(아직 답 없음)' 불릿으로 채운다."""
    h = _make_handover()
    # t1에 procedure 외 나머지 칸은 비어 있다
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    empty_bullets = [b for b in blocks if b["type"] == "bullet" and b["text"] == "(아직 답 없음)"]
    assert empty_bullets, "빈 칸에 '(아직 답 없음)' 불릿이 없습니다"


def test_blocks_raw_sentence_has_suffix() -> None:
    h = _make_handover()
    h.sentences[0].raw = True
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    raw_bullets = [b for b in blocks if b["type"] == "bullet" and "(정리 안 됨)" in b["text"]]
    assert raw_bullets


def test_blocks_edited_sentence_has_suffix() -> None:
    h = _make_handover()
    h.sentences[0].edited = True
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    edited_bullets = [b for b in blocks if b["type"] == "bullet" and "(전임자 수정)" in b["text"]]
    assert edited_bullets


def test_blocks_changed_after_approval_has_suffix() -> None:
    h = _make_handover(approved=True)
    h.sentences[0].changed_after_approval = True
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    changed_bullets = [b for b in blocks if b["type"] == "bullet" and "(승인 후 바뀜)" in b["text"]]
    assert changed_bullets


def test_blocks_summary_table_has_correct_headers() -> None:
    h = _make_handover()
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    tables = [b for b in blocks if b["type"] == "table"]
    assert tables
    table = tables[0]
    rows = table["rows"]
    assert isinstance(rows, list) and len(rows) >= 1
    assert rows[0] == ["순서", "업무", "정리된 문장", "빈 칸"]
    assert table["roles"][0] == ["header", "header", "header", "header"]
