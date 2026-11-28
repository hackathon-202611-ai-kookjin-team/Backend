"""학생에게 결과 보내기: 도메인 → 응답. 학생 결과는 **허용 목록**으로 새로 담는다.

리포트 응답을 가져와 지우는 방식을 쓰지 않는다. 교수용 리포트에 칸이 늘어도 여기에는 저절로 실리지 않는다.
"""

from __future__ import annotations

from app.api import schemas_results as r
from app.application.use_cases.results import ResultStatus, StudentResult
from app.domain.answer import TurnKind
from app.domain.assessment import VERDICT_LABELS_KO, Verdict
from app.domain.assignment import Assignment
from app.domain.session import QuestionProgress, Session


def assignment_results_out(assignment: Assignment, ready: int) -> r.AssignmentResultsOut:
    settings = assignment.results
    return r.AssignmentResultsOut(
        released=settings.released,
        released_at=settings.released_at,
        ready=ready,
        show=r.ResultsShowIO(
            comment=settings.show_comment,
            answers=settings.show_answers,
            review_points=settings.show_review_points,
            score=settings.show_score,
        ),
    )


def result_audio_url(session_id: str, turn_id: str) -> str:
    return f"/api/sessions/{session_id}/result/audio/{turn_id}"


def _answers(session: Session, item: QuestionProgress) -> list[r.ResultAnswerOut]:
    """턴마다 평가에 쓰인 시도 하나(본 답 → 꼬리 답)."""
    out: list[r.ResultAnswerOut] = []
    for turn in item.turns:
        attempt = turn.latest
        if attempt is None:
            continue
        out.append(
            r.ResultAnswerOut(
                turn_id=turn.id,
                kind="main" if turn.kind is TurnKind.MAIN else "follow_up",
                prompt=turn.prompt,
                transcript=attempt.transcript,
                audio_url=result_audio_url(session.id, turn.id) if attempt.audio_id else None,
                duration_sec=attempt.duration_sec,
            )
        )
    return out


def _item(session: Session, assignment: Assignment, item: QuestionProgress) -> r.ResultItemOut:
    show = assignment.results
    verdict = item.professor_verdict
    assert verdict is not None  # ready는 모든 질문에 교수 판정이 있을 때만
    criterion = item.question.criterion or assignment.criterion(item.question.goal_index)
    review_points: list[str] | None = None
    if show.show_review_points:
        assessment = session.report.assessment_for(item.question.id) if session.report else None
        review_points = (
            []
            if verdict is Verdict.UNDERSTOOD or assessment is None
            else list(assessment.concepts_missing)
        )
    return r.ResultItemOut(
        order=item.question.order,
        criterion_title=criterion.title if criterion else None,
        verdict=verdict.value,
        verdict_label_ko=VERDICT_LABELS_KO[verdict],
        comment=(item.professor_comment or None) if show.show_comment else None,
        question=item.question.prompt,
        answers=_answers(session, item) if show.show_answers else None,
        review_points=review_points,
    )


def student_result_out(result: StudentResult) -> r.StudentResultOut | r.ResultPendingOut:
    session, assignment = result.session, result.assignment
    if result.status is not ResultStatus.READY or session is None or assignment is None:
        pending = "waiting" if result.status is ResultStatus.WAITING else "not_released"
        return r.ResultPendingOut(status=pending)
    released_at = assignment.results.released_at
    assert released_at is not None  # 공개된 과제는 공개 시각이 있다
    score = result.score
    return r.StudentResultOut(
        status="ready",
        student_name=session.student_name,
        professor_name=result.professor_name,
        assignment=r.ResultAssignmentOut(course=assignment.course, title=assignment.title),
        released_at=released_at,
        items=[
            _item(session, assignment, item)
            for item in sorted(session.questions, key=lambda q: q.question.order)
        ],
        score=(
            r.ResultScoreOut(value=score.value, max=score.max, rank=score.rank, total=score.total)
            if score is not None
            else None
        ),
    )
