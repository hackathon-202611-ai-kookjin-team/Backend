"""앱 팩토리. `uv run uvicorn app.main:app --reload --port 8000`."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.access_log import install_token_redaction
from app.api.deps import require_session_access
from app.api.errors import install_error_handlers
from app.api.routers import (
    assignment_views,
    assignments,
    courses,
    exam,
    handovers,
    meta,
    professor,
    recordings,
    results,
    student,
)
from app.config import Settings, get_settings
from app.container import Container, build_container


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    install_token_redaction()  # 주소로 온 토큰(?professor_token=…)이 접속 로그에 남지 않게
    built = container or build_container(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # 보관 기간이 지난 녹화를 지우고, 열린 채 남은 녹화를 재생할 수 있게 정리한다
        await built.recordings.startup()
        # 예전 시드가 이름에 붙인 "(시연-낭독)"을 저장된 시드 응시에서 뗀다(이슈 #17, 다시 돌면 아무것도 안 함)
        built.seed_demo.strip_legacy_name_tags()
        yield
        await built.recordings.aclose()
        await built.aclose()

    app = FastAPI(
        title="설명해봐 API",
        description="제출물의 특정 줄·문단을 묻는 구술 확인 서비스. AI는 근거만 제시하고, 판단은 교수가 한다.",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.container = built
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    install_error_handlers(app)
    app.include_router(meta.router)
    app.include_router(student.router)
    app.include_router(professor.router)
    app.include_router(professor.media_router)
    app.include_router(professor.frames_router)
    # 원격 시험 채널(페어링·프레임·관찰)도 그 세션의 토큰을 확인한다. 휴대폰의 측면 프레임은
    # 업로드 토큰으로 따로 인증하고, QR 토큰 교환(`/api/pair/…`)은 주소에 세션이 없어 그대로다.
    app.include_router(exam.router, dependencies=[Depends(require_session_access)])
    app.include_router(assignments.router)
    app.include_router(assignment_views.router)
    app.include_router(recordings.student_router)
    app.include_router(recordings.professor_router)
    app.include_router(results.professor_router)
    app.include_router(results.student_router)
    app.include_router(courses.router)
    app.include_router(handovers.public_router)  # 넘겨줘(API.md §8)
    app.include_router(handovers.router)
    return app


app = create_app()
