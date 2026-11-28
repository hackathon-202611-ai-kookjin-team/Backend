"""API.md가 코드와 어긋나지 않는지 본다(#8): 제한 시간, 오류 코드, 경로, 답변 요청의 필드."""

from __future__ import annotations

import re
from pathlib import Path

from app.api.errors import ERROR_SPECS, INTERNAL
from app.config import Settings
from app.domain.answer import AnswerRules
from app.main import create_app

API_MD = (Path(__file__).resolve().parents[2] / "API.md").read_text(encoding="utf-8")
SETTINGS = Settings(ai_mode="fake", anthropic_api_key=None, openai_api_key=None, store="memory",  # type: ignore[arg-type]
                    usage_ledger_path="", log_level="WARNING")  # fmt: skip
OPENAPI = create_app(SETTINGS).openapi()


def test_time_limits_in_the_document_are_the_ones_the_code_uses() -> None:
    rules = AnswerRules()
    assert (
        rules.main_time_limit_sec,
        rules.follow_up_time_limit_sec,
        rules.tap_time_limit_sec,
    ) == (
        SETTINGS.main_time_limit_sec,
        SETTINGS.follow_up_time_limit_sec,
        20,
    )
    example = re.search(r'"rules": \{[^}]+\}', API_MD)
    assert example is not None
    assert f'"main_time_limit_sec": {rules.main_time_limit_sec}' in example.group(0)
    assert f'"follow_up_time_limit_sec": {rules.follow_up_time_limit_sec}' in example.group(0)
    assert f'"tap_time_limit_sec": {rules.tap_time_limit_sec}' in example.group(0)
    assert (
        f"({rules.main_time_limit_sec}초)" in API_MD
        and f"({rules.follow_up_time_limit_sec}초)" in API_MD
    )
    for stale in (
        "(45초)",
        "(25초)",
        '"time_limit_sec": 45',
        '"time_limit_sec": 25',
        '"time_limit_sec": 8,',
    ):
        assert stale not in API_MD, stale


def test_every_error_code_the_server_can_send_is_documented() -> None:
    codes = {spec.code for spec in ERROR_SPECS.values()} | {INTERNAL.code, "VALIDATION_ERROR"}
    missing = sorted(code for code in codes if code not in API_MD)
    assert missing == []


def test_every_route_is_documented() -> None:
    def shape(path: str) -> str:
        return re.sub(r"\{[^}]+\}", "{}", path)

    documented = {shape(p) for p in re.findall(r"/api/[A-Za-z0-9_{}/.\-]+", API_MD)}
    documented |= {re.sub(r"/\{\}$", "", p) for p in documented}
    missing = sorted(
        path
        for path in OPENAPI["paths"]
        if not any(shape(path) == d or d.endswith(shape(path).removeprefix("/api/sessions/{}"))
                   for d in documented)
    )  # fmt: skip
    assert missing == []


def test_answer_request_fields_are_all_documented() -> None:
    path = "/api/sessions/{session_id}/questions/{question_id}/turns/{turn_id}/answer"
    body = OPENAPI["paths"][path]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
    name = body["$ref"].rsplit("/", 1)[-1]
    fields = OPENAPI["components"]["schemas"][name]["properties"]
    assert {"audio", "transcript", "device_transcript", "client_attempt_id", "duration_sec"} <= set(
        fields
    )
    missing = sorted(f for f in fields if f"`{f}`" not in API_MD)
    assert missing == []
