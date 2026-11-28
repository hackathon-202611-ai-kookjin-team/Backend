"""성적표·한눈에·기준별 답·여러 답 판단 유스케이스, 그리고 직접 볼 답·자주 막힌 곳 규칙."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.application.errors import AssignmentNotFoundError, CriterionNotFoundError
from app.application.use_cases.assignment_views import (
    AssignmentViews,
    JudgmentItem,
    criterion_answers,
    gradebook,
    overview,
)
from app.domain.assessment import QuestionAssessment, QuestionEvaluation, Report, Verdict
from app.domain.assignment import Assignment
from app.domain.attention import LookCode, look_for, stuck_concepts
from app.domain.errors import InvalidJudgmentError
from app.domain.exam import ExamMode
from app.domain.integrity import IntegrityReport, IntegritySignal, QuestionSignals, SignalCode
from app.domain.rubric import Criterion
from app.domain.session import Session, SessionMode, SessionStatus
from app.infrastructure.persistence import InMemoryAssignmentRepository, InMemorySessionRepository
from tests.conftest import make_session

NOW = datetime(2026, 11, 26, tzinfo=UTC)


def assignment(*weights: int) -> Assignment:
    return Assignment.create(
        assignment_id="a1",
        course="",
        title="과제",
        instructions="",
        criteria=[Criterion.of(i, f"기준 {i}", weight=w) for i, w in enumerate(weights)],
        exam_mode=ExamMode.VOICE_ONLY,
        mode=SessionMode.LIVE,
        created_at=NOW,
    )


def assessed(
    verdict: Verdict,
    *,
    summary: str = "요약",
    quotes: tuple[str, ...] = (),
    missing: tuple[str, ...] = (),
    flags: tuple[str, ...] = (),
) -> QuestionAssessment:
    return QuestionAssessment(
        verdict=verdict,
        summary=summary,
        evidence_quotes=quotes,
        concepts_explained=(),
        concepts_missing=missing,
        main_coverage=0.5,
        follow_up_coverage=None,
        flags=flags,
    )


def student(
    session_id: str,
    name: str,
    *assessments: QuestionAssessment,
    signals: dict[int, tuple[SignalCode, ...]] | None = None,
    order: int = 0,
    assignment_id: str = "a1",
) -> Session:
    """끝난 응시. 질문 i는 기준 i를 겨냥하고 AI 제안은 `assessments[i]`."""
    session = make_session()
    session.id = session_id
    session.student_name = name
    session.assignment_id = assignment_id
    session.created_at = NOW + timedelta(minutes=order)
    session.questions = session.questions[: len(assessments)]
    for i, item in enumerate(session.questions):
        item.question = replace(item.question, goal_index=i)
    session.status = SessionStatus.COMPLETED
    session.report = Report(
        created_at=NOW,
        evaluations=tuple(
            QuestionEvaluation(question_id=item.question.id, assessment=a)
            for item, a in zip(session.questions, assessments, strict=True)
        ),
        integrity=IntegrityReport(
            questions=tuple(
                QuestionSignals(
                    question_id=session.questions[i].question.id,
                    signals=tuple(IntegritySignal(code=c, detail_ko="", weight=1.0) for c in codes),
                )
                for i, codes in (signals or {}).items()
            )
        ),
    )
    return session


def in_progress(session_id: str, name: str, order: int = 99) -> Session:
    session = make_session()
    session.id = session_id
    session.student_name = name
    session.assignment_id = "a1"
    session.created_at = NOW + timedelta(minutes=order)
    return session


U, P, N = Verdict.UNDERSTOOD, Verdict.PARTIAL, Verdict.NOT_EXPLAINED


class TestLook:
    def test_priority_signals_then_flags_then_partial(self) -> None:
        drop, written = SignalCode.FOLLOWUP_DROP, SignalCode.WRITTEN_STYLE
        s = student(
            "s",
            "가",
            assessed(U),
            assessed(U, flags=("규칙 기반 평가",)),
            assessed(P, flags=("요약 근거 확인 필요",)),
            signals={0: (drop,), 1: (written,)},
        )
        q = s.questions
        assert s.report is not None and s.report.integrity.needs_check
        assert look_for(s, q[0]) is LookCode.SIGNALS  # 판정이 좋아도 신호가 먼저
        assert look_for(s, q[1]) is LookCode.SIGNALS
        assert look_for(s, q[2]) is LookCode.RULE_BASED  # 부분 이해보다 사후 검사 표시가 먼저

    def test_signals_need_the_check_recommendation_and_ignore_rerecording(self) -> None:
        lone = student("s", "가", assessed(U), signals={0: (SignalCode.FOLLOWUP_DROP,)})
        assert lone.report is not None and not lone.report.integrity.needs_check
        assert look_for(lone, lone.questions[0]) is None
        rerecorded = student(
            "t",
            "나",
            assessed(U),
            assessed(U),
            signals={0: (SignalCode.RERECORDED,), 1: (SignalCode.LEFT_APP, SignalCode.TAP_MISS)},
        )
        assert look_for(rerecorded, rerecorded.questions[0]) is None
        assert look_for(rerecorded, rerecorded.questions[1]) is LookCode.SIGNALS

    def test_partial_is_between_levels_and_professor_verdict_clears_it(self) -> None:
        s = student("s", "가", assessed(P), assessed(N))
        assert look_for(s, s.questions[0]) is LookCode.BETWEEN_LEVELS
        assert look_for(s, s.questions[1]) is None
        s.record_judgment(s.questions[0].question.id, Verdict.PARTIAL)
        assert look_for(s, s.questions[0]) is None
        waiting = in_progress("w", "다")
        assert look_for(waiting, waiting.questions[0]) is None


class TestStuck:
    def test_counts_only_identical_text_per_student(self) -> None:
        stuck = stuck_concepts(
            [
                ("s1", ("섬모 배출", "수분 확인")),
                ("s1", ("섬모 배출",)),  # 같은 학생은 한 번
                ("s2", ("섬모 배출", "수분을 확인")),  # 글자가 다르면 다른 개념
                ("s3", ("수분 확인", "혼자")),
            ]
        )
        assert [(x.concept, x.count, x.session_ids) for x in stuck] == [
            ("섬모 배출", 2, ("s1", "s2")),
            ("수분 확인", 2, ("s1", "s3")),
        ]

    def test_most_first_ties_in_korean_order_and_three_at_most(self) -> None:
        rows = [(f"s{i}", ("하", "나", "가", "다")) for i in range(3)] + [("s9", ("라", "하"))]
        assert [x.concept for x in stuck_concepts(rows)] == ["하", "가", "나"]


def nursing_like() -> tuple[Assignment, list[Session]]:
    a = assignment(30, 40, 30)
    sessions = [
        student("s1", "나윤", assessed(U), assessed(U), assessed(U), order=1),
        student(
            "s2",
            "가람",
            assessed(U),
            assessed(
                N, summary="일반론에 머묾", quotes=("물이 몸에 좋아서요.",), missing=("섬모",)
            ),
            assessed(N, summary="세 번째도 못 함"),
            order=2,
        ),
        student("s3", "다온", assessed(P), assessed(P, missing=("섬모",)), assessed(U), order=3),
        student("s4", "라희", assessed(U), assessed(U), assessed(U), order=4),
        in_progress("w1", "마루"),
    ]
    preview = student("pv", "미리 보기", assessed(N), assessed(N), assessed(N))
    preview.preview = True
    return a, [*sessions, preview]


class TestGradebook:
    def test_ranks_ties_and_summary(self) -> None:
        a, sessions = nursing_like()
        book = gradebook(a, sessions)
        names = [(r.session.student_name, r.rank, r.score.value, r.grade) for r in book.students]
        assert names == [
            ("나윤", 1, 100.0, "A"),
            ("라희", 1, 100.0, "A"),
            ("다온", 3, 65.0, "B"),
            ("가람", 4, 30.0, "C"),
        ]
        assert book.summary.count == 4
        assert book.summary.mean == round((100 + 100 + 65 + 30) / 4, 1)
        assert book.summary.median == 82.5
        assert book.summary.grades == {"A": 2, "B": 1, "C": 1}
        assert book.summary.final == 0

    def test_no_finished_students(self) -> None:
        book = gradebook(assignment(50, 50), [in_progress("w", "마루")])
        assert book.students == () and book.summary.count == 0
        assert book.summary.mean is None and book.summary.median is None


class TestOverview:
    def test_students_said_attention_and_criteria(self) -> None:
        a, sessions = nursing_like()
        data = overview(a, sessions)
        assert [s.session.student_name for s in data.students] == [
            "나윤",
            "라희",
            "다온",
            "가람",
            "마루",
        ]  # 끝난 학생이 등수 순으로 먼저, 미리 보기는 없다
        waiting = data.students[-1]
        assert waiting.scored is None and waiting.answers == () and waiting.said is None
        weakest = data.students[3].said
        assert weakest is not None
        # 설명 못함이 둘(기준 1: 40점, 기준 2: 30점) → 배점이 큰 기준 1
        assert (weakest.criterion_index, weakest.verdict) == (1, N)
        assert weakest.summary == "일반론에 머묾" and weakest.quote == "물이 몸에 좋아서요."
        top = data.students[0].said
        assert (
            top is not None and top.criterion_index == 1 and top.quote is None
        )  # 모두 같으면 배점
        assert data.attention.answers == 12 and data.attention.look == 2
        assert data.attention.reasons == ((LookCode.BETWEEN_LEVELS, 2),)
        assert data.attention.first == ("s3", sessions[2].questions[0].question.id)
        c1 = data.criteria[1]
        assert (c1.asked, c1.judged, c1.counts.not_explained, c1.counts.partial) == (4, 0, 1, 1)
        assert [(x.concept, x.count) for x in c1.stuck] == [("섬모", 2)]
        assert data.counts.stats.students == 5 and data.counts.in_progress == 1

    def test_empty_class(self) -> None:
        data = overview(assignment(50, 50), [in_progress("w", "마루")])
        assert data.summary.count == 0 and data.attention.first is None
        assert data.attention.answers == 0 and data.attention.reasons == ()
        assert [s.scored for s in data.students] == [None]


class TestCriterionAnswers:
    def test_order_verdict_then_adjust_then_name(self) -> None:
        a, sessions = nursing_like()
        sessions[3].record_judgment(sessions[3].questions[0].question.id, U, -1)
        sessions[0].record_judgment(sessions[0].questions[0].question.id, U, 1)
        data = criterion_answers(a, a.criteria[0], sessions)
        assert [(r.session.student_name, r.verdict, r.adjust) for r in data.answers] == [
            ("나윤", U, 1),
            ("가람", U, 0),
            ("라희", U, -1),
            ("다온", P, 0),
        ]
        assert data.judged == 2 and data.counts.understood == 3


class Repos:
    def __init__(self, sessions: list[Session], a: Assignment) -> None:
        self.assignments = InMemoryAssignmentRepository()
        self.assignments.add(a)
        self.sessions = InMemorySessionRepository()
        for s in sessions:
            self.sessions.add(s)
        self.saves: list[str] = []
        self.gets: list[str] = []
        save, get = self.sessions.save, self.sessions.get

        def counting_save(session: Session) -> None:
            self.saves.append(session.id)
            save(session)

        def counting_get(session_id: str) -> Session:
            self.gets.append(session_id)
            return get(session_id)

        self.sessions.save = counting_save  # type: ignore[method-assign]
        self.sessions.get = counting_get  # type: ignore[method-assign]
        self.views = AssignmentViews.build(assignments=self.assignments, sessions=self.sessions)


class TestRecordJudgments:
    def test_reads_and_saves_each_session_once_and_reports_skips(self) -> None:
        a, sessions = nursing_like()
        other = student("x1", "남", assessed(U), assignment_id="other")
        repos = Repos([*sessions, other], a)
        q = {s.id: [item.question.id for item in s.questions] for s in [*sessions, other]}
        result = repos.views.record_judgments.execute(
            "a1",
            [
                JudgmentItem("s3", q["s3"][0], U, 1),
                JudgmentItem("s3", q["s3"][1], P, None, "섬모까지 이어 보세요."),
                JudgmentItem("s3", "nope", U),
                JudgmentItem("s2", q["s2"][1], None),
                JudgmentItem("w1", q["w1"][0], U),
                JudgmentItem("x1", q["x1"][0], U),
                JudgmentItem("pv", q["pv"][0], U),
                JudgmentItem("ghost", "q1", U),
            ],
        )
        assert result.updated == 3
        assert [(x.session_id, x.reason) for x in result.skipped] == [
            ("s3", "QUESTION_NOT_FOUND"),
            ("w1", "REPORT_NOT_READY"),
            ("x1", "NOT_IN_ASSIGNMENT"),
            ("pv", "NOT_IN_ASSIGNMENT"),
            ("ghost", "SESSION_NOT_FOUND"),
        ]
        assert sorted(repos.gets) == sorted(["s3", "s2", "w1", "x1", "pv", "ghost"])
        assert sorted(repos.saves) == ["s2", "s3"]
        saved = repos.sessions.get("s3")
        first, second = saved.questions[0], saved.questions[1]
        assert (first.professor_verdict, first.professor_adjust) == (U, 1)
        assert second.professor_comment == "섬모까지 이어 보세요."
        # 바로 성적표에 반영된다
        book = repos.views.grades.execute("a1")
        row = next(r for r in book.students if r.session.id == "s3")
        assert row.score.value == round(30 * 1.0 + 40 * 0.5 + 30, 1)

    def test_invalid_item_saves_nothing(self) -> None:
        a, sessions = nursing_like()
        repos = Repos(sessions, a)
        qid = sessions[0].questions[0].question.id
        for bad in (JudgmentItem("s1", qid, U, 2), JudgmentItem("s1", qid, U, None, "가" * 301)):
            with pytest.raises(InvalidJudgmentError):
                repos.views.record_judgments.execute("a1", [JudgmentItem("s2", qid, U), bad])
        assert repos.saves == []
        too_many: list[Any] = [JudgmentItem("s1", qid, U)] * 201
        with pytest.raises(InvalidJudgmentError):
            repos.views.record_judgments.execute("a1", too_many)
        with pytest.raises(AssignmentNotFoundError):
            repos.views.record_judgments.execute("nope", [])

    def test_unknown_criterion(self) -> None:
        a, sessions = nursing_like()
        repos = Repos(sessions, a)
        with pytest.raises(CriterionNotFoundError):
            repos.views.criterion_answers.execute("a1", 3)
        assert repos.views.criterion_answers.execute("a1", 2).criterion.index == 2
