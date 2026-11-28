"""루브릭 기준·출제 틀: 검증, 예전 goals 하위 호환, 규칙 검수 표시, 초안 맞추기."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.application.blueprints import fit_to_criteria
from app.domain.assignment import Assignment
from app.domain.errors import InvalidAssignmentError
from app.domain.exam import ExamMode
from app.domain.question import QuestionDraft
from app.domain.rubric import (
    ALIGNMENT_FLAG,
    Blueprint,
    Criterion,
    Focus,
    Lens,
    LevelDescriptors,
    ReviewMode,
    avoid_terms,
    criterion_from_mapping,
    review_flags,
)
from app.domain.session import SessionMode
from app.domain.submission import BlockKind, CodeAnchor, RegionAnchor
from app.domain.tap import TapChoice, TapChoiceKind, TapTask

NOW = datetime(2026, 11, 26, tzinfo=UTC)


def region(kind: BlockKind, block: int = 1) -> RegionAnchor:
    return RegionAnchor(
        page=1,
        block=block,
        region_kind=kind,
        box=(0.1, 0.1, 0.9, 0.2),
        label=f"1쪽 상자 {block}",
        excerpt="",
    )


def draft(
    anchor: RegionAnchor, goal: int | None, prompt: str = "왜 그렇게 했나요?"
) -> QuestionDraft:
    tap = TapTask(
        prompt="눌러 보세요",
        time_limit_sec=8,
        choice_kind=TapChoiceKind.REGION,
        choices=(
            TapChoice(id="1-1", label="a", text="a"),
            TapChoice(id="1-2", label="b", text="b"),
        ),
        correct=frozenset({"1-2"}),
    )
    return QuestionDraft(
        prompt=prompt,
        topic="t",
        intent="i",
        anchor=anchor,
        concepts=(),
        tap_task=tap,
        goal_index=goal,
    )


def make(criteria: tuple[Criterion, ...] = (), goals: tuple[str, ...] = ()) -> Assignment:
    return Assignment.create(
        assignment_id="a",
        course="c",
        title="과제",
        instructions="안내문",
        exam_mode=ExamMode.VOICE_ONLY,
        mode=SessionMode.DEMO,
        created_at=NOW,
        criteria=criteria,
        goals=goals,
    )


def test_criteria_count_and_reindex() -> None:
    one = make(criteria=(Criterion.of(7, "하나를 설명할 수 있다"),))
    assert one.goals == ("하나를 설명할 수 있다",) and one.criteria[0].index == 0
    assert one.review_mode is ReviewMode.AUTO
    with pytest.raises(InvalidAssignmentError):
        make(criteria=tuple(Criterion.of(i, f"기준 {i}") for i in range(5)))
    with pytest.raises(InvalidAssignmentError):
        Criterion.of(0, "   ")
    with pytest.raises(InvalidAssignmentError):
        LevelDescriptors.of(understood="가" * 301)


def test_goals_only_request_becomes_empty_criteria() -> None:
    a = make(goals=("첫째를 설명할 수 있다", " 둘째를   설명할 수 있다 "))
    assert a.goals == ("첫째를 설명할 수 있다", "둘째를 설명할 수 있다")
    assert all(c.levels.is_empty and c.blueprint == Blueprint() for c in a.criteria)
    assert a.criterion(1) is not None and a.goal(1) == "둘째를 설명할 수 있다"


def test_revised_keeps_identity_and_applies_new_values() -> None:
    a = make(goals=("하나",))
    b = a.revised(
        course="새",
        title="새 과제",
        instructions="새 안내",
        criteria=(Criterion.of(0, "둘"), Criterion.of(1, "셋")),
        exam_mode=ExamMode.CLASSROOM,
        review_mode=ReviewMode.REVIEW,
    )
    assert (b.id, b.created_at, b.mode) == (a.id, a.created_at, a.mode)
    assert b.goals == ("둘", "셋") and b.review_mode is ReviewMode.REVIEW


def test_review_flags_focus_avoid_and_fixed() -> None:
    criterion = Criterion.of(
        0,
        "우선순위",
        blueprint=Blueprint.of(focus=Focus.TABLE, avoid="약물 용량 계산은 묻지 않는다"),
    )
    assert avoid_terms(criterion.blueprint.avoid) == ["약물", "용량", "계산"]
    assert review_flags("근거가 된 자료는?", region(BlockKind.TABLE), criterion) == ()
    flags = review_flags("항생제 용량을 계산하면?", region(BlockKind.FIGURE), criterion)
    assert any("표가 아닌" in f for f in flags)
    assert any("'용량 계산'" in f for f in flags)
    fixed = Criterion.of(0, "t", blueprint=Blueprint.of(fixed_question="그대로 물어요"))
    assert review_flags("그대로 물어요", region(BlockKind.TEXT), fixed) == ()
    assert review_flags("바꿔서 물어요", region(BlockKind.TEXT), fixed) == ("고정 질문과 다름",)
    code = Criterion.of(0, "t", blueprint=Blueprint.of(focus=Focus.CODE))
    anchor = CodeAnchor(path="a.py", line_start=1, line_end=1, highlight_line=1, snippet=())
    assert review_flags("왜?", anchor, code) == ()
    assert review_flags("왜?", region(BlockKind.TEXT), None) == ()


def test_fit_to_criteria_pairs_by_goal_then_focus_and_applies_blueprint() -> None:
    criteria = (
        Criterion.of(0, "a", blueprint=Blueprint.of(focus=Focus.FIGURE, lens=Lens.PROCESS)),
        Criterion.of(1, "b", blueprint=Blueprint.of(fixed_question="모두에게 같은 질문")),
    )
    drafts = [
        draft(region(BlockKind.TEXT, 2), goal=1),
        draft(region(BlockKind.FIGURE, 3), goal=None),
        draft(region(BlockKind.TABLE, 4), goal=None),
    ]
    fitted = fit_to_criteria(drafts, criteria)
    assert [d.anchor for d, _ in fitted] == [region(BlockKind.FIGURE, 3), region(BlockKind.TEXT, 2)]
    first, second = fitted[0][0], fitted[1][0]
    assert first.lens is Lens.PROCESS and first.goal_index == 0 and first.flags == ()
    assert second.prompt == "모두에게 같은 질문" and second.goal_index == 1
    assert len(fit_to_criteria(drafts[1:2], criteria)) == 1  # 모자라면 짝지은 데까지


def test_fit_to_criteria_flags_a_question_borrowed_from_another_criterion() -> None:
    criteria = (
        Criterion.of(0, "a", blueprint=Blueprint.of(focus=Focus.TABLE)),
        Criterion.of(1, "b", blueprint=Blueprint.of(focus=Focus.FIGURE)),
        Criterion.of(2, "c"),
    )
    # 생성기가 기준 0용 후보만 둘 내고 기준 1·2용은 내지 못했다
    drafts = [draft(region(BlockKind.TABLE, 2), goal=0), draft(region(BlockKind.TABLE, 3), goal=0)]
    fitted = fit_to_criteria([*drafts, draft(region(BlockKind.TEXT, 4), goal=None)], criteria)
    own, borrowed, loose = (d for d, _ in fitted)
    assert own.flags == ()
    assert ALIGNMENT_FLAG in borrowed.flags and borrowed.goal_index == 1  # 표시하고 쓴다
    assert borrowed.anchor == region(BlockKind.TABLE, 3)
    assert loose.flags == ()  # 겨냥이 없던 초안이 focus(any)에 맞으면 그대로


def test_generator_self_check_flags_are_kept() -> None:
    criterion = Criterion.of(0, "a")
    flagged = replace(draft(region(BlockKind.TEXT), 0), flags=("기준과 무관함",))
    assert fit_to_criteria([flagged], (criterion,))[0][0].flags == ("기준과 무관함",)


def test_criterion_from_mapping() -> None:
    c = criterion_from_mapping(
        2,
        {
            "title": "근거를 댈 수 있다",
            "levels": {"understood": "u", "partial": "p", "not_explained": "n"},
            "blueprint": {"ask": "묻는다", "lens": "근거", "focus": "table", "avoid": ""},
        },
    )
    assert c.index == 2 and c.blueprint.lens is Lens.EVIDENCE and c.blueprint.focus is Focus.TABLE
    assert c.levels.partial == "p" and c.blueprint.fixed_question is None
    with pytest.raises(InvalidAssignmentError):
        criterion_from_mapping(0, {"title": "t", "blueprint": {"focus": "poster"}})
