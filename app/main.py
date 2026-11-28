"""앱 팩토리. `uv run uvicorn app.main:app --reload --port 8000`."""

from __future__ import annotations

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.access_log import install_token_redaction
from app.api.errors import install_error_handlers
from app.api.routers import handovers, meta
from app.config import Settings, get_settings
from app.container import Container, build_container


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    install_token_redaction()  # 주소로 온 토큰(?token=…)이 접속 로그에 남지 않게
    built = container or build_container(settings)

    app = FastAPI(
        title="넘겨줘 API",
        description="떠나는 담당자의 업무 문서를 근거로 묻고, 답을 인수인계서로 정리하는 인터뷰 서비스. "
        "AI는 질문만 하고, 노하우는 전임자의 것이다.",
        version="0.3.0",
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
    app.include_router(handovers.public_router)  # 넘겨줘(API.md)
    app.include_router(handovers.router)
    return app


app = create_app()
