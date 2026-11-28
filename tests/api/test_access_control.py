"""접근 제어: 교수용 API는 교수 토큰, 학생 API는 그 세션의 토큰. 토큰을 설정하지 않으면 지금까지처럼 열려 있다."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from tests.api.test_assignments import finish
from tests.api.test_flow import answer, make_client
from tests.api.test_professor_control import create as create_assignment
from tests.infrastructure.pages_fixture import report_pdf

PROF = {"Authorization": "Bearer prof-secret"}
BODY = {
    "course": "성인간호학실습",
    "title": "폐렴 환자 간호과정 보고서",
    "instructions": "간호진단의 우선순위를 정하고 그 근거를 제시하시오.",
    "criteria": [
        {
            "title": "진단의 우선순위를 설명할 수 있다",
            "levels": {"understood": "자료 두 개를 진단과 잇는다", "partial": "하나만 댄다"},
            "blueprint": {"ask": "1순위 진단의 근거를 묻는다", "avoid": "용량 계산"},
        }
    ],
    "mode": "demo",
}


def submit(client: TestClient, aid: str, **kw: Any) -> Any:
    return client.post(
        f"/api/assignments/{aid}/submissions",
        data={"student_name": "김하늘"},
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
        **kw,
    )


def test_open_by_default_with_a_warning_and_the_token_is_always_issued() -> None:
    with make_client() as client:
        health = client.get("/api/health").json()
        assert health["auth"] == {
            "professor_token_required": False,
            "session_token_required": False,
        }
        assert any("교수 토큰 미설정" in w for w in health["warnings"])
        assert client.get("/api/auth/professor").status_code == 204
        a = create_assignment(client)
        created = submit(client, a["id"]).json()
        assert (
            len(created["session_token"]) >= 24
        )  # 화면이 먼저 보관하기 시작할 수 있게 늘 내려 준다
        assert (
            client.get(f"/api/sessions/{created['id']}").json()["session_token"] is None
        )  # 조회에는 없다
        assert client.get("/api/sessions").status_code == 200


def test_professor_routes_need_the_professor_token() -> None:
    with make_client(professor_token="prof-secret") as client:
        health = client.get("/api/health").json()
        assert health["auth"]["professor_token_required"] is True and health["warnings"] == []
        assert client.get("/api/auth/professor").status_code == 401
        assert client.get("/api/auth/professor", headers=PROF).status_code == 204
        wrong = client.get("/api/auth/professor", headers={"Authorization": "Bearer nope"})
        assert wrong.status_code == 401 and wrong.json()["code"] == "PROFESSOR_UNAUTHORIZED"

        denied = client.post("/api/assignments", json=BODY)
        assert denied.status_code == 401 and denied.json()["code"] == "PROFESSOR_UNAUTHORIZED"
        a = client.post("/api/assignments", json=BODY, headers=PROF).json()
        aid = a["id"]

        # 학생은 토큰 없이 제출하고 응시할 수 있다(세션 토큰 강제는 따로 켠다)
        session = submit(client, aid).json()
        sid, q = session["id"], session["questions"][0]
        assert client.get(f"/api/sessions/{sid}").status_code == 200
        finish(client, session)

        # 학생의 제출 화면은 /public을 읽는다: 기대하는 답(수준 문장·출제 틀)과 반 통계가 없다.
        # 과제 전체(GET /api/assignments/{id})는 교수 전용이다.
        public = client.get(f"/api/assignments/{aid}/public").json()
        assert public["title"] == BODY["title"]
        assert "criteria" not in public and "stats" not in public and "goals" not in public
        assert BODY["criteria"][0]["blueprint"]["ask"] not in str(public)
        full = client.get(f"/api/assignments/{aid}", headers=PROF).json()
        assert full["criteria"][0]["levels"]["understood"] and full["stats"]["students"] == 1

        professor_only = [
            ("get", "/api/sessions", None),
            ("get", f"/api/sessions/{sid}/report", None),
            ("get", f"/api/sessions/{sid}/evidence", None),
            ("post", f"/api/sessions/{sid}/reevaluate", None),
            ("put", f"/api/sessions/{sid}/questions/{q['id']}/judgment", {"verdict": "partial"}),
            ("post", f"/api/sessions/{sid}/check", {"status": "scheduled", "note": "금요일"}),
            ("patch", f"/api/sessions/{sid}/questions/{q['id']}", {"prompt": "쉬운 질문"}),
            ("post", f"/api/sessions/{sid}/questions/{q['id']}/regenerate", None),
            ("get", "/api/assignments", None),
            ("get", f"/api/assignments/{aid}", None),
            ("put", f"/api/assignments/{aid}", BODY),
            ("get", f"/api/assignments/{aid}/review", None),
            ("post", f"/api/assignments/{aid}/review/approve", None),
            ("get", f"/api/assignments/{aid}/map", None),
            ("post", f"/api/assignments/{aid}/preview", None),
            ("post", "/api/assignments/rubric-draft", {"instructions": "x", "mode": "demo"}),
            ("post", "/api/assignments/goals", {"instructions": "x", "mode": "demo"}),
            ("post", "/api/demo/seed", None),
            ("put", "/api/profile", {"school": "새빛대"}),
        ]
        for method, path, body in professor_only:
            r = client.request(method, path, json=body)
            assert r.status_code == 401, (method, path, r.status_code)
            assert r.json()["code"] == "PROFESSOR_UNAUTHORIZED"
        report = client.get(f"/api/sessions/{sid}/report", headers=PROF)
        assert report.status_code == 200 and report.json()["items"]
        by_query = client.get(
            f"/api/sessions/{sid}/report", params={"professor_token": "prof-secret"}
        )
        assert by_query.status_code == 200  # 그림·소리 태그처럼 헤더를 못 싣는 요청용
        assert client.get("/api/sessions", headers=PROF).status_code == 200
        for path in ("/api/health", "/api/samples", "/api/profile", "/api/speech/lines"):
            assert client.get(path).status_code == 200  # 누구나 보는 것
        # 교수 토큰만 켠 서버에서 녹음·프레임 주소는 그대로 열린다(<audio>·<img>는 헤더를 못 싣는다)
        audio = f"/api/sessions/{sid}/questions/{q['id']}/turns/{q['id']}-t1/audio"
        assert client.get(audio).json()["code"] == "AUDIO_NOT_FOUND"  # 타이핑 답변이라 녹음이 없다
        assert client.get("/api/frames/nope").json()["code"] == "FRAME_NOT_FOUND"


def test_student_routes_need_the_session_token_once_enforced() -> None:
    options = {"professor_token": "prof-secret", "require_session_token": True}
    with make_client(**options) as client:
        assert client.get("/api/health").json()["auth"]["session_token_required"] is True
        a = client.post("/api/assignments", json=BODY, headers=PROF).json()
        mine = submit(client, a["id"]).json()
        other = submit(client, a["id"]).json()
        sid, q = mine["id"], mine["questions"][0]
        token = {"X-Session-Token": mine["session_token"]}
        assert mine["session_token"] != other["session_token"]

        missing = client.get(f"/api/sessions/{sid}")
        assert missing.status_code == 401 and missing.json()["code"] == "SESSION_UNAUTHORIZED"
        stolen = client.get(
            f"/api/sessions/{sid}", headers={"X-Session-Token": other["session_token"]}
        )
        assert stolen.status_code == 403 and stolen.json()["code"] == "SESSION_FORBIDDEN"
        assert client.get(f"/api/sessions/{sid}", headers=token).status_code == 200
        assert client.get(f"/api/sessions/{sid}/submission", headers=token).status_code == 200
        image = client.get(
            f"/api/sessions/{sid}/pages/1.png",
            params={"session_token": mine["session_token"], "w": 360},
        )
        assert image.status_code == 200  # <img>는 헤더를 못 실으므로 주소로도 받는다
        assert client.get(f"/api/sessions/{sid}/pages/1.png").status_code == 401

        blocked = answer(client, sid, q["id"], q["turns"][0]["id"], text="객담 때문이에요.")
        assert blocked.status_code == 401
        ok = client.post(
            f"/api/sessions/{sid}/questions/{q['id']}/turns/{q['turns'][0]['id']}/answer",
            data={"duration_sec": "20", "transcript": "객담 때문이에요."},
            headers=token,
        )
        assert ok.status_code == 200, ok.text
        assert client.post(f"/api/sessions/{sid}/pairing").status_code == 401  # 원격 시험 채널도
        assert client.post(f"/api/sessions/{sid}/pairing", headers=token).status_code == 201
        assert client.post(f"/api/sessions/{sid}/complete").status_code == 401

        # 세션 토큰을 강제하면 교수 화면의 녹음·프레임도 교수 토큰을 본다(헤더 또는 주소)
        audio = f"/api/sessions/{sid}/questions/{q['id']}/turns/{q['turns'][0]['id']}/audio"
        for media in (audio, "/api/frames/nope"):
            assert client.get(media).json()["code"] == "PROFESSOR_UNAUTHORIZED"
            assert client.get(media, headers=token).status_code == 401  # 세션 토큰으로는 안 된다
            by_query = client.get(media, params={"professor_token": "prof-secret"})
            assert by_query.status_code == 404  # 인증은 통과(타이핑 답변·없는 프레임이라 404)
            assert client.get(media, headers=PROF).status_code == 404

        # 학생 토큰으로는 리포트를 볼 수 없고, 교수 토큰으로는 학생 세션도 볼 수 있다
        assert client.get(f"/api/sessions/{sid}/report", headers=token).status_code == 401
        assert client.get(f"/api/sessions/{sid}", headers=PROF).status_code == 200
        assert client.get("/api/sessions/nope", headers=token).status_code == 404


def test_async_start_and_replays_hand_back_the_same_token() -> None:
    options = {"professor_token": "prof-secret", "require_session_token": True}
    with make_client(**options) as client:
        a = client.post("/api/assignments", json=BODY, headers=PROF).json()
        key = {"Idempotency-Key": "attempt-1"}
        accepted = submit(client, a["id"], params={"async": "1"}, headers=key)
        assert accepted.status_code == 202
        token = accepted.json()["session_token"]
        sid = accepted.json()["id"]
        assert (
            token and client.get(f"/api/sessions/{sid}").status_code == 401
        )  # 기다리는 동안에도 토큰
        for _ in range(400):
            body = client.get(f"/api/sessions/{sid}", headers={"X-Session-Token": token}).json()
            if body["status"] != "generating":
                break
        assert body["status"] == "in_progress" and body["session_token"] is None
        again = submit(client, a["id"], params={"async": "1"}, headers=key)
        assert (
            again.json()["id"] == sid and again.json()["session_token"] == token
        )  # 응답을 놓쳤어도 되찾는다
