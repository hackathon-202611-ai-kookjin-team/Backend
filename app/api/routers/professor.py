"""교수 화면: 학생×질문 목록, 리포트(근거·확인 신호·타임라인), 판정, 대면 확인, 녹음 재생."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api import schemas as s
from app.api.deps import ContainerDep, require_media_access, require_professor
from app.api.mappers import (
    adjust_value,
    face_check_out,
    question_out,
    report_out,
    session_list_item_out,
    verdict_label,
)
from app.api.routers.student import session_goals
from app.application.use_cases.evidence import FrameRef
from app.application.use_cases.get_answer_audio import GetAnswerAudioQuery
from app.application.use_cases.question_editing import (
    EditQuestionPromptCommand,
    RegenerateQuestionCommand,
)
from app.application.use_cases.record_face_check import RecordFaceCheckCommand
from app.application.use_cases.record_judgment import RecordJudgmentCommand
from app.container import Container
from app.domain.assessment import Verdict
from app.domain.exam import ChannelKind
from app.domain.integrity import SIGNAL_LABELS, FaceCheckStatus
from app.domain.session import Session

# `router`의 모든 경로는 교수 전용이다(AI 판정·확인 신호·탭 정답·증거·질문 손보기).
# 라우터에 걸어 두어, 여기에 새 경로를 더해도 교수 토큰 확인이 빠지지 않는다.
router = APIRouter(
    prefix="/api/sessions", tags=["professor"], dependencies=[Depends(require_professor)]
)
# 교수 화면이 `<audio>`·`<img>`로 여는 녹음·증거 프레임. 교수 토큰만 켠 서버에서는 열려 있고,
# 세션 토큰 강제를 켜면 교수 토큰(헤더 또는 `?professor_token=`)을 본다 — deps.require_media_access.
_MEDIA = [Depends(require_media_access)]
media_router = APIRouter(prefix="/api/sessions", tags=["professor"], dependencies=_MEDIA)
frames_router = APIRouter(prefix="/api/frames", tags=["professor"], dependencies=_MEDIA)


@router.get("", response_model=list[s.SessionListItemOut])
def list_sessions(
    container: ContainerDep,
    assignment_id: Annotated[str | None, Query(description="이 과제의 세션만")] = None,
) -> list[s.SessionListItemOut]:
    return [session_list_item_out(x) for x in container.list_sessions.execute(assignment_id)]


@router.get("/{session_id}/report", response_model=s.ReportOut)
def get_report(session_id: str, container: ContainerDep) -> s.ReportOut:
    session = container.get_report.execute(session_id)
    return _with_recordings(container, _report(container, session))


@router.post("/{session_id}/reevaluate", response_model=s.ReportOut)
async def reevaluate(
    session_id: str, container: ContainerDep, body: s.ReevaluateIn | None = None
) -> s.ReportOut:
    """AI 평가를 다시 돌린다(평가 호출이 실패해 "규칙 기반 평가"로 남은 질문을 되살릴 때).

    답·녹음·교수 판정은 그대로다. 완료 전이면 409 REPORT_NOT_READY.
    """
    session = await container.complete_session.reevaluate(
        session_id,
        body.question_id if body else None,
        only_rule_based=body.only_rule_based if body else False,
    )
    return _with_recordings(container, _report(container, session))


def _report(container: Container, session: Session) -> s.ReportOut:
    """리포트 항목의 기준 배점은 과제의 지금 기준 값(배점을 고치면 따라 바뀐다)."""
    weights: tuple[int, ...] = ()
    if session.assignment_id is not None:
        assignment = container.get_assignment.assignment(session.assignment_id)
        weights = tuple(c.weight for c in assignment.criteria)
    return report_out(session, session_goals(container, session), weights)


def _with_recordings(container: Container, report: s.ReportOut) -> s.ReportOut:
    """리포트에 "녹화 보기"를 띄울 수 있게 영상이 있는지 싣는다."""
    available = container.recordings.available(report.session_id)
    return report.model_copy(update={"recordings_available": available})


# ── 응시 전 질문 손보기(교수: 미리 보기·검수) ─────────────────────────────


@router.post("/{session_id}/questions/{question_id}/regenerate", response_model=s.QuestionOut)
async def regenerate_question(
    session_id: str,
    question_id: str,
    container: ContainerDep,
    body: s.RegenerateIn | None = None,
) -> s.QuestionOut:
    """같은 기준·출제 틀 안에서 질문 하나를 다시 만든다. 미리 보기·검수 대기에서만(아니면 409 QUESTION_LOCKED)."""
    await container.regenerate_question.execute(
        RegenerateQuestionCommand(
            session_id=session_id,
            question_id=question_id,
            instruction=body.instruction if body else None,
        )
    )
    return _question_response(container, session_id, question_id)


@router.patch("/{session_id}/questions/{question_id}", response_model=s.QuestionOut)
def patch_question(
    session_id: str, question_id: str, body: s.QuestionPatchIn, container: ContainerDep
) -> s.QuestionOut:
    """질문 문장 고치기(짚은 곳은 그대로). 미리 보기·검수 대기에서만(아니면 409 QUESTION_LOCKED)."""
    container.edit_question.execute(
        EditQuestionPromptCommand(
            session_id=session_id, question_id=question_id, prompt=body.prompt
        )
    )
    return _question_response(container, session_id, question_id)


def _question_response(container: Container, session_id: str, question_id: str) -> s.QuestionOut:
    session = container.get_session.execute(session_id).session
    return question_out(
        session.progress(question_id),
        session,
        session_goals(container, session),
        container.speech,
        include_professor_details=True,
    )


@router.put("/{session_id}/questions/{question_id}/judgment", response_model=s.JudgmentOut)
def put_judgment(
    session_id: str, question_id: str, body: s.JudgmentIn, container: ContainerDep
) -> s.JudgmentOut:
    """교수 최종 판정(null이면 지움). AI 판정은 그대로 남는다."""
    verdict = Verdict(body.verdict) if body.verdict else None
    item = container.record_judgment.execute(
        RecordJudgmentCommand(
            session_id=session_id,
            question_id=question_id,
            verdict=verdict,
            adjust=body.adjust,
            comment=body.comment,
        )
    )
    session = container.get_session.execute(session_id).session
    return s.JudgmentOut(
        question_id=item.question.id,
        professor_verdict=body.verdict,
        professor_verdict_label_ko=verdict_label(verdict),
        professor_adjust=adjust_value(item.professor_adjust),
        professor_comment=item.professor_comment,
        reviewed_count=session.reviewed_count,
    )


@router.post("/{session_id}/check", response_model=s.FaceCheckOut)
def record_face_check(
    session_id: str, body: s.FaceCheckIn, container: ContainerDep
) -> s.FaceCheckOut:
    """3분 대면 확인 일정·결과 메모."""
    container.record_face_check.execute(
        RecordFaceCheckCommand(
            session_id=session_id, status=FaceCheckStatus(body.status), note=body.note
        )
    )
    out = face_check_out(container.get_session.execute(session_id).session)
    assert out is not None
    return out


@media_router.get(
    "/{session_id}/questions/{question_id}/turns/{turn_id}/audio",
    response_class=Response,
    responses={200: {"content": {"audio/webm": {}}, "description": "녹음 원본"}},
)
def get_audio(
    session_id: str,
    question_id: str,
    turn_id: str,
    container: ContainerDep,
    attempt: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    clip = container.get_answer_audio.execute(
        GetAnswerAudioQuery(
            session_id=session_id, question_id=question_id, turn_id=turn_id, attempt=attempt
        )
    )
    return Response(
        content=clip.content,
        media_type=clip.content_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/{session_id}/evidence", response_model=s.EvidenceOut)
def get_evidence(
    session_id: str,
    container: ContainerDep,
    question_id: Annotated[str | None, Query()] = None,
) -> s.EvidenceOut:
    """확인 신호가 있는 순간 앞뒤 10초의 화면·웹캠·측면 프레임(전체 녹화를 볼 필요 없게)."""
    windows = container.get_evidence.execute(session_id, question_id)

    def refs(window_frames: tuple[FrameRef, ...]) -> list[s.EvidenceFrameOut]:
        return [
            s.EvidenceFrameOut(id=f.id, at_ms=f.at_ms, url=f"/api/frames/{f.id}")
            for f in window_frames
        ]

    return s.EvidenceOut(
        session_id=session_id,
        question_id=question_id,
        windows=[
            s.EvidenceWindowOut(
                start_ms=w.start_ms,
                end_ms=w.end_ms,
                reason_codes=[c.value for c in w.reason_codes],
                reason_labels_ko=[SIGNAL_LABELS[c] for c in w.reason_codes],
                frames=s.EvidenceFramesOut(
                    screen=refs(w.frames[ChannelKind.SCREEN]),
                    webcam=refs(w.frames[ChannelKind.WEBCAM]),
                    side=refs(w.frames[ChannelKind.SIDE_CAMERA]),
                ),
            )
            for w in windows
        ],
    )


@frames_router.get(
    "/{frame_id}",
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}, "description": "프레임 이미지"}},
)
def get_frame(frame_id: str, container: ContainerDep) -> Response:
    frame = container.get_frame.execute(frame_id)
    return Response(
        content=frame.content,
        media_type=frame.content_type,
        headers={"Cache-Control": "private, max-age=86400"},
    )
