"""API 테스트용 앱 클라이언트: 메모리 저장소, 실제 AI 없음, 사용량 장부 없음."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def make_client(**overrides: Any) -> TestClient:
    options: dict[str, Any] = {"usage_ledger_path": "", "store": "memory", **overrides}
    settings = Settings(
        ai_mode="fake",  # type: ignore[arg-type]
        anthropic_api_key=None,
        openai_api_key=None,
        log_level="WARNING",
        **options,
    )
    return TestClient(create_app(settings))
