"""경로마다 누가 부를 수 있는지를 한 표로 고정한다.

앱의 모든 경로를 훑어 이 표와 맞춰 본다. 새 경로를 더하고 표에 넣지 않으면(= 누가 부를 수 있는지
정하지 않으면) 실패하고, 표에 적힌 대로 막혀 있지 않아도(실제로 불러 본다) 실패한다.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.client import make_client

Route = tuple[str, str]

# 누구나: 상태 확인, 넘겨줘 만들기·시드(응답에 그 인수인계의 토큰이 실린다)
PUBLIC: set[Route] = {
    ("GET", "/api/health"),
    ("POST", "/api/handovers"),
    ("POST", "/api/demo/handover-seed"),
}
# 넘겨줘(API.md §8-1): 그 인수인계의 `X-Handover-Token`(또는 `?token=`). 설정과 상관없이 늘 확인한다.
HANDOVER: set[Route] = {
    ("GET", "/api/handovers/{handover_id}"),
    ("GET", "/api/handovers/{handover_id}/documents/{document_id}/pages/{page}.png"),
    ("PUT", "/api/handovers/{handover_id}/tasks"),
    ("PUT", "/api/handovers/{handover_id}/plan"),
    ("POST", "/api/handovers/{handover_id}/start"),
    ("GET", "/api/handovers/{handover_id}/today"),
    ("POST", "/api/handovers/{handover_id}/questions/{question_id}/skip"),
    ("POST", "/api/handovers/{handover_id}/questions/{question_id}/turns/{turn_id}/answer"),
    ("GET", "/api/handovers/{handover_id}/questions/{question_id}/turns/{turn_id}/speech"),
    ("GET", "/api/handovers/{handover_id}/document"),
    ("PATCH", "/api/handovers/{handover_id}/document/sentences/{sentence_id}"),
    ("POST", "/api/handovers/{handover_id}/document/sentences/{sentence_id}/reask"),
    ("GET", "/api/handovers/{handover_id}/answers/{answer_id}/audio"),
    ("GET", "/api/handovers/{handover_id}/voice-edit-audio/{audio_id}"),
    ("POST", "/api/handovers/{handover_id}/approve"),
    ("POST", "/api/handovers/{handover_id}/demo/next-day"),
    ("GET", "/api/handovers/{handover_id}/successor/document"),
    ("POST", "/api/handovers/{handover_id}/successor/ask"),
    ("GET", "/api/handovers/{handover_id}/successor/asked"),
    ("POST", "/api/handovers/{handover_id}/document/voice-edit"),
    ("POST", "/api/handovers/{handover_id}/document/voice-edit/{proposal_id}/apply"),
    ("DELETE", "/api/handovers/{handover_id}/document/voice-edit/{proposal_id}"),
    ("GET", "/api/handovers/{handover_id}/export.hwpx"),
}
TABLE = PUBLIC | HANDOVER
METHODS = {"get", "post", "put", "patch", "delete"}


def app_routes(client: TestClient) -> set[Route]:
    """앱이 여는 모든 경로(OpenAPI 기준 — 이 앱은 스키마에서 숨기는 경로를 두지 않는다)."""
    paths: dict[str, dict[str, Any]] = client.app.openapi()["paths"]  # type: ignore[attr-defined]
    return {
        (method.upper(), path)
        for path, operations in paths.items()
        for method in operations
        if method in METHODS
    }


def concrete(path: str) -> str:
    path = path.replace("{page}", "1")
    return re.sub(r"\{[a-z_]+\}", "nope", path)


def test_every_route_is_in_the_table() -> None:
    with make_client() as client:
        routes = app_routes(client)
    assert not PUBLIC & HANDOVER
    unlisted = sorted(routes - TABLE)
    assert not unlisted, f"누가 부를 수 있는지 정하지 않은 새 경로: {unlisted}"
    assert not sorted(TABLE - routes), "표에만 있고 앱에는 없는 경로"
    # 주소에 인수인계 id가 있는데 공개인 경로는 없다
    assert not [route for route in PUBLIC if "{handover_id}" in route[1]]
    assert all("{handover_id}" in path for _, path in HANDOVER)


@pytest.mark.parametrize(("method", "path"), sorted(PUBLIC))
def test_public_routes_need_no_token(method: str, path: str) -> None:
    with make_client() as client:
        assert client.request(method, concrete(path)).status_code not in (401, 403), (method, path)


@pytest.mark.parametrize(("method", "path"), sorted(HANDOVER))
def test_handover_routes_reject_a_missing_or_wrong_token(method: str, path: str) -> None:
    """토큰 없음 401(본문을 읽기 전에). 토큰이 있으면 확인을 지나 다른 응답(없는 인수인계 404·본문 422)."""
    with make_client() as client:
        denied = client.request(method, concrete(path))
        assert denied.status_code == 401, (method, path, denied.text)
        assert denied.json()["code"] == "HANDOVER_UNAUTHORIZED"
        other = client.request(method, concrete(path), headers={"X-Handover-Token": "nope"})
        assert other.status_code in (404, 422), (method, path, other.text)
