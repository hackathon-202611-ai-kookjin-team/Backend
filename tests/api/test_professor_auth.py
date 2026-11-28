"""교수 API 인증 경계와 학생용 과제 조회 계약."""

from __future__ import annotations

import httpx
import pytest

from tests.api.test_flow import make_client, start
from tests.api.test_professor_control import create

PROTECTED = [
    ("GET", "/api/sessions"),
    ("GET", "/api/sessions/nope/report"),
    ("PUT", "/api/sessions/nope/questions/nope/judgment"),
    ("POST", "/api/sessions/nope/check"),
    ("GET", "/api/sessions/nope/evidence"),
    ("POST", "/api/sessions/nope/questions/nope/regenerate"),
    ("PATCH", "/api/sessions/nope/questions/nope"),
    ("POST", "/api/assignments"),
    ("GET", "/api/assignments"),
    ("GET", "/api/assignments/nope"),
    ("PUT", "/api/assignments/nope"),
    ("POST", "/api/assignments/rubric-draft"),
    ("POST", "/api/assignments/goals"),
    ("POST", "/api/assignments/nope/preview"),
    ("GET", "/api/assignments/nope/review"),
    ("POST", "/api/assignments/nope/review/approve"),
    ("GET", "/api/assignments/nope/map"),
    # GET /api/usage는 기본으로 꺼져 있어 토큰과 상관없이 404다(tests/infrastructure/test_usage_ledger.py).
    ("PUT", "/api/profile"),
    ("POST", "/api/demo/seed"),
    # main 쪽에서 더한 교수 전용 경로
    ("GET", "/api/auth/professor"),
    ("POST", "/api/sessions/nope/reevaluate"),
]

