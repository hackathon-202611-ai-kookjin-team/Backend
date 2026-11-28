"""경로마다 누가 부를 수 있는지를 한 표로 고정한다.

앱의 모든 경로를 훑어 이 표와 맞춰 본다. 새 경로를 더하고 표에 넣지 않으면(= 누가 부를 수 있는지
정하지 않으면) 실패하고, 표에 적힌 대로 막혀 있지 않아도(토큰을 모두 켠 서버에 실제로 불러 본다) 실패한다.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_flow import make_client

Route = tuple[str, str]

# 교수 토큰(require_professor). 토큰을 설정하지 않은 서버에서는 열려 있다.
PROFESSOR: set[Route] = {
    ("GET", "/api/auth/professor"),
    ("PUT", "/api/profile"),
    ("POST", "/api/demo/seed"),
    ("GET", "/api/sessions"),
    ("GET", "/api/sessions/{session_id}/report"),
    ("POST", "/api/sessions/{session_id}/reevaluate"),
    ("POST", "/api/sessions/{session_id}/questions/{question_id}/regenerate"),
    ("PATCH", "/api/sessions/{session_id}/questions/{question_id}"),
    ("PUT", "/api/sessions/{session_id}/questions/{question_id}/judgment"),
    ("POST", "/api/sessions/{session_id}/check"),
    ("GET", "/api/sessions/{session_id}/evidence"),
    ("POST", "/api/assignments"),
    ("GET", "/api/assignments"),
    ("GET", "/api/assignments/{assignment_id}"),
    ("PUT", "/api/assignments/{assignment_id}"),
    ("PUT", "/api/assignments/{assignment_id}/grading"),
    ("PUT", "/api/assignments/{assignment_id}/results"),
    ("POST", "/api/assignments/rubric-draft"),
    ("POST", "/api/assignments/goals"),
    ("POST", "/api/assignments/{assignment_id}/preview"),
    ("GET", "/api/assignments/{assignment_id}/review"),
    ("POST", "/api/assignments/{assignment_id}/review/approve"),
    ("GET", "/api/assignments/{assignment_id}/map"),
    # 성적표·한눈에·기준별 답·여러 답 판단(§5-3). CSV는 내려받기 링크용으로 `?professor_token=`도 받는다
    ("GET", "/api/assignments/{assignment_id}/grades"),
    ("GET", "/api/assignments/{assignment_id}/grades.csv"),
    ("GET", "/api/assignments/{assignment_id}/overview"),
    ("GET", "/api/assignments/{assignment_id}/criteria/{index}/answers"),
    ("PUT", "/api/assignments/{assignment_id}/judgments"),
    # 수업 단위 보기·수업 노트
    ("GET", "/api/courses"),
    ("GET", "/api/courses/overview"),
    ("POST", "/api/courses/notes/emphasis"),
    ("DELETE", "/api/courses/notes/emphasis/{note_id}"),
    ("PUT", "/api/courses/notes/stuck"),
    # 응시 녹화는 교수만 본다. 영상 주소는 `<video>`가 헤더를 못 실어 `?professor_token=`도 받는다
    # (아래 MEDIA와 달리 교수 토큰만 켠 서버에서도 막혀 있다 — 학생의 얼굴·화면이 담긴다).
    ("GET", "/api/sessions/{session_id}/recordings"),
    ("GET", "/api/sessions/{session_id}/recordings/{source}/media"),
    ("DELETE", "/api/sessions/{session_id}/recordings"),
}
# 기본으로 꺼져 있고(404), 켜도 교수 토큰이 설정돼 있고 맞아야 열린다(require_usage_access).
USAGE: set[Route] = {("GET", "/api/usage")}
# 교수 화면의 녹음·증거 프레임(require_media_access): 세션 토큰 강제를 켰을 때만 교수 토큰을 본다.
MEDIA: set[Route] = {
    ("GET", "/api/sessions/{session_id}/questions/{question_id}/turns/{turn_id}/audio"),
    ("GET", "/api/frames/{frame_id}"),
}
# 그 세션의 토큰 또는 교수 토큰(require_session_access) — 강제(REQUIRE_SESSION_TOKEN)를 켰을 때.
SESSION: set[Route] = {
    ("GET", "/api/sessions/{session_id}"),
    ("POST", "/api/sessions/{session_id}/generation/retry"),
    ("GET", "/api/sessions/{session_id}/submission"),
    ("GET", "/api/sessions/{session_id}/pages/{page}.png"),
    ("POST", "/api/sessions/{session_id}/questions/{question_id}/turns/{turn_id}/answer"),
    ("POST", "/api/sessions/{session_id}/questions/{question_id}/tap"),
    ("POST", "/api/sessions/{session_id}/complete"),
    ("GET", "/api/sessions/{session_id}/questions/{question_id}/turns/{turn_id}/speech"),
    ("GET", "/api/sessions/{session_id}/questions/{question_id}/speech"),
    ("POST", "/api/sessions/{session_id}/pairing"),
    ("POST", "/api/sessions/{session_id}/frames"),
    ("POST", "/api/sessions/{session_id}/screen-surface"),
    ("POST", "/api/sessions/{session_id}/observations"),
    ("POST", "/api/sessions/{session_id}/recordings/consent"),
    ("POST", "/api/sessions/{session_id}/recordings/{source}/chunks"),
    ("POST", "/api/sessions/{session_id}/recordings/{source}/finish"),
    # 학생이 자기 결과·녹음을 다시 연다(그 응시의 세션 토큰)
    ("GET", "/api/sessions/{session_id}/result"),
    ("GET", "/api/sessions/{session_id}/result/audio/{turn_id}"),
}
# 휴대폰 측면 카메라: 세션 토큰이 아니라 페어링 때 받은 업로드 토큰(유스케이스가 확인).
UPLOAD_TOKEN: set[Route] = {("POST", "/api/sessions/{session_id}/side-frames")}
# 누구나. 주소에 세션 id가 없다(세션을 만드는 요청, QR 토큰 교환, 읽기 전용 안내 자료).
PUBLIC: set[Route] = {
    ("GET", "/api/health"),
    ("GET", "/api/samples"),
    ("GET", "/api/profile"),
    ("GET", "/api/speech/lines"),
    ("GET", "/api/speech/lines/{name}"),
    ("POST", "/api/sessions"),
    ("POST", "/api/assignments/{assignment_id}/submissions"),
    ("GET", "/api/assignments/{assignment_id}/public"),
    ("POST", "/api/pair/{pair_token}"),
    # 넘겨줘: 만들기·시드(응답에 그 인수인계의 토큰이 실린다)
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
TABLE = PROFESSOR | USAGE | MEDIA | SESSION | UPLOAD_TOKEN | PUBLIC | HANDOVER
STRICT: dict[str, Any] = {"professor_token": "prof-secret", "require_session_token": True}
PROF = {"Authorization": "Bearer prof-secret"}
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
    path = path.replace("{page}", "1").replace("{source}", "camera")
    return re.sub(r"\{[a-z_]+\}", "nope", path)


def test_every_route_is_in_the_table() -> None:
    with make_client() as client:
        routes = app_routes(client)
    assert sum(map(len, (PROFESSOR, USAGE, MEDIA, SESSION, UPLOAD_TOKEN, PUBLIC, HANDOVER))) == len(
        TABLE
    )
    unlisted = sorted(routes - TABLE)
    assert not unlisted, f"누가 부를 수 있는지 정하지 않은 새 경로: {unlisted}"
    assert not sorted(TABLE - routes), "표에만 있고 앱에는 없는 경로"
    # 주소에 세션 id가 있는데 공개인 경로는 없다(세션을 만드는 요청·안내 자료만 공개다)
    assert not [route for route in PUBLIC if "{session_id}" in route[1]]
    assert all("{session_id}" in path for _, path in SESSION | UPLOAD_TOKEN)


@pytest.fixture(scope="module")
def strict() -> Iterator[TestClient]:
    """교수 토큰과 세션 토큰 강제를 모두 켠 서버."""
    with make_client(**STRICT) as client:
        yield client


@pytest.mark.parametrize(("method", "path"), sorted(PROFESSOR | MEDIA))
def test_professor_and_media_routes_reject_missing_wrong_and_session_tokens(
    strict: TestClient, method: str, path: str
) -> None:
    url = concrete(path)
    for headers in ({}, {"Authorization": "Bearer nope"}, {"X-Session-Token": "prof-secret"}):
        denied = strict.request(method, url, headers=headers)
        assert denied.status_code == 401, (method, path, headers, denied.text)
        assert denied.json()["code"] == "PROFESSOR_UNAUTHORIZED"
        assert denied.headers["www-authenticate"] == "Bearer"
    assert strict.request(method, url, headers=PROF).status_code not in (401, 403), (method, path)


@pytest.mark.parametrize(("method", "path"), sorted(SESSION))
def test_student_routes_reject_a_missing_session_token(
    strict: TestClient, method: str, path: str
) -> None:
    url = concrete(path)
    denied = strict.request(method, url)
    assert denied.status_code == 401, (method, path, denied.text)
    assert denied.json()["code"] == "SESSION_UNAUTHORIZED"
    # 교수 토큰이면 확인을 통과한다(없는 세션이라 404·422 등 다른 응답이 온다)
    assert strict.request(method, url, headers=PROF).status_code not in (401, 403), (method, path)


@pytest.mark.parametrize(("method", "path"), sorted(MEDIA))
def test_media_routes_stay_open_when_only_the_professor_token_is_set(
    method: str, path: str
) -> None:
    """`<img>`·`<audio>`는 헤더를 못 싣는다 — 교수 토큰만으로는 그림·소리 주소가 막히지 않는다."""
    with make_client(professor_token="prof-secret") as client:
        assert client.request(method, concrete(path)).status_code == 404, (method, path)


@pytest.mark.parametrize(("method", "path"), sorted(PUBLIC))
def test_public_routes_need_no_token_even_when_everything_is_enforced(
    strict: TestClient, method: str, path: str
) -> None:
    assert strict.request(method, concrete(path)).status_code not in (401, 403), (method, path)


def test_usage_stays_hidden_and_side_frames_use_the_upload_token(strict: TestClient) -> None:
    assert (
        strict.get("/api/usage", headers=PROF).status_code == 404
    )  # 켜지 않았으면 교수에게도 없다
    side = strict.post(
        "/api/sessions/nope/side-frames",
        files={"frame": ("f.jpg", b"\xff\xd8\xff", "image/jpeg")},
        data={"captured_at_ms": "1"},
    )
    assert side.json()["code"] != "SESSION_UNAUTHORIZED"  # 세션 토큰이 아니라 업로드 토큰을 본다
    with make_client(professor_token="prof-secret", usage_api_enabled=True) as client:
        assert client.get("/api/usage").json()["code"] == "PROFESSOR_UNAUTHORIZED"
        assert client.get("/api/usage", headers=PROF).status_code == 200


@pytest.mark.parametrize(("method", "path"), sorted(HANDOVER))
def test_handover_routes_reject_a_missing_or_wrong_token(method: str, path: str) -> None:
    """토큰 없음 401(본문을 읽기 전에). 토큰이 있으면 확인을 지나 다른 응답(없는 인수인계 404·본문 422)."""
    with make_client() as client:
        denied = client.request(method, concrete(path))
        assert denied.status_code == 401, (method, path, denied.text)
        assert denied.json()["code"] == "HANDOVER_UNAUTHORIZED"
        other = client.request(method, concrete(path), headers={"X-Handover-Token": "nope"})
        assert other.status_code in (404, 422), (method, path, other.text)


@pytest.mark.parametrize(("method", "path"), sorted(PROFESSOR | MEDIA | SESSION | PUBLIC))
def test_nothing_asks_for_a_token_while_tokens_are_off(method: str, path: str) -> None:
    """토큰을 설정하지 않은 서버(기본값): 지금 프런트엔드가 헤더 없이 부르는 그대로 열려 있다."""
    with make_client() as client:
        assert client.request(method, concrete(path)).status_code not in (401, 403), (method, path)
