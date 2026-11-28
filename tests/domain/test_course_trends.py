"""수업 단위 보기의 순수 계산: 낱말 찾기, 눈여겨볼 학생, 자주 막힌 곳, 수업 노트 규칙."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.course_notes import (
    CourseNotes,
    EmphasisNote,
    InvalidCourseNoteError,
    StuckPlan,
)
from app.domain.course_trends import (
    AssignmentStuck,
    MissingAnswer,
    StudentTrend,
    WatchKind,
    count_said,
    course_stuck,
    keyword_said,
    watch_list,
)

NOW = datetime(2026, 11, 26, tzinfo=UTC)


def test_keyword_found_letter_for_letter_ignoring_case_and_spacing() -> None:
    assert keyword_said("심장 기능부터   봤어요", ["신장", "심장 기능"])
    assert keyword_said("SpO2가 91%", ["spo2"])
    assert keyword_said("체위  배액을 했어요", ["체위 배액"])
    assert not keyword_said("심박수를 봤어요", ["심장"])  # 비슷한 말이 아니라 글자 그대로
    assert not keyword_said("아무 말", [""])  # 빈 낱말은 찾지 않는다


def test_count_said_counts_students_not_mentions() -> None:
    transcripts = {"가": "심장 심장 심장", "나": "신장을 먼저", "다": "물을 늘려요"}
    assert count_said(transcripts, ["심장", "신장"]) == 2
    assert count_said({}, ["심장"]) == 0


def trend(name: str, *percents: float | None, checks: int = 0) -> StudentTrend:
    return StudentTrend(student_name=name, percents=tuple(percents), needs_check=checks)


def test_watch_kinds_and_their_facts() -> None:
    items = watch_list(
        [
            trend("오름", 30.0, 50.0, 70.0),
            trend("내림", 62.0, 40.0, 15.0),
            trend("급락", 50.0, 90.0, 50.0),
            trend("확인", 50.0, 50.0, 50.0, checks=2),
            trend("평탄", 50.0, 50.0, 50.0, checks=1),
            trend("빈칸", 90.0, None, 10.0),  # 직전 과제 값이 없으면 dropped도 아니다
        ]
    )
    assert [(i.student_name, i.kind) for i in items] == [
        ("내림", WatchKind.FALLING),
        ("급락", WatchKind.DROPPED),
        ("확인", WatchKind.CHECKS),
        ("오름", WatchKind.RISING),
    ]
    assert items[0].label_ko == "세 번 이어서 내려갔어요"
    assert items[1].label_ko == "이번 과제에서 크게 내려갔어요"
    assert items[2].label_ko == "대면 확인 권장이 두 번 있었어요"
    assert items[3].label_ko == "꾸준히 올랐어요"
    assert items[0].percents == (62.0, 40.0, 15.0)


def test_watch_uses_the_latest_three_and_needs_all_values() -> None:
    assert watch_list([trend("a", 10.0, None, 50.0, 40.0, 30.0)])[0].kind is WatchKind.FALLING
    assert watch_list([trend("b", None, 40.0, 30.0)]) == []  # 셋 중 하나가 비면 이어서가 아니다
    assert watch_list([trend("c", 40.0, 30.0)]) == []  # 두 과제뿐(30점 이하로 내려감)
    # 정확히 30점 내려간 것은 "넘게"가 아니다
    assert watch_list([trend("d", 80.0, 50.0)]) == []
    assert watch_list([trend("e", 80.5, 50.0)])[0].kind is WatchKind.DROPPED


def test_watch_lists_each_student_once_and_at_most_five() -> None:
    # 내려가면서 대면 확인 권장도 두 번 — falling 한 번만
    once = watch_list([trend("a", 90.0, 60.0, 10.0, checks=3)])
    assert [(i.student_name, i.kind) for i in once] == [("a", WatchKind.FALLING)]
    many = watch_list(
        [trend(f"s{i}", 10.0, 20.0, 20.0 + i) for i in range(1, 8)] + [trend("x", 90.0, 50.0, 10.0)]
    )
    assert len(many) == 5
    assert many[0].student_name == "x"
    assert [i.student_name for i in many[1:]] == ["s7", "s6", "s5", "s4"]  # 많이 오른 순


def stuck(aid: str, total: int, *rows: tuple[str, int, tuple[str, ...]]) -> AssignmentStuck:
    return AssignmentStuck(
        assignment_id=aid,
        title=f"과제 {aid}",
        total=total,
        missing=tuple(MissingAnswer(name, index, concepts) for name, index, concepts in rows),
    )


def test_course_stuck_counts_same_letters_per_criterion_and_keeps_two_or_more() -> None:
    first = stuck(
        "a1",
        5,
        ("가", 0, ("근거 자료",)),
        ("나", 0, ("근거 자료", "기전")),
        ("다", 1, ("기전",)),  # 기준이 달라 각 기준에서 1명뿐 → 남지 않는다
        ("라", 1, (" 수분 확인 ",)),
    )
    second = stuck(
        "a2",
        4,
        ("가", 1, ("수분 확인",)),
        ("나", 1, ("수분 확인",)),
        ("다", 1, ("수분 확인",)),
        ("라", 0, ("근거 자료",)),
        ("마", 0, ("근거 자료",)),
    )
    rows = course_stuck([first, second])
    assert [r.concept for r in rows] == ["수분 확인", "근거 자료"]  # 가장 최근 과제의 사람 수 순
    water, basis = rows
    assert [(i.assignment_id, i.count, i.total) for i in water.items] == [("a2", 3, 4)]
    assert [(i.assignment_id, i.count, i.total) for i in basis.items] == [
        ("a1", 2, 5),
        ("a2", 2, 4),
    ]


def test_course_stuck_keeps_eight() -> None:
    rows = [
        ("x", 0, tuple(f"개념{i}" for i in range(10))),
        ("y", 0, tuple(f"개념{i}" for i in range(10))),
    ]
    assert len(course_stuck([stuck("a", 2, *rows)])) == 8
    assert course_stuck([]) == []


def test_emphasis_note_rules() -> None:
    note = EmphasisNote.create(
        note_id="n1",
        text="  수분을 늘리기 전에는 심장과 신장 기능부터 본다. ",
        keywords=[" 심장 ", "신장", "심장"],
        source="8주차 강의",
        created_at=NOW,
    )
    assert note.text == "수분을 늘리기 전에는 심장과 신장 기능부터 본다."
    assert note.keywords == ("심장", "신장")
    for bad in (
        {"text": " "},
        {"text": "가" * 201},
        {"keywords": []},
        {"keywords": ["가"] * 0 + [f"{i}" for i in range(6)]},
        {"keywords": ["가" * 21]},
        {"keywords": ["  "]},
        {"source": "가" * 61},
    ):
        args = {"text": "강조", "keywords": ["낱말"], "source": ""} | bad
        with pytest.raises(InvalidCourseNoteError):
            EmphasisNote.create(note_id="x", created_at=NOW, **args)  # type: ignore[arg-type]


def test_course_notes_plans_and_reseeding_keep_hand_made_notes() -> None:
    mine = EmphasisNote.create(
        note_id="m", text="교수가 쓴 것", keywords=["가"], source="", created_at=NOW
    )
    old_demo = EmphasisNote.create(
        note_id="d1", text="예전 시연", keywords=["나"], source="", created_at=NOW, demo_seed=True
    )
    new_demo = EmphasisNote.create(
        note_id="d2", text="새 시연", keywords=["다"], source="", created_at=NOW, demo_seed=True
    )
    notes = CourseNotes.empty(" 수업 ").with_emphasis(old_demo).with_emphasis(mine)
    notes = notes.with_plan("개념 가", StuckPlan.NEXT).with_plan("개념 나", StuckPlan.DONE)
    assert notes.course == "수업"
    assert notes.plan_for(" 개념 가 ") is StuckPlan.NEXT
    reseeded = notes.reseeded(
        CourseNotes(course="수업", emphasis=(new_demo,), stuck_plans={"개념 가": "done"})
    )
    assert [n.id for n in reseeded.emphasis] == ["m", "d2"]
    assert reseeded.plan_for("개념 가") is StuckPlan.DONE
    assert reseeded.plan_for("개념 나") is StuckPlan.DONE
    cleared = reseeded.with_plan("개념 가", None).without_emphasis("m")
    assert cleared.plan_for("개념 가") is None and [n.id for n in cleared.emphasis] == ["d2"]
    with pytest.raises(InvalidCourseNoteError):
        notes.with_plan("  ", StuckPlan.NEXT)
