"""넘겨줘 경로(API.md §8). 토큰은 `X-Handover-Token`(헤더를 못 싣는 `<img>`·`<audio>`는 `?token=`).

토큰 확인은 유스케이스(`HandoverService.owner`·`successor`)가 한다: 토큰 없음 401, 다른 토큰·후임자 토큰으로
전임자 경로 403, 후임자 경로는 승인 전 409. 조회 응답에는 토큰이 늘 null이고, 만들기·시드 응답에만 실린다.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Annotated
from urllib.parse import quote as urlquote

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError

from app.api import schemas_handover as s
from app.api.deps import ContainerDep, read_audio, read_limited
from app.application.errors import InvalidSourceError
from app.application.handover_ports import StoredFile
from app.application.ports import SpeechClip
from app.application.use_cases.handover import (
    AnswerCommand,
    AnswerResult,
    AskResult,
    CreateHandoverCommand,
    HandoverService,
    NewDocument,
    VoiceEditApplyResult,
    VoiceEditCommand,
)
from app.domain.handover import (
    MINUTES_PER_QUESTION,
    SECTIONS,
    DocumentKind,
    Handover,
    HandoverQuestion,
    HandoverSentence,
    HandoverUnauthorizedError,
    SentenceBasis,
    Turn,
)

TOKEN_HEADER = "X-Handover-Token"
TOKEN_QUERY = "token"


def _token(request: Request) -> str | None:
    return request.headers.get(TOKEN_HEADER) or request.query_params.get(TOKEN_QUERY)


def require_handover_token(request: Request) -> None:
    """토큰이 아예 없으면 본문을 읽기 전에 401. 누구의 토큰인지는 유스케이스가 가린다."""
    if not _token(request):
        raise HandoverUnauthorizedError("토큰이 없습니다")


# 누구나: 만들기·시드(응답에 토큰이 실린다)
public_router = APIRouter(prefix="/api", tags=["handover"])
# 그 인수인계의 토큰(전임자·후임자)이 있어야 하는 경로
router = APIRouter(prefix="/api", tags=["handover"], dependencies=[Depends(require_handover_token)])


def speech_response(clip: SpeechClip) -> Response:
    """질문 읽어 주는 소리. 길이를 알면 `X-Speech-Duration-Ms`로 알린다."""
    headers = {"Cache-Control": "private, max-age=86400"}
    if clip.duration_ms is not None:
        headers["X-Speech-Duration-Ms"] = str(clip.duration_ms)
    return Response(content=clip.content, media_type=clip.content_type, headers=headers)


# ── 매퍼 ──────────────────────────────────────────────────────────────────


def handover_out(
    service: HandoverService, handover: Handover, *, reveal_tokens: bool = False
) -> s.HandoverOut:
    today = service.today(handover)
    plan = handover.plan(today)
    out = s.HandoverOut(
        id=handover.id,
        title=handover.title,
        owner_name=handover.owner_name,
        departure_date=handover.departure_date,
        complete_by=handover.complete_by,
        today=today,
        day_index=handover.day_index(today),
        phase=handover.phase(today).value,
        demo=handover.demo,
        documents=[
            s.HandoverDocumentOut(
                id=d.id, name=d.name, kind=d.kind.value, pages=d.pages, status=d.status.value
            )
            for d in handover.documents
        ],
        tasks_status=handover.tasks_status.value,
        tasks=[
            s.HandoverTaskOut(
                id=t.id,
                name=t.name,
                order=t.order,
                source=t.source.value,
                progress=handover.progress(t.id),
            )
            for t in handover.ordered_tasks()
        ],
        plan=s.PlanOut(
            questions_per_day=plan.questions_per_day,
            suggested_per_day=plan.suggested_per_day,
            total_questions=plan.total_questions,
            answered=plan.answered,
            days=plan.days,
            finish_date=plan.finish_date,
        ),
        progress=handover.progress(),
        approved_at=handover.approved_at,
        created_at=handover.created_at,
    )
    if reveal_tokens:
        out = out.model_copy(
            update={
                "owner_token": handover.owner_token,
                "successor_token": handover.successor_token,
                "successor_url": f"/handover/{handover.id}/successor?token={handover.successor_token}",
            }
        )
    return out


def turn_out(handover: Handover, question: HandoverQuestion, turn: Turn) -> s.TurnOut:
    return s.TurnOut(
        id=turn.id,
        kind=turn.kind.value,
        prompt=turn.prompt,
        quote=turn.quote,
        status="answered" if turn.answered else "pending",
        transcript=turn.transcript,
        speech_url=f"/api/handovers/{handover.id}/questions/{question.id}/turns/{turn.id}/speech"
        f"?v={speech_version(turn.prompt)}",
    )


def speech_version(prompt: str) -> str:
    """`speech_url`의 `?v=`: 문장의 지문. 문장이 바뀌면 주소가 바뀌어 브라우저 캐시를 피한다."""
    return hashlib.sha256(" ".join(prompt.split()).encode()).hexdigest()[:10]


def question_out(handover: Handover, question: HandoverQuestion) -> s.TodayQuestionOut:
    task = handover.task(question.task_id)
    anchor = question.anchor
    return s.TodayQuestionOut(
        id=question.id,
        task_id=question.task_id,
        task_name=task.name if task else "",
        kind=question.kind.value,
        status=question.status.value,
        scheduled_date=question.scheduled_date,
        anchor=s.AnchorOut(
            document_id=anchor.document_id,
            page=anchor.page,
            block=anchor.block,
            region_kind=anchor.region_kind
            if anchor.region_kind in ("text", "table", "figure")
            else "text",
            box=list(anchor.box) if anchor.box else None,
            label=anchor.label,
            excerpt=anchor.excerpt,
        )
        if anchor is not None
        else None,
        turns=[turn_out(handover, question, t) for t in question.turns],
    )


def basis_out(basis: SentenceBasis) -> s.BasisOut:
    return s.BasisOut(
        answer_id=basis.answer_id,
        question_id=basis.question_id,
        turn_id=basis.turn_id,
        quote=basis.quote,
        start_ms=basis.start_ms,
        end_ms=basis.end_ms,
    )


def sentence_out(sentence: HandoverSentence, today: date) -> s.SentenceOut:
    return s.SentenceOut(
        id=sentence.id,
        text=sentence.text,
        basis=[basis_out(b) for b in sentence.basis],
        edited=sentence.edited,
        original_text=sentence.original_text,
        raw=sentence.raw,
        masked=sentence.masked,
        pii_check=sentence.pii_check,
        changed_after_approval=sentence.changed_after_approval,
        added_on=sentence.added_on,
        is_new_today=sentence.added_on == today,
    )


def document_out(service: HandoverService, handover: Handover) -> s.HandoverDocumentViewOut:
    today = service.today(handover)
    tasks = []
    all_sentences = handover.sentences
    gaps_total = 0
    for task in handover.ordered_tasks():
        mine = handover.task_sentences(task.id)
        cells = {
            section.value: [sentence_out(x, today) for x in mine if x.section is section]
            for section in SECTIONS
        }
        task_gaps = handover.gaps(task.id)
        gaps_total += len(task_gaps)
        tasks.append(
            s.DocumentTaskOut(
                task_id=task.id,
                name=task.name,
                progress=handover.progress(task.id),
                sections=s.SectionsOut(**cells),
                gaps=[g.value for g in task_gaps],
            )
        )
    approval_notes = s.ApprovalNotesOut(
        gaps=gaps_total,
        raw_sentences=sum(1 for s_ in all_sentences if s_.raw),
        pii_check_sentences=sum(1 for s_ in all_sentences if s_.pii_check),
        audio_pii_notice=any(a.has_audio for a in handover.answers),
    )
    return s.HandoverDocumentViewOut(
        handover_id=handover.id,
        today=today,
        progress=handover.progress(),
        approved_at=handover.approved_at,
        approval_notes=approval_notes,
        tasks=tasks,
    )


def successor_document_out(service: HandoverService, handover: Handover) -> s.SuccessorDocumentOut:
    """§8-5와 같은 모양에서 `original_text`와 `approval_notes`를 뺀다."""
    full = document_out(service, handover)
    drop = {"original_text"}
    tasks = [
        s.SuccessorDocumentTaskOut(
            task_id=t.task_id,
            name=t.name,
            progress=t.progress,
            gaps=t.gaps,
            sections=s.SuccessorSectionsOut(
                **{
                    section.value: [
                        s.SuccessorSentenceOut(**x.model_dump(exclude=drop))
                        for x in getattr(t.sections, section.value)
                    ]
                    for section in SECTIONS
                }
            ),
        )
        for t in full.tasks
    ]
    return s.SuccessorDocumentOut(
        handover_id=full.handover_id,
        today=full.today,
        progress=full.progress,
        approved_at=full.approved_at,
        tasks=tasks,
    )


def answer_out(result: AnswerResult) -> s.AnswerOut:
    handover, question, answer = result.handover, result.question, result.answer
    changes = answer.changes
    return s.AnswerOut(
        question_id=question.id,
        turn_id=answer.turn_id,
        answer_id=answer.id,
        transcript=answer.transcript,
        masked=answer.masked,
        pii_check=answer.pii_check,
        next_turn=turn_out(handover, question, result.next_turn) if result.next_turn else None,
        question_done=question.is_done,
        document_changes=s.DocumentChangesOut(
            task_id=changes.task_id,
            added=list(changes.added),
            updated=list(changes.updated),
            dropped=changes.dropped,
            raw=changes.raw,
        )
        if changes is not None
        else None,
        progress=handover.progress(),
    )


def ask_out(result: AskResult) -> s.SuccessorAskOut:
    ask = result.ask
    return s.SuccessorAskOut(
        status=ask.status.value,
        answer=ask.answer,
        sentences=list(ask.sentence_ids),
        basis=[
            s.AskBasisOut(
                answer_id=b.answer_id, quote=b.quote, start_ms=b.start_ms, end_ms=b.end_ms
            )
            for b in result.basis
        ],
        forwarded_question_id=ask.forwarded_question_id,
    )


# ── 시작 설정 ─────────────────────────────────────────────────────────────


def _parse_task_names(raw: str | None) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        return ()
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _invalid("task_names", "JSON 문자열 배열이어야 합니다") from exc
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise _invalid("task_names", "JSON 문자열 배열이어야 합니다")
    return tuple(value)


def _invalid(field: str, message: str) -> RequestValidationError:
    return RequestValidationError([{"loc": ["body", field], "msg": message, "type": "value_error"}])


@public_router.post("/handovers", response_model=s.HandoverOut, status_code=201)
async def create_handover(
    *,
    container: ContainerDep,
    title: Annotated[str, Form(max_length=100)],
    owner_name: Annotated[str, Form()],
    departure_date: Annotated[date, Form()],
    files: Annotated[list[UploadFile] | None, File()] = None,
    kinds: Annotated[list[str] | None, Form()] = None,
    task_names: Annotated[str | None, Form(description="JSON 문자열 배열")] = None,
) -> s.HandoverOut:
    """인수인계를 만든다. 응답에만 `owner_token`·`successor_token`·`successor_url`이 실린다."""
    uploads = files or []
    kind_values = kinds or []
    documents = []
    for i, upload in enumerate(uploads):
        raw_kind = kind_values[i] if i < len(kind_values) and kind_values[i] else "other"
        try:
            kind = DocumentKind(raw_kind)
        except ValueError as exc:
            raise _invalid("kinds", f"알 수 없는 문서 종류예요({raw_kind})") from exc
        content = await read_limited(
            upload, container.settings.max_upload_bytes, InvalidSourceError
        )
        documents.append(
            NewDocument(
                name=upload.filename or f"문서{i + 1}",
                kind=kind,
                content=content,
                content_type=upload.content_type or "application/octet-stream",
            )
        )
    service = container.handover
    handover = await service.create(
        CreateHandoverCommand(
            title=title,
            owner_name=owner_name,
            departure_date=departure_date,
            documents=tuple(documents),
            task_names=_parse_task_names(task_names),
        )
    )
    return handover_out(service, handover, reveal_tokens=True)


@router.get("/handovers/{handover_id}", response_model=s.HandoverOut)
async def get_handover(
    handover_id: str, request: Request, container: ContainerDep
) -> s.HandoverOut:
    service = container.handover
    return handover_out(service, service.owner(handover_id, _token(request)))


@router.get(
    "/handovers/{handover_id}/documents/{document_id}/pages/{page}.png",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "문서 쪽 그림"}},
)
async def get_document_page(
    *,
    handover_id: str,
    document_id: str,
    page: int,
    request: Request,
    container: ContainerDep,
    w: Annotated[int | None, Query(ge=360, le=2000, description="너비(px)")] = None,
) -> Response:
    """문서 쪽 그림(PNG). 전임자, 또는 승인 뒤 후임자. `<img>`는 `?token=`, 목록 썸네일은 `?w=360`."""
    png = container.handover.page_image(handover_id, _token(request), document_id, page, w)
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=86400, immutable"},
    )


@router.put("/handovers/{handover_id}/tasks", response_model=s.HandoverOut)
async def put_tasks(
    handover_id: str, body: s.SetTasksIn, request: Request, container: ContainerDep
) -> s.HandoverOut:
    service = container.handover
    entries = [(t.id, t.name) for t in body.tasks]
    handover = service.set_tasks(handover_id, _token(request), entries)
    return handover_out(service, handover)


@router.put("/handovers/{handover_id}/plan", response_model=s.HandoverOut)
async def put_plan(
    handover_id: str, body: s.PlanIn, request: Request, container: ContainerDep
) -> s.HandoverOut:
    service = container.handover
    handover = service.change_plan(handover_id, _token(request), body.questions_per_day)
    return handover_out(service, handover)


@router.post("/handovers/{handover_id}/start", response_model=s.HandoverOut)
async def start_handover(
    handover_id: str, request: Request, container: ContainerDep
) -> s.HandoverOut:
    """업무마다 다섯 유형으로 질문을 만들고 날짜별로 나눈다(다 만들 때까지 기다린다)."""
    service = container.handover
    return handover_out(service, await service.start(handover_id, _token(request)))


# ── 오늘의 질문 ───────────────────────────────────────────────────────────


@router.post(
    "/handovers/{handover_id}/questions/{question_id}/skip",
    response_model=s.TodayQuestionOut,
)
async def skip_question(
    handover_id: str,
    question_id: str,
    body: s.SkipIn,
    request: Request,
    container: ContainerDep,
) -> s.TodayQuestionOut:
    service = container.handover
    token = _token(request)
    service.skip(handover_id, token, question_id, body.reason)
    handover = service.owner(handover_id, token)
    question = handover.question(question_id)
    return question_out(handover, question)


@router.get("/handovers/{handover_id}/today", response_model=s.TodayOut)
async def get_today(handover_id: str, request: Request, container: ContainerDep) -> s.TodayOut:
    service = container.handover
    handover, questions = service.today_questions(handover_id, _token(request))
    today = service.today(handover)
    return s.TodayOut(
        today=today,
        day_index=handover.day_index(today),
        estimated_minutes=MINUTES_PER_QUESTION * len(questions),
        done=sum(1 for q in questions if q.is_done),
        total=len(questions),
        questions=[question_out(handover, q) for q in questions],
    )


@router.post(
    "/handovers/{handover_id}/questions/{question_id}/turns/{turn_id}/answer",
    response_model=s.AnswerOut,
)
async def answer_turn(
    *,
    handover_id: str,
    question_id: str,
    turn_id: str,
    request: Request,
    container: ContainerDep,
    audio: Annotated[UploadFile | None, File()] = None,
    transcript: Annotated[str | None, Form()] = None,
    device_transcript: Annotated[str | None, Form()] = None,
    client_attempt_id: Annotated[str | None, Form()] = None,
    duration_sec: Annotated[float | None, Form(ge=0)] = None,
) -> s.AnswerOut:
    """타자 답(`transcript`)은 늘 허용. 녹음이면 서버 인식이 기준, 실패하면 `device_transcript`를 쓴다."""
    clip = await read_audio(audio, container.settings.max_audio_bytes)
    result = await container.handover.answer(
        AnswerCommand(
            handover_id=handover_id,
            question_id=question_id,
            turn_id=turn_id,
            token=_token(request),
            transcript=transcript,
            audio=StoredFile(clip.content, clip.filename, clip.content_type) if clip else None,
            device_transcript=device_transcript,
            duration_sec=duration_sec,
            client_attempt_id=client_attempt_id or None,
        )
    )
    return answer_out(result)


@router.get(
    "/handovers/{handover_id}/questions/{question_id}/turns/{turn_id}/speech",
    response_class=Response,
    responses={200: {"content": {"audio/mpeg": {}}, "description": "질문을 읽어 주는 소리"}},
)
async def get_speech(
    handover_id: str, question_id: str, turn_id: str, request: Request, container: ContainerDep
) -> Response:
    """질문 읽어 주기(`audio/mpeg`, `X-Speech-Duration-Ms`). 없으면 404 `SPEECH_NOT_AVAILABLE`(글로 진행)."""
    clip = await container.handover.speech(handover_id, _token(request), question_id, turn_id)
    return speech_response(clip)


# ── 인수인계서 ────────────────────────────────────────────────────────────


@router.get("/handovers/{handover_id}/document", response_model=s.HandoverDocumentViewOut)
async def get_document(
    handover_id: str, request: Request, container: ContainerDep
) -> s.HandoverDocumentViewOut:
    service = container.handover
    return document_out(service, service.document(handover_id, _token(request)))


@router.patch(
    "/handovers/{handover_id}/document/sentences/{sentence_id}",
    response_model=s.SentenceOut,
    responses={204: {"description": "빈 글이라 문장을 지웠다"}},
)
async def patch_sentence(
    handover_id: str,
    sentence_id: str,
    body: s.SentenceEditIn,
    request: Request,
    container: ContainerDep,
) -> s.SentenceOut | Response:
    service = container.handover
    token = _token(request)
    sentence = service.edit_sentence(handover_id, token, sentence_id, body.text)
    if sentence is None:
        return Response(status_code=204)
    handover = service.document(handover_id, token)
    return sentence_out(sentence, service.today(handover))


@router.post(
    "/handovers/{handover_id}/document/sentences/{sentence_id}/reask",
    response_model=s.TodayQuestionOut,
    status_code=201,
)
async def reask_sentence(
    handover_id: str,
    sentence_id: str,
    body: s.ReaskIn,
    request: Request,
    container: ContainerDep,
) -> s.TodayQuestionOut:
    """문장을 다시 묻게 한다. AI가 꼬리질문을 만들어 오늘 몫 맨 앞에 넣는다(`kind: reask`)."""
    service = container.handover
    token = _token(request)
    question = await service.reask(handover_id, token, sentence_id, body.note)
    handover = service.owner(handover_id, token)
    return question_out(handover, question)


@router.get("/handovers/{handover_id}/answers/{answer_id}/audio")
async def get_answer_audio(
    handover_id: str, answer_id: str, request: Request, container: ContainerDep
) -> Response:
    """녹음 듣기. 전임자·후임자(승인 뒤) 토큰 모두. 타자 답이면 404 `AUDIO_NOT_FOUND`."""
    clip = container.handover.audio(handover_id, _token(request), answer_id)
    return Response(content=clip.content, media_type=clip.content_type)


@router.get("/handovers/{handover_id}/voice-edit-audio/{audio_id}")
async def get_voice_edit_audio(
    handover_id: str, audio_id: str, request: Request, container: ContainerDep
) -> Response:
    """말로 고치기 녹음 듣기. 전임자·후임자(승인 뒤) 토큰 모두."""
    clip = container.handover.voice_edit_audio(handover_id, _token(request), audio_id)
    return Response(content=clip.content, media_type=clip.content_type)


@router.post("/handovers/{handover_id}/approve", response_model=s.HandoverOut)
async def approve_handover(
    handover_id: str, request: Request, container: ContainerDep, body: s.ApproveIn | None = None
) -> s.HandoverOut:
    service = container.handover
    accept = body.accept_gaps if body is not None else False
    return handover_out(service, service.approve(handover_id, _token(request), accept_gaps=accept))


# ── 시연 ──────────────────────────────────────────────────────────────────


@public_router.post("/demo/handover-seed", response_model=s.HandoverOut, status_code=201)
async def seed_handover(
    container: ContainerDep,
    response: Response,
    reset: Annotated[bool, Query(description="true면 시드가 만든 인수인계만 바꿔 끼운다")] = False,
) -> s.HandoverOut:
    """시연 인수인계(1·2일차 답이 채워진 채, 오늘 = 3일차). 이미 있으면 그대로(200). 토큰 포함."""
    service = container.handover
    result = await service.seed(reset=reset)
    if not result.created:
        response.status_code = 200
    return handover_out(service, result.handover, reveal_tokens=True)


@router.post("/handovers/{handover_id}/demo/next-day", response_model=s.HandoverOut)
async def next_day(handover_id: str, request: Request, container: ContainerDep) -> s.HandoverOut:
    service = container.handover
    return handover_out(service, service.next_day(handover_id, _token(request)))


# ── 후임자 ────────────────────────────────────────────────────────────────


@router.get("/handovers/{handover_id}/successor/document", response_model=s.SuccessorDocumentOut)
async def get_successor_document(
    handover_id: str, request: Request, container: ContainerDep
) -> s.SuccessorDocumentOut:
    service = container.handover
    return successor_document_out(service, service.successor_document(handover_id, _token(request)))


@router.post("/handovers/{handover_id}/successor/ask", response_model=s.SuccessorAskOut)
async def successor_ask(
    handover_id: str, body: s.SuccessorAskIn, request: Request, container: ContainerDep
) -> s.SuccessorAskOut:
    """근거 문장이 있으면 답, 없으면 전임자에게 넘긴다(지어내지 않는다)."""
    return ask_out(await container.handover.ask(handover_id, _token(request), body.question))


@router.get("/handovers/{handover_id}/successor/asked", response_model=list[s.AskedOut])
async def successor_asked(
    handover_id: str, request: Request, container: ContainerDep
) -> list[s.AskedOut]:
    return [
        s.AskedOut(
            question_id=item.ask.forwarded_question_id or "",
            question=item.ask.question,
            status="answered" if item.answered else "pending",
            asked_at=item.ask.asked_at,
        )
        for item in container.handover.asked(handover_id, _token(request))
    ]


# ── 말로 고치기 ───────────────────────────────────────────────────────────


@router.post(
    "/handovers/{handover_id}/document/voice-edit",
    response_model=s.VoiceEditProposalOut,
    status_code=201,
)
async def propose_voice_edit(
    *,
    handover_id: str,
    request: Request,
    container: ContainerDep,
    sentence_ids: Annotated[str, Form(description="JSON 문자열 배열")],
    audio: Annotated[UploadFile | None, File()] = None,
    device_transcript: Annotated[str | None, Form()] = None,
    duration_sec: Annotated[float | None, Form(ge=0)] = None,
    client_attempt_id: Annotated[str | None, Form()] = None,
) -> s.VoiceEditProposalOut:
    """말로 고치기 제안을 만든다. 문서는 아직 바뀌지 않는다."""
    try:
        ids: list[str] = json.loads(sentence_ids)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RequestValidationError([]) from exc
    clip = await read_audio(audio, container.settings.max_audio_bytes)
    proposal = await container.handover.propose_voice_edit(
        VoiceEditCommand(
            handover_id=handover_id,
            token=_token(request),
            sentence_ids=ids,
            audio=StoredFile(clip.content, clip.filename, clip.content_type) if clip else None,
            device_transcript=device_transcript,
            duration_sec=duration_sec,
            client_attempt_id=client_attempt_id or None,
        )
    )
    return s.VoiceEditProposalOut(
        proposal_id=proposal.id,
        task_id=proposal.task_id,
        instruction=proposal.instruction,
        before=[
            s.VoiceEditBeforeOut(id=b.id, section=b.section.value, text=b.text)
            for b in proposal.before
        ],
        after=[s.VoiceEditSentenceDraftOut(section=d.section, text=d.text) for d in proposal.after],
        fallback=proposal.fallback,
    )


@router.post(
    "/handovers/{handover_id}/document/voice-edit/{proposal_id}/apply",
    response_model=s.VoiceEditApplyOut,
)
async def apply_voice_edit(
    handover_id: str,
    proposal_id: str,
    request: Request,
    container: ContainerDep,
) -> s.VoiceEditApplyOut:
    """말로 고치기 제안을 반영한다."""
    result: VoiceEditApplyResult = await container.handover.apply_voice_edit(
        handover_id, _token(request), proposal_id
    )
    return s.VoiceEditApplyOut(
        document_changes=s.DocumentChangesOut(
            task_id=result.document_changes.task_id,
            added=result.document_changes.added,
            updated=result.document_changes.updated,
            dropped=0,
            raw=0,
        ),
        sentences=[
            s.VoiceEditSentenceOut(
                id=sent.id,
                task_id=sent.task_id,
                section=sent.section.value,
                text=sent.text,
                edited=sent.edited,
                original_text=sent.original_text,
                masked=sent.masked,
                pii_check=sent.pii_check,
                changed_after_approval=sent.changed_after_approval,
            )
            for sent in result.sentences
        ],
    )


@router.delete(
    "/handovers/{handover_id}/document/voice-edit/{proposal_id}",
    status_code=204,
)
async def discard_voice_edit(
    handover_id: str,
    proposal_id: str,
    request: Request,
    container: ContainerDep,
) -> None:
    """말로 고치기 제안을 버린다."""
    container.handover.discard_voice_edit(handover_id, _token(request), proposal_id)


# ── HWPX 내보내기 ─────────────────────────────────────────────────────────


def _hwpx_content_disposition(title: str) -> str:
    safe_title = title.strip().replace('"', "") or "인수인계서"
    encoded = urlquote(f"{safe_title}.hwpx", safe="")
    return f"attachment; filename=\"handover.hwpx\"; filename*=UTF-8''{encoded}"


@router.get(
    "/handovers/{handover_id}/export.hwpx",
    response_class=Response,
    responses={
        200: {
            "content": {"application/hwp+zip": {}},
            "description": "HWPX 인수인계서 파일",
            "headers": {"Content-Disposition": {"schema": {"type": "string"}}},
        }
    },
)
async def export_hwpx(
    handover_id: str,
    request: Request,
    container: ContainerDep,
) -> Response:
    """HWPX 내보내기. 전임자는 항상, 후임자는 승인 뒤만. 엔진 없으면 503."""
    service = container.handover
    hwpx_bytes = await service.export_hwpx(handover_id, _token(request))
    # 인수인계 제목을 Content-Disposition 파일명에 쓴다
    try:
        handover = service._load(handover_id)
        title = handover.title
    except Exception:
        title = "인수인계서"
    return Response(
        content=hwpx_bytes,
        media_type="application/hwp+zip",
        headers={"Content-Disposition": _hwpx_content_disposition(title)},
    )
