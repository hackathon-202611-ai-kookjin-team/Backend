"""쪽 제출물 도메인: 상자 앵커 검증, 상자 탭 채점, 과제 규칙, 시연 프로필."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.assignment import Assignment
from app.domain.demo_script import DemoProfile
from app.domain.errors import AnchorNotFoundError, InvalidAssignmentError, InvalidTapSelectionError
from app.domain.exam import ExamMode
from app.domain.session import DemoScenario, SessionMode
from app.domain.submission import (
    BlockKind,
    MaterialKind,
    Page,
    PageBlock,
    RegionAnchor,
    SourceKind,
    SourceRef,
    Submission,
    normalize_box,
)
from app.domain.tap import TapChoice, TapChoiceKind, TapTask
from tests.conftest import load_sample, make_session


def pages_submission() -> Submission:
    blocks = (
        PageBlock(1, 1, BlockKind.TEXT, (0.1, 0.05, 0.9, 0.1), "보고서 제목", "1쪽 제목"),
        PageBlock(
            1, 2, BlockKind.TABLE, (0.1, 0.2, 0.9, 0.4), "진단 | 근거\n기도청결 | 객담", "1쪽 표 1"
        ),
        PageBlock(1, 3, BlockKind.FIGURE, (0.2, 0.5, 0.8, 0.8), "", "1쪽 그림 1"),
    )
    return Submission(
        title="보고서",
        source=SourceRef(kind=SourceKind.PDF, label="r.pdf"),
        material=MaterialKind.PAGES,
        chunks=(),
        sheets=(Page(1, 595.3, 841.9, blocks, "key-1"),),
    )


def test_region_anchor_is_resolved_from_a_real_block() -> None:
    submission = pages_submission()
    anchor = submission.resolve_region_anchor(1, 2)
    assert anchor == RegionAnchor(
        page=1,
        block=2,
        region_kind=BlockKind.TABLE,
        box=(0.1, 0.2, 0.9, 0.4),
        label="1쪽 표 1",
        excerpt="진단 | 근거\n기도청결 | 객담",
    )
    assert anchor.short_label() == "1쪽 표 1"
    assert submission.anchor_text(submission.resolve_region_anchor(1, 3)) == "1쪽 그림 1"
    with pytest.raises(AnchorNotFoundError):
        submission.resolve_region_anchor(1, 9)
    with pytest.raises(AnchorNotFoundError):
        submission.resolve_region_anchor(2, 1)
    assert submission.sheets[0].aspect == pytest.approx(1.4143, abs=1e-3)


def test_normalize_box_clamps_and_rejects_empty_boxes() -> None:
    assert normalize_box([0.9, -0.1, 0.1, 1.2]) == (0.1, 0.0, 0.9, 1.0)
    with pytest.raises(AnchorNotFoundError):
        normalize_box([0.3, 0.3, 0.3, 0.5])
    with pytest.raises(AnchorNotFoundError):
        normalize_box([0.1, 0.2, 0.3])


def test_region_tap_task_grades_block_ids_and_carries_boxes() -> None:
    task = TapTask(
        prompt="'객담'을 적은 곳을 눌러 보세요",
        time_limit_sec=8,
        choice_kind=TapChoiceKind.REGION,
        choices=(
            TapChoice("1-2", "1쪽 표 1", "진단", page=1, box=(0.1, 0.2, 0.9, 0.4)),
            TapChoice("1-3", "1쪽 그림 1", "", page=1, box=(0.2, 0.5, 0.8, 0.8)),
        ),
        correct=frozenset({"1-2"}),
    )
    assert task.grade(("1-2",), 3_000).is_correct
    late = task.grade(("1-2",), 9_500)
    assert late.timed_out and not late.is_correct
    assert not task.grade(("1-3",), 2_000).is_correct
    with pytest.raises(InvalidTapSelectionError):
        task.grade(("2-1",), 1_000)


def test_assignment_needs_two_to_four_goals_and_a_title() -> None:
    def make(goals: list[str], title: str = "과제") -> Assignment:
        return Assignment.create(
            assignment_id="a1",
            course="성인간호학실습",
            title=title,
            instructions="안내문",
            goals=goals,
            exam_mode=ExamMode.VOICE_ONLY,
            mode=SessionMode.DEMO,
            created_at=datetime(2026, 11, 26, tzinfo=UTC),
        )

    assignment = make(["  첫째를   설명할 수 있다", "둘째를 설명할 수 있다", ""])
    assert assignment.goals == ("첫째를 설명할 수 있다", "둘째를 설명할 수 있다")
    assert assignment.goal(1) == "둘째를 설명할 수 있다" and assignment.goal(5) is None
    assert make(["하나뿐"]).goals == ("하나뿐",)  # 루브릭 기준은 1~4개
    with pytest.raises(InvalidAssignmentError):
        make([])
    with pytest.raises(InvalidAssignmentError):
        make(["a", "b", "c", "d", "e"])
    with pytest.raises(InvalidAssignmentError):
        make(["a", "b"], title="  ")


def test_demo_profile_follows_scenario_unless_set_per_question() -> None:
    session = make_session(mode=SessionMode.DEMO)
    qid = session.questions[0].question.id
    assert session.profile_for(qid) is None
    session.scenario = DemoScenario.RELAYED
    assert session.profile_for(qid) is DemoProfile.RELAYED
    session.scenario = DemoScenario.HONEST
    assert session.profile_for(qid) is DemoProfile.STRONG
    session.questions[0].demo_profile = DemoProfile.WEAK
    assert session.profile_for(qid) is DemoProfile.WEAK
    assert load_sample("word-count").material is MaterialKind.CODE
