from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.domain.answer import RERECORD_LABEL, AnswerChannel, AnswerRules, TurnKind
from app.domain.assessment import QuestionAssessment, QuestionEvaluation, Report, Verdict
from app.domain.errors import (
    AnswerTooLongError,
    AttemptLimitExceededError,
    EmptyAnswerError,
    InvalidSessionError,
    InvalidTapSelectionError,
    InvalidTransitionError,
    QuestionLockedError,
    QuestionOutOfOrderError,
    ReportNotReadyError,
    SessionCompletedError,
    SessionNotReadyError,
    TapAlreadyRecordedError,
    TurnNotAnswerableError,
    TurnNotFoundError,
)
from app.domain.integrity import FaceCheckStatus, IntegrityReport
from app.domain.question import Question
from app.domain.session import (
    QUESTION_TRANSITIONS,
    DemoScenario,
    QuestionStatus,
    Session,
    SessionMode,
    SessionStatus,
)
from tests.conftest import make_session

NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


def answer(
    session: Session,
    qid: str,
    turn_id: str,
    text: str = "딕셔너리는 해시로 바로 찾아요",
    *,
    follow_up: str | None = None,
    duration: float = 20.0,
):
    return session.record_turn_answer(
        qid,
        turn_id,
        transcript=text,
        duration_sec=duration,
        channel=AnswerChannel.VOICE,
        recorded_at=NOW,
        next_follow_up_prompt=follow_up,
    )


def finish_question(session: Session, qid: str) -> None:
    item = session.progress(qid)
    _, follow = answer(session, qid, item.main_turn.id, follow_up="방금 말씀하신 '해시'는요?")
    assert follow is not None
    answer(session, qid, follow.id, "키를 해시해서 위치를 바로 계산해요")


def complete(session: Session) -> None:
    assessment = QuestionAssessment(
        verdict=Verdict.PARTIAL,
        summary="요약",
        evidence_quotes=(),
        concepts_explained=(),
        concepts_missing=(),
        main_coverage=0.5,
        follow_up_coverage=0.5,
    )
    report = Report(
        created_at=NOW,
        evaluations=tuple(
            QuestionEvaluation(question_id=q.question.id, assessment=assessment)
            for q in session.questions
        ),
        integrity=IntegrityReport(questions=()),
    )
    session.complete(report, NOW)


class TestStart:
    def test_opens_three_questions_with_a_main_turn_each(self) -> None:
        session = make_session()
        assert session.status is SessionStatus.IN_PROGRESS
        assert [q.question.order for q in session.questions] == [1, 2, 3]
        for item in session.questions:
            assert item.status is QuestionStatus.PENDING
            assert len(item.turns) == 1
            assert item.main_turn.kind is TurnKind.MAIN
            assert item.main_turn.time_limit_sec == 90

    def test_rejects_blank_name_and_wrong_question_count(self) -> None:
        session = make_session()
        questions: list[Question] = [q.question for q in session.questions]
        with pytest.raises(InvalidSessionError):
            Session.start(
                session_id="x",
                student_name="  ",
                submission=session.submission,
                questions=questions,
                rules=AnswerRules(),
                mode=SessionMode.LIVE,
                created_at=NOW,
            )
        with pytest.raises(InvalidSessionError):
            Session.start(
                session_id="x",
                student_name="a",
                submission=session.submission,
                questions=questions[1:],  # 순서가 1부터가 아님
                rules=AnswerRules(),
                mode=SessionMode.LIVE,
                created_at=NOW,
            )

    def test_scenario_only_in_demo_mode(self) -> None:
        session = make_session()
        with pytest.raises(InvalidSessionError):
            Session.start(
                session_id="x",
                student_name="a",
                submission=session.submission,
                questions=[q.question for q in session.questions],
                rules=AnswerRules(),
                mode=SessionMode.LIVE,
                created_at=NOW,
                scenario=DemoScenario.RELAYED,
            )