PUBLIC = [
    ("GET", "/api/health"),
    ("GET", "/api/samples"),
    ("GET", "/api/profile"),
    ("POST", "/api/sessions"),
    ("GET", "/api/sessions/nope"),
    ("GET", "/api/sessions/nope/submission"),
    ("GET", "/api/sessions/nope/pages/1.png"),
    ("POST", "/api/sessions/nope/questions/nope/turns/nope/answer"),
    ("POST", "/api/sessions/nope/questions/nope/tap"),
    ("POST", "/api/sessions/nope/complete"),
    ("POST", "/api/assignments/nope/submissions"),
    ("GET", "/api/sessions/nope/questions/nope/turns/nope/audio"),
    ("GET", "/api/frames/nope"),
    ("GET", "/api/assignments/nope/public"),
    ("GET", "/api/speech/lines"),
    ("POST", "/api/sessions/nope/generation/retry"),
    ("GET", "/api/sessions/nope/questions/nope/speech"),
    ("GET", "/api/sessions/nope/questions/nope/turns/nope/speech"),
    ("POST", "/api/sessions/nope/pairing"),
    ("POST", "/api/pair/nope"),
    ("POST", "/api/sessions/nope/side-frames"),
    ("POST", "/api/sessions/nope/frames"),
    ("POST", "/api/sessions/nope/screen-surface"),
    ("POST", "/api/sessions/nope/observations"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_professor_routes_require_bearer_token(method: str, path: str) -> None:
    with make_client(professor_token="top-secret") as client:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            response = client.request(method, path, headers=headers)
            assert response.status_code == 401, (method, path, response.text)
            assert response.headers["content-type"].startswith("application/problem+json")
            assert response.headers["www-authenticate"] == "Bearer"
            assert response.json()["code"] == "PROFESSOR_UNAUTHORIZED"
        response = client.request(method, path, headers={"Authorization": "Bearer top-secret"})
        assert response.status_code != 401, (method, path, response.text)


def test_professor_routes_succeed_with_valid_token() -> None:
    with make_client(professor_token="top-secret") as client:
        client.headers["Authorization"] = "Bearer top-secret"
        seeded = client.post("/api/demo/seed")
        assert seeded.status_code == 201, seeded.text
        # 같은 수업의 지난 과제(1·2차)가 앞에 있다 — 검수 대기가 있는 지금 과제는 마지막
        assignment = [a for a in seeded.json()["assignments"] if a["sample_id"] == "nursing-care"][
            -1
        ]
        aid = assignment["id"]

        listing = client.get("/api/sessions", params={"assignment_id": aid})
        assert listing.status_code == 200, listing.text
        completed = next(s for s in listing.json() if s["status"] == "completed")
        report = client.get(f"/api/sessions/{completed['id']}/report")
        assert report.status_code == 200, report.text
        assert report.json()["assignment_id"] == aid

        detail = client.get(f"/api/assignments/{aid}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["id"] == aid
        review = client.get(f"/api/assignments/{aid}/review")
        assert review.status_code == 200, review.text
        item = review.json()["groups"][0]["items"][0]
        edited = client.patch(
            f"/api/sessions/{item['session_id']}/questions/{item['question_id']}",
            json={"prompt": "이 진단을 우선한 근거를 말해 주세요."},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["prompt"] == "이 진단을 우선한 근거를 말해 주세요."


@pytest.mark.parametrize(
    ("token", "authorization", "status"),
    [
        ("top-secret", b"bearer top-secret", 200),
        ("top-secret", b"Bearer  top-secret", 200),
        ("top-secret", b" Bearer top-secret \t", 200),
        ("top-secret", b"Basic top-secret", 401),
        ("top-secret", b"Bearer   ", 401),
        ("top-secret", b"Bearer wrong", 401),
        ("교수-토큰", "Bearer 교수-토큰".encode(), 200),
        ("교수-토큰", "Bearer 다른-토큰".encode(), 401),
        ("교수-토큰", b"Bearer wrong", 401),
        ("top-secret", b"Bearer \xff", 401),
    ],
)
async def test_professor_bearer_format(token: str, authorization: bytes, status: int) -> None:
    with make_client(professor_token=token) as app_client:
        transport = httpx.ASGITransport(app=app_client.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get(
                "/api/sessions", headers=[(b"authorization", authorization)]
            )
    assert response.status_code == status, response.text
    if status == 401:
        assert response.headers["www-authenticate"] == "Bearer"
        assert response.json()["code"] == "PROFESSOR_UNAUTHORIZED"


@pytest.mark.parametrize(("method", "path"), PUBLIC)
def test_student_and_media_routes_stay_public(method: str, path: str) -> None:
    """교수 토큰만 켠 서버에서 학생 경로와 그림·소리 주소는 열려 있다(세션 토큰 강제는 따로 켠다)."""
    with make_client(professor_token="top-secret") as client:
        assert client.request(method, path).status_code != 401, (method, path)


def test_student_cannot_read_own_report_with_professor_token() -> None:
    with make_client(professor_token="top-secret") as client:
        session = start(client, mode="demo")
        response = client.get(f"/api/sessions/{session['id']}/report")
        assert response.status_code == 401
        assert response.json()["code"] == "PROFESSOR_UNAUTHORIZED"


def test_public_assignment_excludes_rubric_and_stats() -> None:
    with make_client(professor_token="top-secret") as client:
        client.headers["Authorization"] = "Bearer top-secret"
        assignment = create(client)
        client.headers.pop("Authorization")
        response = client.get(f"/api/assignments/{assignment['id']}/public")
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {
            "id",
            "course",
            "title",
            "instructions",
            "exam_mode",
            "mode",
            "accepts",
            "join_path",
            "review_mode",
            "sample_id",
            "question_count",
            "recording",  # 녹화 방식: 참여 화면이 녹화한다는 것을 미리 알린다
        }
        # 참여 화면(JoinPage)이 쓰는 값: 시연 제출용 sample_id와 질문 수(기준 내용은 없음)
        assert body["sample_id"] == assignment["sample_id"]
        assert body["question_count"] == len(assignment["criteria"])
        for criterion in assignment["criteria"]:
            if criterion["blueprint"]["ask"]:
                assert criterion["blueprint"]["ask"] not in response.text
        assert client.get(f"/api/assignments/{assignment['id']}").status_code == 401


def test_health_reports_professor_auth_mode() -> None:
    with make_client(professor_token="top-secret") as client:
        assert client.get("/api/health").json()["auth"] == {
            "professor_token_required": True,
            "session_token_required": False,
        }
    for blank in ("", "   "):  # 빈 값·공백만 있는 값은 "설정하지 않음"이다
        with make_client(professor_token=blank) as client:
            assert client.get("/api/health").json()["auth"] == {
                "professor_token_required": False,
                "session_token_required": False,
            }
            assert client.get("/api/sessions").status_code == 200
