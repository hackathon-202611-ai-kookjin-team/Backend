"""넘겨줘 도메인 규칙: 완성일, 단계, 날짜 배분, 미루기, 꼬리질문 횟수, 빈칸, 승인, 토큰."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from app.domain.errors import InvalidTransitionError
from app.domain.handover import (
    AlreadyStartedError,
    DepartureTooSoonError,
    GapsRemainError,
    Handover,
    HandoverQuestion,
    HandoverSentence,
    HandoverTask,
    InvalidHandoverError,
    NoTasksError,
    Phase,
    QuestionKind,
    QuestionStatus,
    Role,
    Section,
    Turn,
    check_departure,
    is_none_answer,
)

DAY1 = date(2026, 12, 3)
NOW = datetime(2026, 12, 3, 1, tzinfo=UTC)


def make_handover(*, tasks: int = 2, per_day: int = 4) -> Handover:
    handover = Handover(
        id="h1",
        title="자리",
        owner_name="한도윤",
        departure_date=DAY1 + timedelta(days=12),
        owner_token="own",
        successor_token="succ",
        questions_per_day=per_day,
    )
    handover.tasks = [
        HandoverTask(id=f"t{i}", name=f"업무{i}", order=i) for i in range(1, tasks + 1)
    ]
    return handover


def questions(handover: Handover, count: int) -> list[HandoverQuestion]:
    made = []
    for i in range(count):
        qid = handover.new_id("q")
        made.append(
            HandoverQuestion(
                id=qid,
                task_id="t1",
                order=i,
                turns=[Turn(id=f"{qid}-t1", prompt=f"질문{i}")],
            )
        )
    return made


def dates(handover: Handover) -> list[date | None]:
    return [q.scheduled_date for q in handover.queue_by_order()]


def started(count: int = 10, per_day: int = 4) -> Handover:
    handover = make_handover(per_day=per_day)
    handover.start(questions(handover, count), DAY1)
    return handover


def test_complete_by_is_three_days_before_departure() -> None:
    handover = make_handover()
    assert handover.complete_by == date(2026, 12, 12)


def test_departure_needs_at_least_one_interview_day() -> None:
    check_departure(DAY1 + timedelta(days=4), DAY1)
    with pytest.raises(DepartureTooSoonError):
        check_departure(DAY1 + timedelta(days=3), DAY1)


def test_phases_follow_the_table() -> None:
    handover = make_handover()
    assert handover.phase(DAY1) is Phase.SETUP
    assert handover.day_index(DAY1) == 0
    handover.start(questions(handover, 6), DAY1)
    assert handover.phase(DAY1) is Phase.INTERVIEW
    assert handover.day_index(DAY1 + timedelta(days=2)) == 3
    # 완성일에 닿으면 남은 질문이 있어도 승인 단계
    assert handover.phase(date(2026, 12, 12)) is Phase.REVIEW
    # 모든 질문을 마쳐도 승인 단계
    for q in handover.questions:
        q.status = QuestionStatus.ANSWERED
    assert handover.phase(DAY1) is Phase.REVIEW
    handover.approve(accept_gaps=True, now=NOW)
    assert handover.phase(DAY1) is Phase.PREVIEW
    assert handover.phase(date(2026, 12, 15)) is Phase.MOVED


def test_start_distributes_four_a_day_in_order() -> None:
    handover = started(10)
    assert (
        dates(handover)
        == [DAY1] * 4 + [DAY1 + timedelta(days=1)] * 4 + [DAY1 + timedelta(days=2)] * 2
    )
    plan = handover.plan(DAY1)
    assert (plan.total_questions, plan.days, plan.finish_date) == (10, 3, DAY1 + timedelta(days=2))


def test_start_keeps_dates_given_by_the_question_writer() -> None:
    handover = make_handover()
    made = questions(handover, 2)
    made[0].scheduled_date = DAY1
    made[1].scheduled_date = DAY1 + timedelta(days=4)
    handover.start(made, DAY1)
    assert dates(handover) == [DAY1, DAY1 + timedelta(days=4)]


def test_start_needs_tasks_and_happens_once() -> None:
    with pytest.raises(NoTasksError):
        make_handover(tasks=0).start([], DAY1)
    handover = started(2)
    with pytest.raises(AlreadyStartedError):
        handover.start([], DAY1)


def test_plan_change_redistributes_from_tomorrow() -> None:
    handover = started(10)
    handover.change_plan(2, DAY1)
    tomorrow = DAY1 + timedelta(days=1)
    assert (
        dates(handover)
        == [DAY1] * 4
        + [tomorrow] * 2
        + [tomorrow + timedelta(days=1)] * 2
        + [tomorrow + timedelta(days=2)] * 2
    )
    with pytest.raises(InvalidHandoverError):
        handover.change_plan(11, DAY1)


def test_unanswered_questions_move_to_the_front_of_the_next_day() -> None:
    handover = started(10)
    first = handover.queue_by_order()
    first[0].status = QuestionStatus.ANSWERED
    first[1].status = QuestionStatus.ANSWERED
    tomorrow = DAY1 + timedelta(days=1)
    assert handover.roll_over(tomorrow)
    today = handover.questions_on(tomorrow)
    assert [q.id for q in today] == [first[2].id, first[3].id, first[4].id, first[5].id]
    assert first[0].scheduled_date == DAY1  # 답한 것은 그날에 남는다
    assert not handover.roll_over(tomorrow)  # 다시 불러도 그대로


def test_successor_question_goes_first_today() -> None:
    handover = started(4)
    extra = HandoverQuestion(id="q99", task_id="t1", kind=QuestionKind.SUCCESSOR)
    handover.put_first_today(extra, DAY1)
    assert handover.questions_on(DAY1)[0].id == "q99"
    assert handover.progress() == 0  # 후임자 질문은 진행률에 넣지 않는다


def test_follow_ups_are_at_most_two_and_quote_the_last_answer() -> None:
    handover = started(1)
    question = handover.questions[0]
    question.turns[0].transcript = "보통은 건축과로 보내요."
    with pytest.raises(InvalidTransitionError):
        question.add_follow_up("'대체로'라고 하셨는데…", "대체로")  # 직전 답에 없는 인용
    question.add_follow_up("'보통은'이라고 하셨는데…", "보통은")
    question.turns[-1].transcript = "그때그때 달라요."
    question.add_follow_up("'그때그때'라고 하셨는데…", "그때그때")
    question.turns[-1].transcript = "보통은 그래요."
    assert not question.can_follow_up()
    with pytest.raises(InvalidTransitionError):
        question.add_follow_up("'보통은'…", "보통은")
    assert [t.id for t in question.turns] == ["q1-t1", "q1-t2", "q1-t3"]


@pytest.mark.parametrize("text", ["없어요", "없습니다.", "딱히 없어요!", "아니요, 특별히 없습니다"])
def test_none_answers(text: str) -> None:
    assert is_none_answer(text)


@pytest.mark.parametrize("text", ["보통은 없어요", "건설과로 넘겨요", "없는 경우는 드물어요"])
def test_not_none_answers(text: str) -> None:
    assert not is_none_answer(text)


def test_gaps_and_approval_rules() -> None:
    handover = started(2)
    assert handover.gaps("t1") == list(Section)
    handover.sentences.append(
        HandoverSentence(id="s1", task_id="t1", section=Section.EXCEPTIONS, text="예외")
    )
    assert Section.EXCEPTIONS not in handover.gaps("t1")
    with pytest.raises(GapsRemainError) as caught:
        handover.approve(accept_gaps=False, now=NOW)
    assert set(caught.value.gaps) == {"t1", "t2"}
    assert "exceptions" not in caught.value.gaps["t1"]
    handover.approve(accept_gaps=True, now=NOW)
    assert handover.approved_at == NOW


def test_cannot_approve_before_starting() -> None:
    with pytest.raises(InvalidTransitionError):
        make_handover().approve(accept_gaps=True, now=NOW)


def test_edit_keeps_the_first_original_and_marks_changes_after_approval() -> None:
    sentence = HandoverSentence(id="s1", text="AI 문장", raw=True)
    sentence.edit("고친 문장", approved=False)
    sentence.edit("다시 고친 문장", approved=True)
    assert (sentence.text, sentence.original_text) == ("다시 고친 문장", "AI 문장")
    assert sentence.edited and not sentence.raw and sentence.changed_after_approval


def test_token_roles() -> None:
    handover = make_handover()
    assert handover.role_for("own") is Role.OWNER
    assert handover.role_for("succ") is Role.SUCCESSOR
    assert handover.role_for("other") is None
    assert handover.role_for("") is None
