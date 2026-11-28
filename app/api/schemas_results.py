"""학생에게 결과 보내기: 과제의 공개 설정과 학생이 보는 결과(허용 목록).

학생 결과(`StudentResultOut`)에는 교수가 판단한 것만 담는다: 교수 판정·한마디, 학생 자신의 질문·답,
물었는데 설명하지 못한 내용, (켰을 때) 점수. AI 제안 판정·요약·근거, 확인 신호, 대면 확인 권장,
다른 학생의 정보를 담는 칸은 이 모델에 없다 — 칸이 없으니 실수로도 나가지 않는다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

ResultVerdictValue = Literal["understood", "partial", "not_explained"]


class ResultsShowIO(BaseModel):
    comment: bool = Field(description="교수의 한마디")
    answers: bool = Field(description="학생 자신의 답(전사본·녹음)")
    review_points: bool = Field(description="물었는데 설명하지 못한 내용")
    score: bool = Field(description="점수·등수")


class AssignmentResultsOut(BaseModel):
    released: bool
    released_at: datetime | None = Field(description="처음 공개한 시각. 닫으면 null")
    ready: int = Field(description="응시가 끝났고 모든 질문에 교수 판단이 있는 학생 수")
    show: ResultsShowIO


class ResultsShowIn(BaseModel):
    comment: bool | None = None
    answers: bool | None = None
    review_points: bool | None = None
    score: bool | None = None


class ResultsIn(BaseModel):
    released: bool | None = Field(default=None, description="비우면 그대로")
    show: ResultsShowIn | None = Field(default=None, description="뺀 것은 그대로")


class ResultAssignmentOut(BaseModel):
    course: str
    title: str


class ResultAnswerOut(BaseModel):
    turn_id: str
    kind: Literal["main", "follow_up"]
    prompt: str
    transcript: str
    audio_url: str | None = Field(description="학생용 녹음 주소. 타이핑 답이면 null")
    duration_sec: float


class ResultItemOut(BaseModel):
    order: int
    criterion_title: str | None
    verdict: ResultVerdictValue = Field(description="교수 판정")
    verdict_label_ko: str
    comment: str | None = Field(description="교수의 한마디. 끄거나 비었으면 null")
    question: str
    answers: list[ResultAnswerOut] | None = Field(
        description="평가에 쓰인 시도(본 답 → 꼬리 답). 끄면 null"
    )
    review_points: list[str] | None = Field(
        description="물었는데 설명하지 못한 내용. 교수 판정이 이해함이면 []. 끄면 null"
    )


class ResultScoreOut(BaseModel):
    value: float
    max: int
    rank: int
    total: int = Field(description="응시가 끝난 학생 수")


class StudentResultOut(BaseModel):
    status: Literal["ready"]
    student_name: str
    professor_name: str = Field(description="교수 프로필의 이름(없으면 빈 문자열)")
    assignment: ResultAssignmentOut
    released_at: datetime
    items: list[ResultItemOut]
    score: ResultScoreOut | None = Field(description="점수 보이기를 켰을 때만")


class ResultPendingOut(BaseModel):
    """공개 전(과제 없음·응시 미완료 포함) 또는 판단 대기. 다른 칸은 없다."""

    status: Literal["not_released", "waiting"]


ResultOut = Annotated[StudentResultOut | ResultPendingOut, Field(discriminator="status")]
