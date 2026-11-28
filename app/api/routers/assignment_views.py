"""과제 하나를 한 번에: 성적표(JSON·CSV) · 한눈에 · 기준별 답 · 여러 답 판단(API.md §5-3).

모두 교수 전용이다. CSV는 내려받기 링크가 헤더를 못 실을 때를 위해 `?professor_token=`도 받는다
(`require_professor`가 헤더와 주소를 함께 본다 — 녹화 영상 `media`와 같은 방식).
"""

from __future__ import annotations

import csv
import io
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Response

from app.api import schemas_views as v
from app.api.deps import ContainerDep, require_professor
from app.api.mappers import adjust_value, counts_out, levels_out
from app.api.mappers import audio_url as attempt_audio_url
from app.api.schemas import GradeCutsIO, VerdictValue
from app.application.use_cases.assignment_views import (
    CriterionAnswer,
    CriterionAnswers,
    Gradebook,
    GradeSummary,
    JudgmentItem,
    Overview,
    OverviewStudent,
    criterion_points,
)
from app.domain.assessment import Verdict
from app.domain.assignment import Assignment
from app.domain.attention import LOOK_LABELS, LOOK_REASON_LABELS, LookCode
from app.domain.grading import AnswerScore

router = APIRouter(
    prefix="/api/assignments", tags=["assignments"], dependencies=[Depends(require_professor)]
)

CSV_JUDGED = "교수 판단 끝"
CSV_WITH_AI = "AI 제안 포함"
_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


# ── 변환 ────────────────────────────────────────────────────────────────


def _verdict(verdict: Verdict) -> VerdictValue:
    return verdict.value


def _look(code: LookCode | None) -> v.LookOut | None:
    return v.LookOut(code=code.value, label_ko=LOOK_LABELS[code]) if code is not None else None


def _cuts(assignment: Assignment) -> GradeCutsIO:
    return GradeCutsIO(A=assignment.grading.cut_a, B=assignment.grading.cut_b)


def _summary(summary: GradeSummary) -> v.GradeSummaryOut:
    return v.GradeSummaryOut(
        count=summary.count,
        mean=summary.mean,
        median=summary.median,
        grades=v.GradeCountsOut(**summary.grades),
        final=summary.final,
    )


def _grade_answer(answer: AnswerScore) -> v.GradeAnswerOut:
    return v.GradeAnswerOut(
        criterion=answer.criterion_index,
        question_id=answer.question_id,
        verdict=_verdict(answer.verdict),
        ai_verdict=_verdict(answer.ai_verdict) if answer.ai_verdict else None,
        by_professor=answer.by_professor,
        adjust=adjust_value(answer.adjust),
        weight=answer.weight,
        points=answer.points,
    )


def grades_out(book: Gradebook) -> v.GradesOut:
    a = book.assignment
    return v.GradesOut(
        assignment_id=a.id,
        max_score=a.max_score,
        partial_percent=a.grading.partial_percent,
        cuts=_cuts(a),
        criteria=[
            v.CriterionWeightOut(index=c.index, title=c.title, weight=c.weight) for c in a.criteria
        ],
        summary=_summary(book.summary),
        students=[
            v.GradeStudentOut(
                session_id=row.session.id,
                student_name=row.session.student_name,
                score=row.score.value,
                percent=row.score.percent,
                rank=row.rank,
                grade=row.grade,
                final=row.score.final,
                needs_check=row.needs_check,
                answers=[_grade_answer(x) for x in row.score.answers],
            )
            for row in book.students
        ],
    )


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def grades_csv(book: Gradebook) -> bytes:
    """엑셀에서 한글이 깨지지 않게 BOM을 붙인다. 확인 신호는 싣지 않는다(LMS에 그대로 올린다)."""
    a = book.assignment
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "순위",
            "이름",
            *(f"기준 {c.index + 1}({c.weight}점)" for c in a.criteria),
            "점수",
            "등급",
            "판단",
        ]
    )
    for row in book.students:
        writer.writerow(
            [
                row.rank,
                row.session.student_name,
                *(_number(criterion_points(row.score, c.index)) for c in a.criteria),
                _number(row.score.value),
                row.grade,
                CSV_JUDGED if row.score.final else CSV_WITH_AI,
            ]
        )
    return ("﻿" + buffer.getvalue()).encode("utf-8")


