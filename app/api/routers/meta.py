"""상태 확인 · 샘플 목록 · 시연 데이터."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api import schemas as s
from app.api.deps import ContainerDep, require_professor, require_usage_access
from app.api.mappers import assignment_out, criterion_out, session_list_item_out
from app.application.use_cases.profile import UpdateProfileCommand
from app.application.use_cases.speech import FIXED_LINES
from app.domain.profile import ProfessorProfile
from app.domain.session import SessionMode
from app.domain.usage import PurposeTotal

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/health", response_model=s.HealthOut)
def health(container: ContainerDep) -> s.HealthOut:
    status = container.ai_status
    return s.HealthOut(
        ai=s.AiStatusOut(
            question_generator=status.question_generator,
            follow_up=status.follow_up,
            evaluator=status.evaluator,
            transcriber=status.transcriber,
            style_detector=status.style_detector,
            speech=status.speech,
            handover=status.handover,
        ),
        auth=s.HealthAuthOut(
            professor_token_required=container.settings.professor_token is not None,
            session_token_required=container.settings.require_session_token,
        ),
        typed_answers_allowed={
            "live": container.ai.for_mode(SessionMode.LIVE).typed_answers_allowed,
            "demo": container.ai.for_mode(SessionMode.DEMO).typed_answers_allowed,
        },
        demo_answers="live" if container.ai.live_answers_available else "scripted",
        warnings=list(container.warnings),
    )


@router.get("/auth/professor", status_code=204, dependencies=[Depends(require_professor)])
def check_professor() -> Response:
    """교수 토큰이 맞는지 확인한다(토큰 입력 화면용). 맞으면 204, 아니면 401 PROFESSOR_UNAUTHORIZED.
    토큰을 설정하지 않은 서버는 늘 204다."""
    return Response(status_code=204)


USAGE_NOTE = (
    "추정치입니다. 이 서버가 사용량 장부를 쓰기 시작한 뒤 한 Anthropic 호출만 셉니다 — 장부 이전의 "
    "호출(예: 오늘 앞서 한 시험)과 다른 곳에서 같은 키로 한 호출은 빠져 있습니다. 실제 잔액은 "
    "Anthropic 콘솔(Billing)에서 확인하세요. 남은 금액 = 시작 금액(SEOLMYEONG_CREDIT_START_USD) − 추정 사용액."
)


def _usage_total(t: PurposeTotal) -> s.UsageTotalOut:
    return s.UsageTotalOut(
        key=t.purpose,
        calls=t.calls,
        input_tokens=t.input_tokens,
        output_tokens=t.output_tokens,
        cache_creation_input_tokens=t.cache_creation_input_tokens,
        cache_read_input_tokens=t.cache_read_input_tokens,
        cost_usd=round(t.cost_usd, 4),
        failed_calls=t.failed_calls,
        audio_seconds=round(t.audio_seconds, 1),
    )


@router.get("/usage", response_model=s.UsageOut, dependencies=[Depends(require_usage_access)])
def usage(container: ContainerDep) -> s.UsageOut:
    """AI 호출 사용량과 추정 비용·추정 잔액. 기본으로 꺼져 있다(404) — `SEOLMYEONG_USAGE_API_ENABLED=true`로
    켜고 교수 토큰을 보내야 열린다. 평소에는 서버에서 `python -m tools.usage_report`로 본다."""
    summary = container.get_usage.execute()
    return s.UsageOut(
        calls=summary.calls,
        failed_calls=summary.totals.failed_calls,
        estimated_spend_usd=round(summary.estimated_spend_usd, 4),
        credit_start_usd=summary.credit_start_usd,
        estimated_remaining_usd=round(summary.estimated_remaining_usd, 4),
        by_purpose=[_usage_total(t) for t in summary.by_purpose],
        by_model=[_usage_total(t) for t in summary.by_model],
        first_at=summary.first_at,
        last_at=summary.last_at,
        note=USAGE_NOTE,
        speech=s.SpeechUsageOut(
            calls=summary.speech_totals.calls,
            failed_calls=summary.speech_totals.failed_calls,
            audio_seconds=round(summary.speech_totals.audio_seconds, 1),
            estimated_spend_usd=round(summary.speech_totals.cost_usd, 4),
            by_purpose=[_usage_total(t) for t in summary.speech_by_purpose],
        ),
    )


@router.get("/speech/lines", response_model=list[s.SpeechLineOut])
async def speech_lines(container: ContainerDep) -> list[s.SpeechLineOut]:
    """학생이 듣는 고정 문장(연습 질문, "이어서 물을게요.")과 그 소리. 한 번 만들어 두고 계속 쓴다."""
    speech = container.speech
    speech.warm(FIXED_LINES.values())
    return [
        s.SpeechLineOut(
            id=name,
            text=text,
            speech_url=f"/api/speech/lines/{name}?v={speech.key(text)[:10]}"
            if speech.available
            else None,
            speech_duration_ms=speech.duration_ms(text),
        )
        for name, text in FIXED_LINES.items()
    ]


@router.get(
    "/speech/lines/{name}",
    response_class=Response,
    responses={200: {"content": {"audio/mpeg": {}}, "description": "고정 문장을 읽어 주는 소리"}},
)
async def speech_line_audio(name: str, container: ContainerDep) -> Response:
    clip = await container.speech.fixed_line(name)
    headers = {"Cache-Control": "public, max-age=86400"}
    if clip.duration_ms is not None:
        headers["X-Speech-Duration-Ms"] = str(clip.duration_ms)
    return Response(content=clip.content, media_type=clip.content_type, headers=headers)


@router.get("/samples", response_model=list[s.SampleOut])
def list_samples(container: ContainerDep) -> list[s.SampleOut]:
    return [
        s.SampleOut(
            id=x.id,
            title=x.title,
            kind=x.kind.value,
            description=x.description,
            major=x.major,
            assignment=s.AssignmentTemplateOut(
                course=x.assignment.course,
                title=x.assignment.title,
                instructions=x.assignment.instructions,
                goals=list(x.assignment.goals),
                criteria=[criterion_out(c) for c in x.assignment.criteria],
            )
            if x.assignment
            else None,
        )
        for x in container.list_samples.execute()
    ]


def _profile_out(p: ProfessorProfile) -> s.ProfileOut:
    return s.ProfileOut(
        school=p.school,
        department=p.department,
        professor_name=p.professor_name,
        semester=p.semester,
    )


@router.get("/profile", response_model=s.ProfileOut)
def get_profile(container: ContainerDep) -> s.ProfileOut:
    """교수 첫 화면 머리띠의 학교·학과·이름·학기. 정하기 전에는 모두 빈 문자열."""
    return _profile_out(container.get_profile.execute())


@router.put("/profile", response_model=s.ProfileOut, dependencies=[Depends(require_professor)])
def put_profile(body: s.ProfileIn, container: ContainerDep) -> s.ProfileOut:
    return _profile_out(
        container.update_profile.execute(
            UpdateProfileCommand(
                school=body.school,
                department=body.department,
                professor_name=body.professor_name,
                semester=body.semester,
            )
        )
    )


@router.post(
    "/demo/seed",
    response_model=s.DemoSeedOut,
    status_code=201,
    dependencies=[Depends(require_professor)],
)
async def seed_demo(
    container: ContainerDep,
    response: Response,
    reset: Annotated[
        bool, Query(description="true면 앞서 시드가 만든 과제·세션을 지우고 새로 만든다")
    ] = False,
) -> s.DemoSeedOut:
    """시연 과제 5개(간호·화학·경영·수학 손풀이·코드)와 반 학생들을 만든다. 교수 화면 시연용.

    이미 시연 데이터가 있으면 그대로 돌려준다(200, 과제·세션 id가 바뀌지 않는다 — 나눠 준 QR이
    끊기지 않게). `?reset=true`일 때만 지우고 새로 만든다. 교수가 만든 과제는 어느 쪽이든 그대로다.
    """
    # 시드는 몇 초 동안 계산만 한다(네트워크 없음). 따로 스레드에서 돌려, 그동안 다른 요청
    # (응시 중인 학생의 답변·조회)이 멈추지 않게 한다.
    result = await asyncio.to_thread(asyncio.run, container.seed_demo.execute(reset=reset))
    if not result.created:
        response.status_code = 200
    views = {v.assignment.id: v for v in container.list_assignments.execute()}
    return s.DemoSeedOut(
        assignments=[assignment_out(views[a.id]) for a in result.assignments],
        sessions=[session_list_item_out(x) for x in result.sessions],
        created=result.created,
    )
