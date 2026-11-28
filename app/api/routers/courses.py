"""수업 단위 보기(주차별 추이·눈여겨볼 학생)와 수업 노트. 모두 교수용."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api import schemas_courses as c
from app.api.deps import ContainerDep, require_professor
from app.api.schemas import VerdictCountsOut
from app.application.use_cases.courses import CourseOverview, EmphasisView, StuckView
from app.domain.course_notes import StuckPlan

router = APIRouter(
    prefix="/api/courses", tags=["courses"], dependencies=[Depends(require_professor)]
)

CourseQuery = Annotated[str, Query(min_length=1, description="수업 이름(과제의 course)")]


def emphasis_out(view: EmphasisView) -> c.EmphasisOut:
    note = view.note
    return c.EmphasisOut(
        id=note.id,
        text=note.text,
        keywords=list(note.keywords),
        source=note.source,
        created_at=note.created_at,
        checks=[
            c.EmphasisCheckOut(
                assignment_id=check.assignment_id,
                title=check.title,
                said=check.said,
                total=check.total,
            )
            for check in view.checks
        ],
    )


def stuck_out(view: StuckView) -> c.StuckOut:
    return c.StuckOut(
        concept=view.concept,
        plan=view.plan.value if view.plan else None,
        items=[
            c.StuckItemOut(assignment_id=a, title=t, count=n, total=total)
            for a, t, n, total in view.items
        ],
    )


def overview_out(view: CourseOverview) -> c.CourseOverviewOut:
    return c.CourseOverviewOut(
        course=view.course,
        assignments=[
            c.CourseAssignmentOut(
                id=row.assignment.id,
                title=row.assignment.title,
                created_at=row.assignment.created_at,
                completed=row.completed,
                counts=VerdictCountsOut(
                    understood=row.counts.understood,
                    partial=row.counts.partial,
                    not_explained=row.counts.not_explained,
                ),
                mean_percent=row.mean_percent,
            )
            for row in view.assignments
        ],
        students=[
            c.CourseStudentOut(
                student_name=s.student_name, percents=list(s.percents), needs_check=s.needs_check
            )
            for s in view.students
        ],
        watch=[
            c.WatchOut(
                student_name=w.student_name,
                kind=w.kind.value,
                label_ko=w.label_ko,
                percents=list(w.percents),
            )
            for w in view.watch
        ],
        notes=c.CourseNotesOut(
            emphasis=[emphasis_out(e) for e in view.emphasis],
            stuck=[stuck_out(s) for s in view.stuck],
        ),
    )


@router.get("", response_model=list[c.CourseOut])
def list_courses(container: ContainerDep) -> list[c.CourseOut]:
    """수업 목록(과제의 `course`가 같은 것끼리). 최근 과제가 있는 수업이 먼저."""
    return [
        c.CourseOut(name=row.name, assignments=row.assignments, students=row.students)
        for row in container.courses.summaries()
    ]


@router.get("/overview", response_model=c.CourseOverviewOut)
def course_overview(course: CourseQuery, container: ContainerDep) -> c.CourseOverviewOut:
    """수업 단위 보기: 과제별 추이, 학생별 점수 흐름, 눈여겨볼 학생, 수업 노트."""
    return overview_out(container.courses.overview(course))


@router.post("/notes/emphasis", response_model=c.EmphasisOut, status_code=201)
def add_emphasis(course: CourseQuery, body: c.EmphasisIn, container: ContainerDep) -> c.EmphasisOut:
    """강조한 내용 더하기. 응답에 과제마다 낱말이 나온 학생 수(`checks`)가 바로 실린다."""
    view = container.courses.add_emphasis(
        course, text=body.text, keywords=tuple(body.keywords), source=body.source
    )
    return emphasis_out(view)


@router.delete("/notes/emphasis/{note_id}", status_code=204)
def remove_emphasis(course: CourseQuery, note_id: str, container: ContainerDep) -> Response:
    container.courses.remove_emphasis(course, note_id)
    return Response(status_code=204)


@router.put("/notes/stuck", status_code=204)
def set_stuck_plan(course: CourseQuery, body: c.StuckPlanIn, container: ContainerDep) -> Response:
    """자주 막힌 곳의 계획: `next`(다음 수업에서 다루기) · `done`(다뤘어요) · `null`(지우기)."""
    container.courses.set_stuck_plan(
        course, body.concept, StuckPlan(body.plan) if body.plan else None
    )
    return Response(status_code=204)