class TestTurns:
    def test_main_answer_always_needs_a_follow_up(self) -> None:
        session = make_session()
        with pytest.raises(InvalidTransitionError):
            answer(session, "q1", "q1-t1", follow_up=None)

    def test_flow_main_then_one_follow_up_then_done(self) -> None:
        session = make_session()
        attempt, follow = answer(session, "q1", "q1-t1", follow_up="방금 말씀하신 '해시'는요?")
        assert attempt.number == 1
        assert follow is not None
        assert follow.kind is TurnKind.FOLLOW_UP
        assert follow.time_limit_sec == 60
        assert session.progress("q1").status is QuestionStatus.IN_PROGRESS
        answer(session, "q1", follow.id, "위치를 바로 계산해요")
        assert session.progress("q1").status is QuestionStatus.DONE
        assert session.current_question is session.progress("q2")

    def test_at_most_two_follow_ups(self) -> None:
        session = make_session()
        _, f1 = answer(session, "q1", "q1-t1", follow_up="꼬리1")
        assert f1 is not None
        _, f2 = answer(session, "q1", f1.id, "그냥요", follow_up="꼬리2")
        assert f2 is not None
        with pytest.raises(InvalidTransitionError):
            answer(session, "q1", f2.id, "모르겠어요", follow_up="꼬리3")
        answer(session, "q1", f2.id, "모르겠어요")
        assert session.progress("q1").is_done

    def test_cannot_answer_a_turn_that_does_not_exist(self) -> None:
        session = make_session()
        with pytest.raises(TurnNotFoundError):
            answer(session, "q1", "q1-t9")

    def test_questions_must_start_in_order(self) -> None:
        session = make_session()
        with pytest.raises(QuestionOutOfOrderError):
            answer(session, "q2", "q2-t1", follow_up="f")
        finish_question(session, "q1")
        answer(session, "q2", "q2-t1", follow_up="f")

    def test_time_limits_with_grace(self) -> None:
        session = make_session()
        with pytest.raises(AnswerTooLongError):
            answer(session, "q1", "q1-t1", follow_up="f", duration=93.5)
        _, follow = answer(session, "q1", "q1-t1", follow_up="f", duration=92.9)
        assert follow is not None
        with pytest.raises(AnswerTooLongError):
            answer(session, "q1", follow.id, duration=63.5)

    def test_empty_transcript_is_rejected(self) -> None:
        session = make_session()
        with pytest.raises(EmptyAnswerError):
            answer(session, "q1", "q1-t1", "   ", follow_up="f")


class TestRerecord:
    def test_rerecord_keeps_both_attempts_and_regenerates_the_pending_follow_up(self) -> None:
        session = make_session()
        _, first_follow = answer(session, "q1", "q1-t1", "음 잡음", follow_up="꼬리 A")
        assert first_follow is not None
        attempt, second_follow = answer(
            session, "q1", "q1-t1", "해시로 바로 찾아요", follow_up="꼬리 B"
        )
        item = session.progress("q1")
        assert attempt.number == 2
        assert attempt.label == RERECORD_LABEL
        assert [a.transcript for a in item.main_turn.attempts] == ["음 잡음", "해시로 바로 찾아요"]
        assert second_follow is not None
        assert second_follow.id != first_follow.id
        assert [t.prompt for t in item.turns] == [item.question.prompt, "꼬리 B"]
        with pytest.raises(TurnNotFoundError):
            answer(session, "q1", first_follow.id)

    def test_only_one_rerecord_per_question(self) -> None:
        session = make_session()
        answer(session, "q1", "q1-t1", follow_up="f")
        answer(session, "q1", "q1-t1", follow_up="f")
        with pytest.raises(AttemptLimitExceededError):
            answer(session, "q1", "q1-t1", follow_up="f")
        follow = session.progress("q1").pending_turn
        assert follow is not None
        answer(session, "q1", follow.id)
        with pytest.raises(AttemptLimitExceededError):
            answer(session, "q1", follow.id)

    def test_cannot_rerecord_an_earlier_turn(self) -> None:
        session = make_session()
        _, follow = answer(session, "q1", "q1-t1", follow_up="f")
        assert follow is not None
        answer(session, "q1", follow.id)
        with pytest.raises(TurnNotAnswerableError):
            answer(session, "q1", "q1-t1", follow_up="f")

    def test_cannot_rerecord_after_next_question_started(self) -> None:
        session = make_session()
        finish_question(session, "q1")
        last = session.progress("q1").turns[-1]
        answer(session, "q2", "q2-t1", follow_up="f")
        with pytest.raises(TurnNotAnswerableError):
            answer(session, "q1", last.id)

    def test_rerecord_of_last_turn_can_reopen_a_done_question(self) -> None:
        session = make_session()
        _, follow = answer(session, "q1", "q1-t1", follow_up="f1")
        assert follow is not None
        answer(session, "q1", follow.id, "좋은 답")
        assert session.progress("q1").status is QuestionStatus.DONE
        _, extra = answer(session, "q1", follow.id, "그냥요", follow_up="f2")
        assert extra is not None
        assert session.progress("q1").status is QuestionStatus.IN_PROGRESS