def _content_disposition(assignment: Assignment) -> str:
    title = _UNSAFE_FILENAME.sub(" ", assignment.title).strip() or "성적표"
    return (
        f'attachment; filename="grades-{assignment.id}.csv"; '
        f"filename*=UTF-8''{quote(f'{title} 성적표.csv', safe='')}"
    )


def _overview_student(student: OverviewStudent) -> v.OverviewStudentOut:
    session, scored, said = student.session, student.scored, student.said
    return v.OverviewStudentOut(
        session_id=session.id,
        student_name=session.student_name,
        status=session.status.value,
        needs_check=student.needs_check,
        score=scored.score.value if scored else None,
        percent=scored.score.percent if scored else None,
        rank=scored.rank if scored else None,
        grade=scored.grade if scored else None,
        final=scored.score.final if scored else None,
        answers=[
            v.OverviewAnswerOut(
                criterion=x.answer.criterion_index,
                question_id=x.answer.question_id,
                verdict=_verdict(x.answer.verdict),
                ai_verdict=_verdict(x.answer.ai_verdict) if x.answer.ai_verdict else None,
                by_professor=x.answer.by_professor,
                adjust=adjust_value(x.answer.adjust),
                look=_look(x.look),
            )
            for x in student.answers
        ],
        said=v.SaidOut(
            criterion=said.criterion_index,
            question_id=said.question_id,
            verdict=_verdict(said.verdict),
            summary=said.summary,
            quote=said.quote,
        )
        if said
        else None,
    )


def overview_out(data: Overview) -> v.OverviewOut:
    a, stats, attention = data.assignment, data.counts.stats, data.attention
    return v.OverviewOut(
        assignment_id=a.id,
        counts=v.OverviewCountsOut(
            students=stats.students,
            completed=stats.completed,
            in_progress=data.counts.in_progress,
            awaiting_review=stats.awaiting_review,
            reviewed=stats.reviewed,
            needs_check=stats.needs_check,
        ),
        grading=v.OverviewGradingOut(
            max_score=a.max_score,
            partial_percent=a.grading.partial_percent,
            cuts=_cuts(a),
            summary=_summary(data.summary),
        ),
        attention=v.AttentionOut(
            answers=attention.answers,
            look=attention.look,
            reasons=[
                v.AttentionReasonOut(code=code.value, label_ko=LOOK_REASON_LABELS[code], count=n)
                for code, n in attention.reasons
            ],
            first=v.AnswerRefOut(session_id=attention.first[0], question_id=attention.first[1])
            if attention.first
            else None,
        ),
        criteria=[
            v.CriterionOverviewOut(
                index=c.criterion.index,
                title=c.criterion.title,
                weight=c.criterion.weight,
                asked=c.asked,
                judged=c.judged,
                counts=counts_out(c.counts),
                follow_up_drop=c.follow_up_drop,
                stuck=[
                    v.StuckOut(concept=x.concept, count=x.count, session_ids=list(x.session_ids))
                    for x in c.stuck
                ],
            )
            for c in data.criteria
        ],
        students=[_overview_student(s) for s in data.students],
    )


