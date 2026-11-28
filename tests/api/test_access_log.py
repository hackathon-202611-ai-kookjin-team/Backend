"""접속 로그: 주소에 실린 토큰은 값이 가려진 채로 남는다."""

from __future__ import annotations

import logging

import pytest

from app.api.access_log import TokenRedactingFilter, install_token_redaction, redact_tokens
from tests.api.client import make_client


def test_handover_token_in_urls_is_masked() -> None:
    """넘겨줘 녹음·쪽 그림 주소의 `?token=`도 가린다. 다른 이름 끝의 token(예: x_token)은 그대로 둔다."""
    assert redact_tokens("/api/handovers/h1/answers/a1/audio?token=own-er_1") == (
        "/api/handovers/h1/answers/a1/audio?token=***"
    )
    assert redact_tokens("/api/handovers/h1/x?v=2&token=abc") == "/api/handovers/h1/x?v=2&token=***"
    assert redact_tokens("/api/x?upload_token=keep") == "/api/x?upload_token=keep"
    assert redact_tokens("/api/handovers?draft=1") == "/api/handovers?draft=1"


def test_the_access_logger_never_writes_a_token(caplog: pytest.LogCaptureFixture) -> None:
    make_client()  # 앱을 만들면 필터가 붙는다
    make_client()
    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(item, TokenRedactingFilter) for item in access.filters) == 1
    install_token_redaction("test.access")
    logger = logging.getLogger("test.access")
    with caplog.at_level(logging.INFO, logger="test.access"):
        # uvicorn이 접속 로그를 적는 모양 그대로
        logger.info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:5000",
            "GET",
            "/api/handovers/h1/answers/a1/audio?token=own-secret",
            "1.1",
            200,
        )
    assert "own-secret" not in caplog.text
    assert '"GET /api/handovers/h1/answers/a1/audio?token=*** HTTP/1.1" 200' in caplog.text
