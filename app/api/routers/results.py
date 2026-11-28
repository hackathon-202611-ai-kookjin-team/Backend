"""학생에게 결과 보내기: 공개 설정(교수), 학생이 자기 결과·녹음 보기(그 응시의 세션 토큰).

학생 결과는 교수가 판단한 것만 담는다(`mappers_results`의 허용 목록). 교수용 녹음 주소는 학생에게
주지 않는다 — 학생은 `/result/audio/{turn_id}`로만 자기 녹음을 듣는다.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from app.api import schemas as s
from app.api import schemas_results as r
from app.api.deps import ContainerDep, require_professor, require_session_access
from app.api.mappers import assignment_out
from app.api.mappers_results import student_result_out
from app.application.use_cases.results import UpdateResultsCommand

professor_router = APIRouter(
    prefix="/api/assignments", tags=["results"], dependencies=[Depends(require_professor)]
)
student_router = APIRouter(
    prefix="/api/sessions", tags=["results"], dependencies=[Depends(require_session_access)]
)


@professor_router.put("/{assignment_id}/results", response_model=s.AssignmentOut)
def update_results(
    assignment_id: str, body: r.ResultsIn, container: ContainerDep
) -> s.AssignmentOut:
    """결과 공개 설정. 뺀 값은 그대로. 처음 공개할 때 `released_at`이 찍히고, 닫으면 null."""
    show = body.show or r.ResultsShowIn()
    container.update_results.execute(
        UpdateResultsCommand(
            assignment_id=assignment_id,
            released=body.released,
            show_comment=show.comment,
            show_answers=show.answers,
            show_review_points=show.review_points,
            show_score=show.score,
        )
    )
    return assignment_out(container.get_assignment.execute(assignment_id))


@student_router.get("/{session_id}/result", response_model=r.ResultOut)
def get_result(session_id: str, container: ContainerDep) -> r.StudentResultOut | r.ResultPendingOut:
    """학생이 보는 결과. 공개 전·응시 중이면 `{status: "not_released"}`, 판단 대기면 `waiting`."""
    if container.session_start.pending(session_id) is not None:  # 아직 질문을 만드는 중
        return r.ResultPendingOut(status="not_released")
    return student_result_out(container.get_student_result.execute(session_id))


@student_router.get(
    "/{session_id}/result/audio/{turn_id}",
    response_class=Response,
    responses={200: {"content": {"audio/webm": {}}, "description": "학생 자신의 녹음"}},
)
def get_result_audio(session_id: str, turn_id: str, container: ContainerDep) -> Response:
    """공개 + 판단 끝 + 답 보이기일 때만 그 턴의 평가에 쓰인 녹음. 아니면 404 RESULT_NOT_AVAILABLE."""
    clip = container.get_result_audio.execute(session_id, turn_id)
    return Response(
        content=clip.content,
        media_type=clip.content_type,
        headers={"Cache-Control": "private, no-store"},
    )