def _criterion_answer(row: CriterionAnswer) -> v.CriterionAnswerOut:
    session, item, assessment = row.session, row.item, row.assessment
    main = item.main_turn.latest  # 본 답 가운데 평가에 쓰인 시도(is_counted)
    return v.CriterionAnswerOut(
        session_id=session.id,
        student_name=session.student_name,
        question_id=item.question.id,
        question=item.question.prompt,
        verdict=_verdict(row.verdict),
        ai_verdict=_verdict(assessment.verdict),
        by_professor=row.by_professor,
        adjust=adjust_value(row.adjust),
        comment=item.professor_comment,
        summary=assessment.summary,
        quote=assessment.evidence_quotes[0] if assessment.evidence_quotes else None,
        concepts_explained=list(assessment.concepts_explained),
        concepts_missing=list(assessment.concepts_missing),
        look=_look(row.look),
        needs_check=row.needs_check,
        audio_url=attempt_audio_url(session.id, item.question.id, item.main_turn.id, main)
        if main
        else None,
        duration_sec=main.duration_sec if main else None,
    )


def criterion_answers_out(data: CriterionAnswers) -> v.CriterionAnswersOut:
    c = data.criterion
    return v.CriterionAnswersOut(
        assignment_id=data.assignment.id,
        criterion=v.CriterionDetailOut(
            index=c.index,
            title=c.title,
            weight=c.weight,
            levels=levels_out(c.levels),
            ask=c.blueprint.ask,
            fixed_question=c.blueprint.fixed_question,
        ),
        counts=counts_out(data.counts),
        judged=data.judged,
        total=len(data.answers),
        answers=[_criterion_answer(row) for row in data.answers],
    )


# ── 경로 ────────────────────────────────────────────────────────────────


@router.get("/{assignment_id}/grades", response_model=v.GradesOut)
def get_grades(assignment_id: str, container: ContainerDep) -> v.GradesOut:
    """성적표: 응시가 끝난 학생(미리 보기 제외)을 등수 → 이름 순으로. 같은 점수는 같은 등수."""
    return grades_out(container.assignment_views.grades.execute(assignment_id))


@router.get(
    "/{assignment_id}/grades.csv",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}, "description": "성적표 CSV(UTF-8 BOM)"}},
)
def get_grades_csv(assignment_id: str, container: ContainerDep) -> Response:
    """LMS에 그대로 올릴 성적표. 열: 순위, 이름, 기준 n(배점), 점수, 등급, 판단."""
    book = container.assignment_views.grades.execute(assignment_id)
    return Response(
        content=grades_csv(book),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": _content_disposition(book.assignment),
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/{assignment_id}/overview", response_model=v.OverviewOut)
def get_overview(assignment_id: str, container: ContainerDep) -> v.OverviewOut:
    """과제 한눈에: 반 통계·점수 분포·직접 볼 답·기준별 분포와 자주 막힌 곳·학생별 답 한 줄."""
    return overview_out(container.assignment_views.overview.execute(assignment_id))


@router.get("/{assignment_id}/criteria/{index}/answers", response_model=v.CriterionAnswersOut)
def get_criterion_answers(
    assignment_id: str, index: int, container: ContainerDep
) -> v.CriterionAnswersOut:
    """기준 하나(0부터)에 대한 반 전체의 답. 없는 기준은 404 `CRITERION_NOT_FOUND`."""
    data = container.assignment_views.criterion_answers.execute(assignment_id, index)
    return criterion_answers_out(data)


@router.put("/{assignment_id}/judgments", response_model=v.JudgmentsOut)
def put_judgments(
    assignment_id: str, body: v.JudgmentsIn, container: ContainerDep
) -> v.JudgmentsOut:
    """여러 답을 한 번에 판단한다(최대 200개). 보낸 것만 저장하고, 못 한 항목은 이유와 함께 돌려준다."""
    result = container.assignment_views.record_judgments.execute(
        assignment_id,
        [
            JudgmentItem(
                session_id=item.session_id,
                question_id=item.question_id,
                verdict=Verdict(item.verdict) if item.verdict else None,
                adjust=item.adjust,
                comment=item.comment,
            )
            for item in body.items
        ],
    )
    return v.JudgmentsOut(
        updated=result.updated,
        skipped=[
            v.SkippedJudgmentOut(
                session_id=x.session_id,
                question_id=x.question_id,
                reason=x.reason,
            )
            for x in result.skipped
        ],
    )
