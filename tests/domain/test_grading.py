"""채점 핵심: 배점 나누기, 채점 설정 검사, 판정 세부 조정, 점수 계산(교수 판정 × 배점)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.domain.assessment import QuestionAssessment, QuestionEvaluation, Report, Verdict
from app.domain.assignment import Assignment
from app.domain.errors import InvalidAssignmentError, InvalidJudgmentError
from app.domain.exam import ExamMode
from app.domain.grading import (
    GradingSettings,
    competition_ranks,
    effective_verdict,
    grade_for,
    ratio,
    score_session,
)
from app.domain.integrity import IntegrityReport
from app.domain.rubric import Criterion, check_criteria, even_weights
from app.domain.session import Session, SessionMode
from tests.conftest import make_session

NOW = datetime(2026, 11, 26, tzinfo=UTC)


def assignment(*weights: int | None, grading: GradingSettings | None = None) -> Assignment:
    return Assignment.create(
        assignment_id="a1",
        course="",
        title="과제",
        instructions="",
        criteria=[Criterion.of(i, f"기준 {i}", weight=w) for i, w in enumerate(weights)],
        exam_mode=ExamMode.VOICE_ONLY,
        mode=SessionMode.LIVE,
        created_at=NOW,
        grading=grading,
    )


def graded_session(*ai: Verdict, goals: tuple[int | None, ...] | None = None) -> Session:
    """질문마다 AI 제안(`ai`)이 붙은 끝난 세션. 질문 i는 기준 i를 겨냥한다."""
    session = make_session()
    session.questions = session.questions[: len(ai)]
    for i, item in enumerate(session.questions):
        goal = goals[i] if goals is not None else i
        item.question = replace(item.question, goal_index=goal)
    session.report = Report(
        created_at=NOW,
        evaluations=tuple(
            QuestionEvaluation(
                question_id=item.question.id,
                assessment=QuestionAssessment(
                    verdict=verdict,
                    summary="요약",
                    evidence_quotes=(),
                    concepts_explained=(),
                    concepts_missing=(),
                    main_coverage=0.5,
                    follow_up_coverage=None,
                ),
            )
            for item, verdict in zip(session.questions, ai, strict=True)
        ),
        integrity=IntegrityReport(questions=()),
    )
    return session


class TestWeights:
    @pytest.mark.parametrize(
        ("count", "expected"),
        [(1, [100]), (2, [50, 50]), (3, [34, 33, 33]), (4, [25, 25, 25, 25])],
    )
    def test_empty_weights_split_100_evenly(self, count: int, expected: list[int]) -> None:
        assert even_weights(count) == expected
        assert [c.weight for c in assignment(*([None] * count)).criteria] == expected

    def test_given_weights_are_kept(self) -> None:
        assert [c.weight for c in assignment(60, 30, 10).criteria] == [60, 30, 10]
        assert assignment(60, 30, 10).max_score == 100
        assert assignment(10, 10).max_score == 20

    def test_partial_weights_are_rejected(self) -> None:
        with pytest.raises(InvalidAssignmentError, match="모든 기준에 적거나 모두 비워"):
            assignment(60, None)

    @pytest.mark.parametrize("bad", [0, -5, 101])
    def test_out_of_range_weight_is_rejected(self, bad: int) -> None:
        with pytest.raises(InvalidAssignmentError):
            assignment(bad, 50)

    def test_goals_only_assignment_gets_even_weights(self) -> None:
        a = Assignment.create(
            assignment_id="a",
            course="",
            title="t",
            instructions="",
            goals=["하나", "둘", "셋"],
            exam_mode=ExamMode.VOICE_ONLY,
            mode=SessionMode.LIVE,
            created_at=NOW,
        )
        assert [c.weight for c in a.criteria] == [34, 33, 33]

    def test_old_saved_assignment_fills_weights(self) -> None:
        current = assignment(None, None, None)
        old = replace(current, criteria=tuple(replace(c, weight=0) for c in current.criteria))
        assert [c.weight for c in old.with_weights_filled().criteria] == [34, 33, 33]
        assert current.with_weights_filled() is current

    def test_revised_keeps_grading_and_reweights(self) -> None:
        a = assignment(None, None).with_grading(GradingSettings(partial_percent=40))
        revised = a.revised(
            course="",
            title="t",
            instructions="",
            criteria=check_criteria(
                (Criterion.of(0, "x", weight=70), Criterion.of(1, "y", weight=30))
            ),
            exam_mode=ExamMode.VOICE_ONLY,
            review_mode=a.review_mode,
        )
        assert revised.grading.partial_percent == 40
        assert [c.weight for c in revised.criteria] == [70, 30]


class TestGradingSettings:
    def test_defaults(self) -> None:
        assert assignment(None).grading == GradingSettings(50, 80, 50)

    @pytest.mark.parametrize(
        ("partial", "a", "b"),
        [(0, 80, 50), (100, 80, 50), (50, 50, 50), (50, 40, 60), (50, 101, 50), (50, 80, 0)],
    )
    def test_invalid_settings(self, partial: int, a: int, b: int) -> None:
        with pytest.raises(InvalidAssignmentError):
            assignment(None).with_grading(GradingSettings(partial, a, b))

    def test_edge_values_are_allowed(self) -> None:
        settings = GradingSettings(partial_percent=1, cut_a=100, cut_b=99)
        assert assignment(None).with_grading(settings).grading == settings


class TestRatioAndGrade:
    def test_ratio_by_verdict(self) -> None:
        settings = GradingSettings(partial_percent=60)
        assert ratio(Verdict.UNDERSTOOD, 0, settings) == 1.0
        assert ratio(Verdict.PARTIAL, 0, settings) == pytest.approx(0.6)
        assert ratio(Verdict.NOT_EXPLAINED, 0, settings) == 0.0

    def test_adjust_moves_a_tenth_and_is_clamped(self) -> None:
        settings = GradingSettings()
        assert ratio(Verdict.PARTIAL, 1, settings) == pytest.approx(0.6)
        assert ratio(Verdict.PARTIAL, -1, settings) == pytest.approx(0.4)
        assert ratio(Verdict.UNDERSTOOD, 1, settings) == 1.0
        assert ratio(Verdict.UNDERSTOOD, -1, settings) == pytest.approx(0.9)
        assert ratio(Verdict.NOT_EXPLAINED, -1, settings) == 0.0
        assert ratio(Verdict.NOT_EXPLAINED, 1, settings) == pytest.approx(0.1)

    def test_grade_boundaries(self) -> None:
        settings = GradingSettings(cut_a=80, cut_b=50)
        assert grade_for(80.0, settings) == "A"
        assert grade_for(79.9, settings) == "B"
        assert grade_for(50.0, settings) == "B"
        assert grade_for(49.9, settings) == "C"
        assert grade_for(100.0, settings) == "A"
        assert grade_for(0.0, settings) == "C"

    def test_competition_ranks(self) -> None:
        assert competition_ranks([70.0, 90.0, 90.0, 50.0]) == [3, 1, 1, 4]
        assert competition_ranks([10.0, 10.0, 10.0]) == [1, 1, 1]
        assert competition_ranks([]) == []


class TestJudgmentDetails:
    def test_adjust_and_comment(self) -> None:
        session = graded_session(Verdict.PARTIAL)
        qid = session.questions[0].question.id
        item = session.record_judgment(qid, Verdict.PARTIAL, 1, "  가래까지는 좋았어요. ")
        assert (item.professor_adjust, item.professor_comment) == (1, "가래까지는 좋았어요.")
        session.record_judgment(qid, Verdict.PARTIAL)  # 같은 판정 · adjust 없음 → 그대로
        assert (item.professor_adjust, item.professor_comment) == (1, "가래까지는 좋았어요.")
        session.record_judgment(qid, Verdict.UNDERSTOOD)  # 판정이 바뀜 → 조정만 0
        assert (item.professor_adjust, item.professor_comment) == (0, "가래까지는 좋았어요.")
        session.record_judgment(qid, Verdict.UNDERSTOOD, -1, "")
        assert (item.professor_adjust, item.professor_comment) == (-1, "")
        session.record_judgment(qid, Verdict.UNDERSTOOD, None, "한마디")
        session.record_judgment(qid, None)
        assert item.professor_verdict is None
        assert (item.professor_adjust, item.professor_comment) == (0, "")

    def test_invalid_adjust_and_long_comment(self) -> None:
        session = graded_session(Verdict.PARTIAL)
        qid = session.questions[0].question.id
        with pytest.raises(InvalidJudgmentError):
            session.record_judgment(qid, Verdict.PARTIAL, 2)
        with pytest.raises(InvalidJudgmentError):
            session.record_judgment(qid, Verdict.PARTIAL, None, "가" * 301)
        assert session.questions[0].professor_verdict is None  # 실패하면 아무것도 바뀌지 않는다


class TestScoreSession:
    def test_ai_suggestion_counts_until_professor_judges(self) -> None:
        a = assignment(50, 30, 20)
        session = graded_session(Verdict.UNDERSTOOD, Verdict.PARTIAL, Verdict.NOT_EXPLAINED)
        score = score_session(a, session)
        assert score is not None
        assert (score.value, score.max, score.percent, score.final) == (65.0, 100, 65.0, False)
        assert [x.points for x in score.answers] == [50.0, 15.0, 0.0]
        assert [x.criterion_index for x in score.answers] == [0, 1, 2]
        assert not any(x.by_professor for x in score.answers)

    def test_professor_verdict_overrides_ai_and_makes_it_final(self) -> None:
        a = assignment(50, 30, 20)
        session = graded_session(Verdict.UNDERSTOOD, Verdict.PARTIAL, Verdict.NOT_EXPLAINED)
        q = [item.question.id for item in session.questions]
        session.record_judgment(q[0], Verdict.UNDERSTOOD, -1)
        session.record_judgment(q[1], Verdict.PARTIAL, 1)
        assert score_session(a, session).final is False  # type: ignore[union-attr]
        session.record_judgment(q[2], Verdict.UNDERSTOOD)
        score = score_session(a, session)
        assert score is not None and score.final
        assert [x.points for x in score.answers] == [45.0, 18.0, 20.0]
        assert score.value == 83.0 and score.percent == 83.0
        third = score.answers[2]
        assert third.verdict is Verdict.UNDERSTOOD and third.ai_verdict is Verdict.NOT_EXPLAINED
        assert third.by_professor and third.adjust == 0 and third.weight == 20

    def test_uses_current_weights_and_partial_percent(self) -> None:
        session = graded_session(Verdict.PARTIAL, Verdict.PARTIAL)
        a = assignment(10, 10).with_grading(GradingSettings(partial_percent=70))
        score = score_session(a, session)
        assert score is not None
        assert (score.value, score.max, score.percent) == (14.0, 20, 70.0)

    def test_missing_criterion_scores_zero_and_out_of_range_goal_is_ignored(self) -> None:
        a = assignment(None, None)
        session = graded_session(Verdict.UNDERSTOOD, Verdict.UNDERSTOOD, goals=(0, 7))
        score = score_session(a, session)
        assert score is not None
        assert (score.value, score.max, score.percent) == (50.0, 100, 50.0)
        assert len(score.answers) == 1

    def test_several_questions_on_one_criterion_are_averaged(self) -> None:
        a = assignment(None, None)
        session = graded_session(Verdict.UNDERSTOOD, Verdict.NOT_EXPLAINED, goals=(0, 0))
        score = score_session(a, session)
        assert score is not None and score.value == 25.0

    def test_unfinished_and_preview_sessions_have_no_score(self) -> None:
        a = assignment(None, None)
        unfinished = make_session()
        assert score_session(a, unfinished) is None
        assert effective_verdict(unfinished, unfinished.questions[0]) == (None, False)
        preview = graded_session(Verdict.UNDERSTOOD)
        preview.preview = True
        assert score_session(a, preview) is None

    def test_effective_verdict(self) -> None:
        session = graded_session(Verdict.PARTIAL)
        item = session.questions[0]
        assert effective_verdict(session, item) == (Verdict.PARTIAL, False)
        session.record_judgment(item.question.id, Verdict.NOT_EXPLAINED)
        assert effective_verdict(session, item) == (Verdict.NOT_EXPLAINED, True)
