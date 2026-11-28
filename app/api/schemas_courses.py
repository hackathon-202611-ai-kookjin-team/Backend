"""수업 단위 보기·수업 노트의 요청·응답 스키마(교수용)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.api.schemas import VerdictCountsOut

WatchKindValue = Literal["falling", "dropped", "checks", "rising"]
StuckPlanValue = Literal["next", "done"]


class CourseOut(BaseModel):
    name: str
    assignments: int
    students: int = Field(description="그 수업의 과제에 응시한 서로 다른 이름 수(응시 중 포함)")


class CourseAssignmentOut(BaseModel):
    id: str
    title: str
    created_at: datetime
    completed: int = Field(description="응시가 끝난 학생 수")
    counts: VerdictCountsOut = Field(description="응시가 끝난 답의 판정(교수 판정 우선)")
    mean_percent: float | None = Field(description="만점 대비 % 평균. 끝난 응시가 없으면 null")


class CourseStudentOut(BaseModel):
    student_name: str
    percents: list[float | None] = Field(description="과제 순서대로. 응시가 끝나지 않았으면 null")
    needs_check: int = Field(description="대면 확인 권장이 나온 과제 수")


class WatchOut(BaseModel):
    student_name: str
    kind: WatchKindValue
    label_ko: str
    percents: list[float | None]


class EmphasisCheckOut(BaseModel):
    assignment_id: str
    title: str
    said: int = Field(description="낱말이 하나라도 답에 나온 학생 수")
    total: int = Field(description="응시가 끝난 학생 수")


class EmphasisOut(BaseModel):
    id: str
    text: str
    keywords: list[str]
    source: str
    created_at: datetime
    checks: list[EmphasisCheckOut]


class StuckItemOut(BaseModel):
    assignment_id: str
    title: str
    count: int
    total: int


class StuckOut(BaseModel):
    concept: str
    plan: StuckPlanValue | None
    items: list[StuckItemOut]


class CourseNotesOut(BaseModel):
    emphasis: list[EmphasisOut]
    stuck: list[StuckOut]


class CourseOverviewOut(BaseModel):
    course: str
    assignments: list[CourseAssignmentOut] = Field(description="오래된 순")
    students: list[CourseStudentOut]
    watch: list[WatchOut] = Field(description="최대 5명")
    notes: CourseNotesOut


class EmphasisIn(BaseModel):
    text: str = Field(min_length=1, max_length=200)
    keywords: list[str] = Field(min_length=1, max_length=5, description="각 1~20자")
    source: str = Field(default="", max_length=60)


class StuckPlanIn(BaseModel):
    concept: str = Field(min_length=1, max_length=100)
    plan: StuckPlanValue | None = Field(description="null이면 계획을 지운다")
