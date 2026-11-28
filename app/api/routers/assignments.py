"""과제: 만들기·고치기 · 루브릭/goal 초안 · 목록(반 통계) · 학생 제출 · 미리 보기 · 검수 · 반 전체 지도."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from starlette.datastructures import FormData
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.api import schemas as s
from app.api.deps import ContainerDep, read_limited, require_professor
from app.api.mappers import (
    assignment_out,
    class_map_out,
    criteria_in,
    criterion_out,
    grading_in,
    review_queue_out,
)
from app.api.recording_mappers import recording_settings_in
from app.api.routers.student import (
    AsyncFlag,
    idempotency_key,
    session_response,
    start_response,
)
from app.application.errors import InvalidSourceError
from app.application.ports import SourceRequest
from app.application.sources import FileSource, GithubSource, SampleSource
from app.application.use_cases.assignments import (
    AssignmentStats,
    AssignmentView,
    CreateAssignmentCommand,
    SubmitToAssignmentCommand,
    UpdateAssignmentCommand,
    UpdateGradingCommand,
)
from app.container import Container
from app.domain.exam import ExamMode
from app.domain.rubric import ReviewMode
from app.domain.session import DemoScenario, SessionMode

router = APIRouter(prefix="/api/assignments", tags=["assignments"])

_SUBMIT_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["student_name"],
                    "properties": {
                        "student_name": {"type": "string"},
                        "file": {"type": "string", "format": "binary"},
                        "sample_id": {"type": "string"},
                        "github_url": {"type": "string"},
                        "scenario": {"type": "string", "enum": ["honest", "relayed"]},
                    },
                }
            }
        },
    }
}


@router.post(
    "", response_model=s.AssignmentOut, status_code=201, dependencies=[Depends(require_professor)]
)
def create_assignment(body: s.AssignmentIn, container: ContainerDep) -> s.AssignmentOut:
    """과제 만들기. 학생 입장 주소는 응답의 `join_path`(`/a/{id}`)."""
    assignment = container.create_assignment.execute(
        CreateAssignmentCommand(
            course=body.course,
            title=body.title,
            instructions=body.instructions,
            goals=tuple(body.goals),
            criteria=criteria_in(body.criteria),
            exam_mode=ExamMode(body.exam_mode),
            mode=SessionMode(body.mode),
            sample_id=body.sample_id,
            review_mode=ReviewMode(body.review_mode),
            recording=recording_settings_in(body.recording, ExamMode(body.exam_mode)),
        )
    )
    empty = AssignmentStats(students=0, completed=0, reviewed=0, needs_check=0)
    return assignment_out(AssignmentView(assignment=assignment, stats=empty))


@router.post(
    "/rubric-draft", response_model=s.RubricDraftOut, dependencies=[Depends(require_professor)]
)
async def draft_rubric(body: s.RubricDraftIn, container: ContainerDep) -> s.RubricDraftOut:
    """안내문(·붙여 넣은 루브릭) → 기준·수준 문장·출제 틀 초안 1~4개(demo는 규칙, live는 Claude)."""
    criteria = await container.draft_rubric.execute(
        body.instructions, body.rubric_text, SessionMode(body.mode)
    )
    return s.RubricDraftOut(criteria=[criterion_out(c) for c in criteria])


@router.put(
    "/{assignment_id}", response_model=s.AssignmentOut, dependencies=[Depends(require_professor)]
)
def update_assignment(
    assignment_id: str, body: s.AssignmentUpdateIn, container: ContainerDep
) -> s.AssignmentOut:
    """과제 고치기. 이미 만든 세션은 그대로, 새 세션부터 적용."""
    container.update_assignment.execute(
        UpdateAssignmentCommand(
            assignment_id=assignment_id,
            course=body.course,
            title=body.title,
            instructions=body.instructions,
            criteria=criteria_in(body.criteria),
            exam_mode=ExamMode(body.exam_mode),
            review_mode=ReviewMode(body.review_mode),
            recording=recording_settings_in(body.recording, ExamMode(body.exam_mode))
            if body.recording is not None
            else None,
        )
    )
    return assignment_out(container.get_assignment.execute(assignment_id))


@router.put(
    "/{assignment_id}/grading",
    response_model=s.AssignmentOut,
    dependencies=[Depends(require_professor)],
)
def update_grading(
    assignment_id: str, body: s.GradingIn, container: ContainerDep
) -> s.AssignmentOut:
    """채점 설정(부분 이해 비율·등급 경계) 바꾸기. 뺀 값은 그대로. 점수는 서버가 계산하는 산술이다."""
    current = container.update_grading.current(assignment_id)
    container.update_grading.execute(
        UpdateGradingCommand(assignment_id=assignment_id, settings=grading_in(current, body))
    )
    return assignment_out(container.get_assignment.execute(assignment_id))


@router.get(
    "/{assignment_id}/review", response_model=s.ReviewOut, dependencies=[Depends(require_professor)]
)
def review_queue(assignment_id: str, container: ContainerDep) -> s.ReviewOut:
    """검수 대기 세션의 질문을 기준별로(플래그 있는 항목이 앞)."""
    return review_queue_out(container.get_review_queue.execute(assignment_id))


@router.post(
    "/{assignment_id}/review/approve",
    response_model=s.ApproveOut,
    dependencies=[Depends(require_professor)],
)
def approve_review(
    assignment_id: str, container: ContainerDep, body: s.ApproveIn | None = None
) -> s.ApproveOut:
    """검수 대기 세션을 연다(`session_ids`를 비우면 전부). 열린 세션은 `in_progress`."""
    ids = tuple(body.session_ids) if body and body.session_ids else None
    opened = container.approve_review.execute(assignment_id, ids)
    if container.speech.available:  # 응시가 열린 세션의 질문을 읽어 줄 소리를 미리 만든다
        for session in container.list_sessions.execute(assignment_id):
            if ids is None or session.id in ids:
                container.speech.warm_session(session)
    return s.ApproveOut(opened=opened)


@router.post("/goals", response_model=s.GoalsOut, dependencies=[Depends(require_professor)])
async def draft_goals(body: s.GoalsIn, container: ContainerDep) -> s.GoalsOut:
    """안내문 → "확인하고 싶은 것" 초안 2~4개(demo는 규칙 기반, live는 Claude)."""
    goals = await container.draft_goals.execute(body.instructions, SessionMode(body.mode))
    return s.GoalsOut(goals=goals)


@router.get("", response_model=list[s.AssignmentOut], dependencies=[Depends(require_professor)])
def list_assignments(container: ContainerDep) -> list[s.AssignmentOut]:
    """과제 목록(최신순, 반 통계 포함)."""
    return [assignment_out(v) for v in container.list_assignments.execute()]


@router.get("/{assignment_id}/public", response_model=s.AssignmentPublicOut)
def get_public_assignment(assignment_id: str, container: ContainerDep) -> s.AssignmentPublicOut:
    assignment = assignment_out(container.get_assignment.execute(assignment_id))
    return s.AssignmentPublicOut(
        **assignment.model_dump(
            include={
                "id",
                "course",
                "title",
                "instructions",
                "exam_mode",
                "mode",
                "accepts",
                "join_path",
                "review_mode",
                "sample_id",
                "recording",
            }
        ),
        # 기준 하나 = 질문 하나. 참여 화면은 개수만 안내하고, 기준·출제 틀은 학생에게 보내지 않는다.
        question_count=len(assignment.criteria),
    )


@router.get(
    "/{assignment_id}", response_model=s.AssignmentOut, dependencies=[Depends(require_professor)]
)
def get_assignment(assignment_id: str, container: ContainerDep) -> s.AssignmentOut:
    return assignment_out(container.get_assignment.execute(assignment_id))


@router.get(
    "/{assignment_id}/map", response_model=s.ClassMapOut, dependencies=[Depends(require_professor)]
)
def class_map(assignment_id: str, container: ContainerDep) -> s.ClassMapOut:
    """반 전체 이해도 지도: goal마다 판정 분포(교수 판정 우선, 없으면 AI 제안)와 쪽 위 자리."""
    return class_map_out(container.get_class_map.execute(assignment_id))


@router.post(
    "/{assignment_id}/submissions",
    response_model=s.SessionOut,
    status_code=201,
    openapi_extra=_SUBMIT_OPENAPI,
)
async def submit(
    assignment_id: str,
    request: Request,
    response: Response,
    container: ContainerDep,
    run_async: AsyncFlag = False,
) -> s.SessionOut:
    """학생 제출: 이름 + 파일(`file`) | 시연 과제(`sample_id`) | 저장소(`github_url`) 중 하나."""
    assignment = container.get_assignment.assignment(assignment_id)
    form = await request.form()
    name = form.get("student_name")
    if not isinstance(name, str) or not name.strip():
        raise InvalidSourceError("이름(student_name)을 적어 주세요.")
    source = await _form_source(form, container, offline=assignment.mode is SessionMode.DEMO)
    scenario_raw = form.get("scenario")
    try:
        scenario = DemoScenario(str(scenario_raw)) if scenario_raw else None
    except ValueError as exc:
        raise InvalidSourceError("scenario는 honest 또는 relayed예요.") from exc
    command = container.submit_to_assignment.start_command(
        SubmitToAssignmentCommand(
            assignment_id=assignment_id,
            student_name=name,
            source=source,
            scenario=scenario,
        )
    )
    key = idempotency_key(request, f"assignments/{assignment_id}")
    return await start_response(container, command, response, key=key, run_async=run_async)


_PREVIEW_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "sample_id": {"type": "string"},
                    },
                }
            }
        },
    }
}


@router.post(
    "/{assignment_id}/preview",
    response_model=s.SessionOut,
    status_code=201,
    openapi_extra=_PREVIEW_OPENAPI,
    dependencies=[Depends(require_professor)],
)
async def preview(assignment_id: str, request: Request, container: ContainerDep) -> s.SessionOut:
    """교수 미리 보기: 견본 파일(`file`) | 시연 과제(`sample_id`)로 질문을 만들어 본다.

    목록·지도·통계에서 빠지는 세션(`preview: true`, 학생 이름 "미리 보기")이다.
    """
    assignment = container.get_assignment.assignment(assignment_id)
    form = await request.form()
    source = await _form_source(
        form, container, offline=assignment.mode is SessionMode.DEMO, allow_github=False
    )
    session = await container.create_preview.execute(assignment_id, source)
    return session_response(container, session, reveal_token=True)


async def _form_source(
    form: FormData, container: Container, *, offline: bool, allow_github: bool = True
) -> SourceRequest:
    upload = form.get("file")
    sample_id = form.get("sample_id")
    github_url = form.get("github_url") if allow_github else None
    given = [
        isinstance(upload, StarletteUploadFile),
        isinstance(sample_id, str) and bool(sample_id.strip()),
        isinstance(github_url, str) and bool(github_url.strip()),
    ]
    if sum(given) != 1:
        if allow_github:
            raise InvalidSourceError("파일, 시연 과제, GitHub 주소 중 하나만 보내 주세요.")
        raise InvalidSourceError("파일이나 시연 과제 중 하나만 보내 주세요.")
    if isinstance(upload, StarletteUploadFile):
        content = await read_limited(
            upload, container.settings.max_upload_bytes, InvalidSourceError
        )
        return FileSource(
            filename=upload.filename or "제출물",
            content=content,
            content_type=upload.content_type or "application/octet-stream",
            offline=offline,
        )
    if isinstance(sample_id, str) and sample_id.strip():
        return SampleSource(sample_id=sample_id.strip())
    return GithubSource(url=str(github_url).strip())
