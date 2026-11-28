"""예외 → HTTP 문제 상세(problem+json) 응답.

모든 오류 응답은 같은 모양이다:
    {"type", "title", "status", "code", "message"(한국어, 사용자용), "detail"(개발자용), "instance"}
`code`는 바뀌지 않는 식별자라 프런트엔드가 분기에 쓸 수 있다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.application import errors as app_errors
from app.domain import errors as domain_errors
from app.domain import handover as handover_domain

logger = logging.getLogger(__name__)
PROBLEM_JSON = "application/problem+json"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    status: int
    code: str
    message: str
    use_detail_as_message: bool = False  # 예외 메시지가 이미 사용자용 한국어 문장일 때


ERROR_SPECS: dict[type[Exception], ErrorSpec] = {
    # 도메인
    domain_errors.QuestionNotFoundError: ErrorSpec(
        404, "QUESTION_NOT_FOUND", "질문을 찾을 수 없어요."
    ),
    domain_errors.TurnNotFoundError: ErrorSpec(
        404, "TURN_NOT_FOUND", "이미 바뀌었거나 없는 질문 차례예요. 화면을 새로고침해 주세요."
    ),
    domain_errors.TurnNotAnswerableError: ErrorSpec(409, "TURN_NOT_ANSWERABLE", "", True),
    domain_errors.InvalidTransitionError: ErrorSpec(
        409, "INVALID_TRANSITION", "지금은 할 수 없는 동작이에요."
    ),
    domain_errors.EmptyAnswerError: ErrorSpec(
        422, "EMPTY_ANSWER", "답변이 들리지 않았어요. 다시 녹음해 주세요."
    ),
    domain_errors.DomainError: ErrorSpec(400, "DOMAIN_ERROR", "요청을 처리할 수 없어요."),
    # 애플리케이션
    app_errors.PageNotFoundError: ErrorSpec(404, "PAGE_NOT_FOUND", "쪽 그림을 찾을 수 없어요."),
    app_errors.ConcurrentUpdateError: ErrorSpec(
        409, "CONCURRENT_UPDATE", "다른 요청과 겹쳤어요. 잠시 후 다시 시도해 주세요."
    ),
    app_errors.InvalidSourceError: ErrorSpec(422, "INVALID_SOURCE", "", True),
    app_errors.SourceUnavailableError: ErrorSpec(503, "SOURCE_UNAVAILABLE", "", True),
    app_errors.EmptySourceError: ErrorSpec(422, "EMPTY_SOURCE", "", True),
    app_errors.InvalidAnswerInputError: ErrorSpec(422, "INVALID_ANSWER_INPUT", "", True),
    app_errors.TranscriptionError: ErrorSpec(
        503, "TRANSCRIPTION_FAILED", "음성 인식에 실패했어요. 같은 녹음을 다시 보내 주세요."
    ),
    app_errors.AudioNotFoundError: ErrorSpec(404, "AUDIO_NOT_FOUND", "저장된 녹음이 없어요."),
    app_errors.SpeechNotAvailableError: ErrorSpec(
        404,
        "SPEECH_NOT_AVAILABLE",
        "질문을 읽어 주는 소리를 준비하지 못했어요. 글로 진행해 주세요.",
    ),
    app_errors.SpeechSynthesisError: ErrorSpec(
        404,
        "SPEECH_NOT_AVAILABLE",
        "질문을 읽어 주는 소리를 준비하지 못했어요. 글로 진행해 주세요.",
    ),
    # 넘겨줘(API.md §8)
    handover_domain.HandoverUnauthorizedError: ErrorSpec(
        401, "HANDOVER_UNAUTHORIZED", "인수인계 링크를 다시 확인해 주세요."
    ),
    handover_domain.HandoverForbiddenError: ErrorSpec(
        403, "HANDOVER_FORBIDDEN", "이 인수인계를 열 수 있는 링크가 아니에요."
    ),
    handover_domain.DemoOnlyError: ErrorSpec(
        403, "DEMO_ONLY", "시연용 인수인계에서만 다음 날로 넘길 수 있어요."
    ),
    handover_domain.HandoverNotFoundError: ErrorSpec(
        404, "HANDOVER_NOT_FOUND", "인수인계를 찾을 수 없어요. 링크를 다시 확인해 주세요."
    ),
    handover_domain.SentenceNotFoundError: ErrorSpec(
        404, "SENTENCE_NOT_FOUND", "그 문장을 찾을 수 없어요. 화면을 새로고침해 주세요."
    ),
    handover_domain.AlreadyStartedError: ErrorSpec(
        409, "ALREADY_STARTED", "이미 인터뷰를 시작했어요."
    ),
    handover_domain.NotApprovedYetError: ErrorSpec(
        409, "NOT_APPROVED_YET", "아직 전임자가 확인 중이에요."
    ),
    handover_domain.GapsRemainError: ErrorSpec(
        409, "GAPS_REMAIN", "아직 비어 있는 칸이 있어요. 확인한 뒤 다시 승인해 주세요."
    ),
    handover_domain.MovedReadOnlyError: ErrorSpec(
        409, "MOVED_READ_ONLY", "발령 뒤에는 인수인계서를 바꿀 수 없어요."
    ),
    handover_domain.ProposalNotFoundError: ErrorSpec(
        404, "PROPOSAL_NOT_FOUND", "그 제안을 찾을 수 없어요. 화면을 새로고침해 주세요."
    ),
    handover_domain.ProposalStaleError: ErrorSpec(
        409, "PROPOSAL_STALE", "제안한 뒤 문장이 바뀌었어요. 다시 고쳐 주세요."
    ),
    handover_domain.ExportUnavailableError: ErrorSpec(
        503, "EXPORT_UNAVAILABLE", "HWPX 내보내기 엔진이 준비되지 않았어요."
    ),
    handover_domain.ExportFailedError: ErrorSpec(
        503, "EXPORT_FAILED", "HWPX 내보내기에 실패했어요. 잠시 후 다시 시도해 주세요."
    ),
    handover_domain.DepartureTooSoonError: ErrorSpec(422, "DEPARTURE_TOO_SOON", "", True),
    handover_domain.NoTasksError: ErrorSpec(
        422, "NO_TASKS", "업무를 하나 이상 넣은 뒤 시작해 주세요."
    ),
    handover_domain.InvalidHandoverError: ErrorSpec(422, "VALIDATION_ERROR", "", True),
}

INTERNAL = ErrorSpec(500, "INTERNAL_ERROR", "서버에서 문제가 생겼어요. 잠시 후 다시 시도해 주세요.")


def spec_for(exc: Exception) -> ErrorSpec:
    for cls in type(exc).__mro__:
        spec = ERROR_SPECS.get(cls)
        if spec is not None:
            return spec
    return INTERNAL


def _kebab(code: str) -> str:
    return code.lower().replace("_", "-")


def problem(
    request: Request,
    *,
    status: int,
    code: str,
    message: str,
    detail: str | None = None,
    extra: dict[str, object] | None = None,
) -> JSONResponse:
    body: dict[str, object] = {
        "type": f"/problems/{_kebab(code)}",
        "title": code.replace("_", " ").capitalize(),
        "status": status,
        "code": code,
        "message": message,
        "detail": detail,
        "instance": request.url.path,
    }
    if extra:
        body.update(extra)
    return JSONResponse(status_code=status, content=body, media_type=PROBLEM_JSON)


async def _handle_known(request: Request, exc: Exception) -> JSONResponse:
    spec = spec_for(exc)
    detail = str(exc) or None
    message = detail if spec.use_detail_as_message and detail else spec.message
    if spec.status >= 500:
        logger.warning("%s: %s", spec.code, detail)
    extra: dict[str, object] | None = None
    if isinstance(exc, handover_domain.GapsRemainError):
        extra = {"gaps": exc.gaps}  # 업무 id → 빈 칸(화면이 경고에 쓴다)
    return problem(
        request, status=spec.status, code=spec.code, message=message, detail=detail, extra=extra
    )


async def _handle_validation(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
        for e in exc.errors()
    ]
    return problem(
        request,
        status=422,
        code="VALIDATION_ERROR",
        message="입력 형식이 올바르지 않아요.",
        detail="; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in errors),
        extra={"errors": errors},
    )


async def _handle_http(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "PAYLOAD_TOO_LARGE"}.get(
        exc.status_code, "HTTP_ERROR"
    )
    message = {404: "찾을 수 없는 주소예요.", 413: "파일이 너무 커요."}.get(
        exc.status_code, "요청을 처리할 수 없어요."
    )
    return problem(
        request, status=exc.status_code, code=code, message=message, detail=str(exc.detail)
    )


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("처리하지 못한 오류", exc_info=exc)
    return problem(request, status=500, code=INTERNAL.code, message=INTERNAL.message)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(domain_errors.DomainError, _handle_known)
    app.add_exception_handler(app_errors.ApplicationError, _handle_known)
    app.add_exception_handler(RequestValidationError, _handle_validation)
    app.add_exception_handler(StarletteHTTPException, _handle_http)
    app.add_exception_handler(Exception, _handle_unexpected)
