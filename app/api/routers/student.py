"""학생 흐름: 세션 시작 → 턴 답변(음성) → 탭 과제 → 완료.

이 라우터의 응답에는 확인 신호, 탭 정답, AI 판정이 들어가지 않는다.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.api import schemas as s
from app.api.deps import (
    ContainerDep,
    parse_telemetry,
    read_audio,
    read_limited,
    require_session_access,
)
from app.api.mappers import (
    channels_out,
    pending_session_out,
    session_out,
    submission_body_out,
    turn_out,
)
from app.api.recording_mappers import session_with_recording
from app.application.errors import InvalidSourceError
from app.application.ports import SourceRequest, SpeechClip
from app.application.sources import FileSource, GithubSource, SampleSource
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.record_tap import RecordTapCommand
from app.application.use_cases.session_start import PendingStart
from app.application.use_cases.start_session import StartSessionCommand
from app.application.use_cases.submit_turn_answer import SubmitTurnAnswerCommand
from app.container import Container
from app.domain.exam import ExamMode
from app.domain.session import DemoScenario, Session, SessionMode
from app.domain.submission import MaterialKind

# 주소에 session_id가 있는 경로는 그 세션의 토큰을 확인한다(설정으로 켠다 — deps.require_session_access).
# 라우터에 걸어 두어, 여기에 새 경로를 더해도 세션 토큰 확인이 빠지지 않는다.
router = APIRouter(
    prefix="/api/sessions", tags=["student"], dependencies=[Depends(require_session_access)]
)

_START_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {"schema": {"$ref": "#/components/schemas/StartSessionIn"}},
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["student_name", "file"],
                    "properties": {
                        "student_name": {"type": "string"},
                        "file": {"type": "string", "format": "binary"},
                        "mode": {"type": "string", "enum": ["live", "demo"]},
                        "exam_mode": {
                            "type": "string",
                            "enum": ["classroom", "pc_side_camera", "voice_only"],
                        },
                        "scenario": {"type": "string", "enum": ["honest", "relayed"]},
                    },
                }
            },
        },
    }
}


def session_goals(container: Container, session: Session) -> tuple[str, ...]:
    """세션이 과제에 묶여 있으면 그 과제의 goals(질문의 `goal` 문장용)."""
    if session.assignment_id is None:
        return ()
    # 과제만 읽는다(통계까지 내면 응답마다 그 과제의 세션을 모두 복사하게 된다).
    return container.get_assignment.assignment(session.assignment_id).goals


def session_response(
    container: Container, session: Session, *, reveal_token: bool = False
) -> s.SessionOut:
    """`reveal_token`은 세션을 만든 요청의 응답에서만 켠다(토큰은 그때 한 번 내려간다)."""
    # 타이핑 허용은 답을 다루는 쪽의 규칙이다: 답을 실제로 다루는 demo 세션은 실제 시험과 같은 규칙을 따른다.
    typed = container.ai.for_answers(session.answer_handling).typed_answers_allowed
    out = session_out(
        container.get_session.view(session),
        typed_answers_allowed=typed,
        goals=session_goals(container, session),
        speech=container.speech,
    )
    recording = container.recordings.session_state(session.id, session.assignment_id)
    out = session_with_recording(out, *recording)
    return out.model_copy(update={"session_token": session.access_token}) if reveal_token else out


async def _parse_start(request: Request, container: Container) -> StartSessionCommand:
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file")
        name = form.get("student_name")
        if not isinstance(upload, StarletteUploadFile) or not isinstance(name, str):
            raise InvalidSourceError("student_name과 파일(file)이 필요합니다")
        content = await read_limited(
            upload, container.settings.max_upload_bytes, InvalidSourceError
        )
        scenario_raw = form.get("scenario")
        try:
            mode = SessionMode(str(form.get("mode") or "live"))
            exam_mode = ExamMode(str(form.get("exam_mode") or "voice_only"))
            scenario = DemoScenario(str(scenario_raw)) if scenario_raw else None
        except ValueError as exc:
            raise RequestValidationError(
                [
                    {
                        "loc": ["body", "mode"],
                        "msg": "mode/scenario 값이 올바르지 않습니다",
                        "type": "enum",
                    }
                ]
            ) from exc
        source: SourceRequest = FileSource(
            filename=upload.filename or "제출물",
            content=content,
            content_type=upload.content_type or "application/octet-stream",
            offline=mode is SessionMode.DEMO,
        )
        return StartSessionCommand(
            student_name=name, source=source, mode=mode, scenario=scenario, exam_mode=exam_mode
        )
    try:
        body = s.StartSessionIn.model_validate(await request.json())
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    except ValueError as exc:
        raise RequestValidationError(
            [{"loc": ["body"], "msg": "JSON 본문이 필요합니다", "type": "json"}]
        ) from exc
    src = body.source
    source = (
        GithubSource(url=src.url)
        if isinstance(src, s.GithubSourceIn)
        else SampleSource(src.sample_id)
    )
    return StartSessionCommand(
        student_name=body.student_name,
        source=source,
        mode=SessionMode(body.mode),
        scenario=DemoScenario(body.scenario) if body.scenario else None,
        exam_mode=ExamMode(body.exam_mode),
    )


IDEMPOTENCY_HEADER = "Idempotency-Key"
IDEMPOTENCY_KEY_MAX_CHARS = 200
AsyncFlag = Annotated[
    bool,
    Query(
        alias="async",
        description="true면 접수만 하고 바로 응답(202, status=generating). 질문은 뒤에서 만든다",
    ),
]


def idempotency_key(request: Request, scope: str) -> str | None:
    """`Idempotency-Key` 헤더. 같은 키라도 과제가 다르면 다른 요청으로 본다."""
    raw = (request.headers.get(IDEMPOTENCY_HEADER) or "").strip()
    if not raw:
        return None
    if len(raw) > IDEMPOTENCY_KEY_MAX_CHARS:
        raise RequestValidationError(
            [
                {
                    "loc": ["header", IDEMPOTENCY_HEADER],
                    "msg": f"{IDEMPOTENCY_KEY_MAX_CHARS}자 이내여야 합니다",
                    "type": "string_too_long",
                }
            ]
        )
    return f"{scope}:{raw}"


def pending_response(
    container: Container, pending: PendingStart, *, reveal_token: bool = False
) -> s.SessionOut:
    command = pending.command
    channels, surface = container.get_session.channels(pending.session_id, command.exam_mode)
    material = MaterialKind.CODE if command.source.kind == "github" else MaterialKind.PAGES
    sample_id = getattr(command.source, "sample_id", None)
    title: str | None = None
    if sample_id is not None:
        sample = next((x for x in container.list_samples.execute() if x.id == sample_id), None)
        if sample is not None:
            material, title = sample.kind, sample.title
    answers, scenario = container.start_session.plan_answers(command)
    out = pending_session_out(
        pending,
        title=title,
        channels=channels_out(channels, surface),
        rules=container.session_start.rules,
        typed_answers_allowed=container.ai.for_answers(answers).typed_answers_allowed,
        material=material,
        answers=answers,
        scenario=scenario,
    )
    assignment_id = command.assignment.id if command.assignment else None
    recording = container.recordings.session_state(pending.session_id, assignment_id)
    out = session_with_recording(out, *recording)
    return out.model_copy(update={"session_token": command.session_token}) if reveal_token else out


async def start_response(
    container: Container,
    command: StartSessionCommand,
    response: Response,
    *,
    key: str | None,
    run_async: bool,
) -> s.SessionOut:
    """동기(기본: 질문까지 만들어 201) 또는 비동기(`?async=1`: 접수만 하고 202) 시작."""
    if not run_async:
        session = await container.session_start.run(command, key)
        return session_response(container, session, reveal_token=True)
    started = container.session_start.begin(command, key)
    if isinstance(started, Session):
        return session_response(container, started, reveal_token=True)  # 같은 키로 이미 끝난 접수
    response.status_code = 202
    return pending_response(container, started, reveal_token=True)


@router.post("", response_model=s.SessionOut, status_code=201, openapi_extra=_START_OPENAPI)
async def start_session(
    request: Request, response: Response, container: ContainerDep, run_async: AsyncFlag = False
) -> s.SessionOut:
    """세션 시작(과제 없이). JSON(github/sample) 또는 multipart(파일: PDF·한글·워드·발표·사진)."""
    command = await _parse_start(request, container)
    key = idempotency_key(request, "sessions")
    return await start_response(container, command, response, key=key, run_async=run_async)


@router.get("/{session_id}", response_model=s.SessionOut)
def get_session(session_id: str, container: ContainerDep) -> s.SessionOut:
    """학생 화면 복구용 전체 상태(새로고침 후 이어 하기). 비동기 시작의 진행 상태도 여기서 본다."""
    pending = container.session_start.pending(session_id)
    if pending is not None:
        return pending_response(container, pending)
    return session_response(container, container.get_session.execute(session_id).session)


@router.post("/{session_id}/generation/retry", response_model=s.SessionOut)
async def retry_generation(
    session_id: str, response: Response, container: ContainerDep
) -> s.SessionOut:
    """실패한 질문 생성(`generation_failed`)을 같은 제출물로 다시 돌린다(파일을 다시 올리지 않는다)."""
    started = container.session_start.retry(session_id)
    if isinstance(started, Session):
        return session_response(container, started)
    response.status_code = 202
    return pending_response(container, started)


@router.get("/{session_id}/submission", response_model=s.SubmissionBodyOut)
def get_submission(session_id: str, container: ContainerDep) -> s.SubmissionBodyOut:
    """제출물 본문 전체. 학생·교수 화면이 같은 종이 위에 질문이 짚은 곳을 표시할 때 쓴다."""
    return submission_body_out(container.get_session.execute(session_id).session)


@router.get(
    "/{session_id}/pages/{page}.png",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "쪽 그림"}},
)
def get_page_image(
    session_id: str,
    page: int,
    container: ContainerDep,
    w: Annotated[int | None, Query(ge=360, le=2000, description="너비(px)")] = None,
) -> Response:
    """쪽 그림(PNG). 목록 썸네일은 `?w=360`."""
    png = container.get_page_image.execute(session_id, page, w)
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=86400, immutable"},
    )


@router.post(
    "/{session_id}/questions/{question_id}/turns/{turn_id}/answer",
    response_model=s.TurnAnswerOut,
)
async def answer_turn(
    *,
    session_id: str,
    question_id: str,
    turn_id: str,
    container: ContainerDep,
    duration_sec: Annotated[float, Form(ge=0)],
    audio: Annotated[UploadFile | None, File()] = None,
    transcript: Annotated[str | None, Form(max_length=4000)] = None,
    device_transcript: Annotated[
        str | None, Form(max_length=4000, description="녹음과 함께 보낸 브라우저 받아쓰기")
    ] = None,
    client_attempt_id: Annotated[
        str | None,
        Form(max_length=100, description="녹음마다 만든 id. 같은 id의 재전송은 같은 답이다"),
    ] = None,
    shown_at_ms: Annotated[int | None, Form()] = None,
    record_started_ms: Annotated[int | None, Form()] = None,
    speech_onset_ms: Annotated[int | None, Form()] = None,
    speech_segments: Annotated[str | None, Form(description="JSON [[start_ms,end_ms],...]")] = None,
    visibility_events: Annotated[
        str | None, Form(description='JSON [{"type":"hidden"|"visible","at_ms":0}]')
    ] = None,
    interjections_shown: Annotated[
        str | None, Form(description='JSON [{"id":"q1-i1","at_ms":0}]')
    ] = None,
) -> s.TurnAnswerOut:
    """턴 답변(같은 turn_id로 다시 보내면 재녹음 — 질문당 1번)."""
    clip = await read_audio(audio, container.settings.max_audio_bytes)
    telemetry = parse_telemetry(
        shown_at_ms=shown_at_ms,
        record_started_ms=record_started_ms,
        speech_onset_ms=speech_onset_ms,
        speech_segments=speech_segments,
        visibility_events=visibility_events,
        interjections_shown=interjections_shown,
    )
    result = await container.submit_turn_answer.execute(
        SubmitTurnAnswerCommand(
            session_id=session_id,
            question_id=question_id,
            turn_id=turn_id,
            answer=AnswerInput(
                duration_sec=duration_sec,
                audio=clip,
                typed_transcript=transcript,
                telemetry=telemetry,
                device_transcript=device_transcript,
            ),
            client_attempt_id=(client_attempt_id or "").strip() or None,
        )
    )
    next_turn: s.TurnOut | None = None
    if result.next_turn is not None:
        # 꼬리질문이 생기자마자 읽어 줄 소리를 만들기 시작한다(응답은 기다리지 않는다).
        container.speech.warm([result.next_turn.prompt])
        next_turn = turn_out(
            result.next_turn,
            speech=container.speech,
            session=container.get_session.execute(session_id).session,
            question_id=question_id,
        )
    return s.TurnAnswerOut(
        question_id=result.question_id,
        turn_id=result.turn_id,
        transcript=result.attempt.transcript,
        attempt=result.attempt.number,
        rerecords_left=result.rerecords_left,
        next_turn=next_turn,
        question_done=result.question_done,
        next_question_id=result.next_question_id,
    )


@router.post("/{session_id}/questions/{question_id}/tap", response_model=s.TapOut)
def submit_tap(
    session_id: str, question_id: str, body: s.TapIn, container: ContainerDep
) -> s.TapOut:
    """탭 과제 결과 기록(질문당 1번). 정답 여부는 학생에게 돌려주지 않는다."""
    raw = body.selected if isinstance(body.selected, list) else [body.selected]
    container.record_tap.execute(
        RecordTapCommand(
            session_id=session_id,
            question_id=question_id,
            selected=tuple(str(x) for x in raw),
            elapsed_ms=body.elapsed_ms,
        )
    )
    return s.TapOut(question_id=question_id)


@router.post("/{session_id}/complete", response_model=s.CompleteOut)
async def complete_session(session_id: str, container: ContainerDep) -> s.CompleteOut:
    """평가를 돌리고 리포트를 고정한다(멱등). 리포트 본문은 교수용 GET /report로 본다."""
    session = await container.complete_session.execute(session_id)
    return s.CompleteOut(session_id=session.id)


# ── 질문 읽어 주기 ───────────────────────────────────────────────────────


def speech_response(clip: SpeechClip) -> Response:
    headers = {"Cache-Control": "private, max-age=86400"}
    if clip.duration_ms is not None:
        headers["X-Speech-Duration-Ms"] = str(clip.duration_ms)
    return Response(content=clip.content, media_type=clip.content_type, headers=headers)


_SPEECH_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"content": {"audio/mpeg": {}}, "description": "문장을 읽어 주는 소리"}
}


@router.get(
    "/{session_id}/questions/{question_id}/turns/{turn_id}/speech",
    response_class=Response,
    responses=_SPEECH_RESPONSES,
)
async def turn_speech_audio(
    session_id: str, question_id: str, turn_id: str, container: ContainerDep
) -> Response:
    """그 턴의 문장(질문 또는 꼬리질문)을 읽어 주는 소리. 없으면 404 SPEECH_NOT_AVAILABLE — 글로 진행한다."""
    return speech_response(await container.speech.for_turn(session_id, question_id, turn_id))


@router.get(
    "/{session_id}/questions/{question_id}/speech",
    response_class=Response,
    responses=_SPEECH_RESPONSES,
)
async def question_speech_audio(
    session_id: str, question_id: str, container: ContainerDep
) -> Response:
    """질문 문장(본 턴)을 읽어 주는 소리."""
    turn_id = f"{question_id}-t1"
    return speech_response(await container.speech.for_turn(session_id, question_id, turn_id))
