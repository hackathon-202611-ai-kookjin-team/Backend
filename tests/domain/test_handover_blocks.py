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


def _tables(blocks: list[dict]) -> list[dict]:
    return [b for b in blocks if b["type"] == "table"]


def _task_table(blocks: list[dict]) -> dict:
    """업무별 인수인계 사항의 첫 '구분 | 내용' 표."""
    return next(t for t in _tables(blocks) if t["rows"][0] == ["구분", "내용"])


def _content(blocks: list[dict], label: str) -> str:
    return next(row[1] for row in _task_table(blocks)["rows"] if row[0] == label)


def test_blocks_start_with_style_then_centered_title() -> None:
    blocks = handover_to_blocks(_make_handover(), date(2026, 12, 3))
    assert blocks[0]["type"] == "style"
    assert blocks[0]["body"]["size"] == 1000
    assert blocks[1] == {"type": "title", "text": "사 무 인 계 인 수 서", "align": "center"}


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


def test_basic_info_table_draft() -> None:
    blocks = handover_to_blocks(_make_handover(), date(2026, 12, 3))
    info = _tables(blocks)[0]
    assert info["rows"] == [
        ["업무", "위반건축물 민원 인수인계", "", ""],
        ["인계자", "한도윤", "인수자", ""],
        ["발령일", "2026. 12. 20.", "인계인수일", "승인 전"],
        ["작성일", "2026. 12. 3.", "상태", "초안(승인 전)"],
    ]
    assert info["roles"][0] == ["label", "text", "label", "text"]
    assert info["merges"] == [[0, 1, 0, 3]]


def test_basic_info_table_approved_shows_kst_date_and_status() -> None:
    blocks = handover_to_blocks(_make_handover(approved=True), date(2026, 12, 11))
    rows = _tables(blocks)[0]["rows"]
    assert rows[2][3] == "2026. 12. 10."
    assert rows[3][3] == "승인 완료"


def test_summary_table_has_headers_and_counts() -> None:
    blocks = handover_to_blocks(_make_handover(), date(2026, 12, 3))
    summary = _tables(blocks)[1]
    assert summary["rows"][0] == ["순번", "업무", "정리된 내용", "빈 칸"]
    assert summary["roles"][0] == ["header"] * 4
    assert summary["rows"][1] == ["1", "위반건축물 민원 접수", "1문장", "4칸"]
    assert {"type": "heading", "text": "1. 업무 현황", "keep_next": True} in blocks


def test_page_break_then_task_sections() -> None:
    blocks = handover_to_blocks(_make_handover(), date(2026, 12, 3))
    types = _types(blocks)
    brk = types.index("page_break")
    after = [b.get("text") for b in blocks[brk + 1 :] if b["type"] == "heading"]
    assert after[:2] == ["2. 업무별 인수인계 사항", "2-1. 위반건축물 민원 접수"]


def test_task_table_has_five_sections_in_order() -> None:
    blocks = handover_to_blocks(_make_handover(), date(2026, 12, 3))
    table = _task_table(blocks)
    labels = [row[0] for row in table["rows"][1:]]
    assert labels == ["절차", "예외와 판단 기준", "협의할 사람", "연간 일정", "자주 하는 실수"]
    assert table["roles"][1] == ["label", "text"]
    assert _content(blocks, "절차") == "• 접수 후 3일 이내 이관한다."


def test_blocks_have_no_answer_placeholder() -> None:
    """문장이 없는 칸은 '(아직 답 없음)'으로 채운다."""
    blocks = handover_to_blocks(_make_handover(), date(2026, 12, 3))
    assert _content(blocks, "협의할 사람") == "(아직 답 없음)"


def test_several_sentences_are_one_line_each() -> None:
    h = _make_handover()
    h.sentences.append(
        HandoverSentence(id="s2", task_id="t1", section=Section.PROCEDURE, text="없음(전임자 답)")
    )
    blocks = handover_to_blocks(h, date(2026, 12, 3))
    assert _content(blocks, "절차") == "• 접수 후 3일 이내 이관한다.\n• 없음(전임자 답)"


def test_blocks_raw_sentence_has_suffix() -> None:
    h = _make_handover()
    h.sentences[0].raw = True
    assert "(정리 안 됨)" in _content(handover_to_blocks(h, date(2026, 12, 3)), "절차")


def test_blocks_edited_sentence_has_suffix() -> None:
    h = _make_handover()
    h.sentences[0].edited = True
    assert "(전임자 수정)" in _content(handover_to_blocks(h, date(2026, 12, 3)), "절차")


def test_blocks_changed_after_approval_has_suffix() -> None:
    h = _make_handover(approved=True)
    h.sentences[0].changed_after_approval = True
    assert "(승인 후 바뀜)" in _content(handover_to_blocks(h, date(2026, 12, 3)), "절차")


def test_closing_and_signature_table() -> None:
    blocks = handover_to_blocks(_make_handover(), date(2026, 12, 3))
    texts = [b.get("text") for b in blocks]
    assert "위와 같이 인계인수합니다." in texts
    assert "2026년 12월 3일" in texts
    sign = _tables(blocks)[-1]
    assert sign["rows"][0] == ["구분", "소속", "직위", "성명", "서명(인)"]
    assert [row[0] for row in sign["rows"][1:]] == ["인계자", "인수자", "입회자"]
    assert sign["rows"][1][3] == "한도윤"
    assert blocks[-1]["type"] == "meta" and blocks[-1]["align"] == "right"