class TestTap:
    def test_tap_is_graded_once(self) -> None:
        session = make_session()
        task = session.progress("q1").question.tap_task
        correct = tuple(sorted(task.correct))
        result = session.record_tap("q1", correct, 2_000)
        assert result.is_correct
        assert not result.timed_out
        with pytest.raises(TapAlreadyRecordedError):
            session.record_tap("q1", correct, 2_000)

    def test_tap_timeout_and_unknown_choice(self) -> None:
        session = make_session()
        task = session.progress("q1").question.tap_task
        result = session.record_tap("q1", tuple(task.correct), task.time_limit_sec * 1000 + 1_500)
        assert result.timed_out
        assert not result.is_correct
        with pytest.raises(InvalidTapSelectionError):
            make_session().record_tap("q1", ("99999",), 1_000)


class TestCompletion:
    def test_cannot_complete_with_unfinished_questions(self) -> None:
        session = make_session()
        finish_question(session, "q1")
        with pytest.raises(SessionNotReadyError):
            complete(session)

    def test_completed_session_is_frozen_but_accepts_professor_records(self) -> None:
        session = make_session()
        for qid in ("q1", "q2", "q3"):
            finish_question(session, qid)
        assert session.is_ready_to_complete
        complete(session)
        assert session.status is SessionStatus.COMPLETED
        with pytest.raises(SessionCompletedError):
            answer(session, "q1", "q1-t1")
        with pytest.raises(InvalidTransitionError):
            complete(session)

        session.record_judgment("q1", Verdict.UNDERSTOOD)
        assert session.reviewed_count == 1
        report = session.require_report()
        assessment = report.assessment_for("q1")
        assert assessment is not None
        assert assessment.verdict is Verdict.PARTIAL  # AI 판정은 그대로
        session.record_judgment("q1", None)
        assert session.reviewed_count == 0
        check = session.record_face_check(FaceCheckStatus.SCHEDULED, " 금요일 3시 ", NOW)
        assert check.note == "금요일 3시"

    def test_professor_records_require_a_report(self) -> None:
        session = make_session()
        with pytest.raises(ReportNotReadyError):
            session.record_judgment("q1", Verdict.UNDERSTOOD)
        with pytest.raises(ReportNotReadyError):
            session.require_report()


def test_transition_table_has_no_way_back_to_pending() -> None:
    for targets in QUESTION_TRANSITIONS.values():
        assert QuestionStatus.PENDING not in targets


def test_questions_editable_only_before_publication() -> None:
    preview = make_session()
    preview.preview = True
    assert preview.questions_editable
    answer(
        preview,
        preview.questions[0].question.id,
        preview.questions[0].main_turn.id,
        follow_up="왜요?",
    )
    assert not preview.questions_editable

    review = make_session()
    review.status = SessionStatus.AWAITING_REVIEW
    assert review.questions_editable
    review.open_for_answers()
    assert not review.questions_editable

    automatic = make_session()
    assert not automatic.questions_editable
    with pytest.raises(QuestionLockedError, match="학생에게 공개된 질문"):
        automatic.ensure_questions_editable()
    automatic.status = SessionStatus.COMPLETED
    assert not automatic.questions_editable
