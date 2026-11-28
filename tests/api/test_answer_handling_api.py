"""시연 과제 응시의 답 처리 방식이 응답에 그대로 드러나는지(`answers`·`typed_answers_allowed`·`scenario`).

여기서는 답을 보내지 않는다 — 실제 어댑터가 붙은 서버(가짜 키)라 답을 보내면 네트워크를 쓴다.
시작은 대본 질문이라 네트워크 없이 끝난다(그것이 확인하려는 것의 하나다).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.api.test_flow import make_client


def live_client() -> TestClient:
    """실제 AI가 붙은 서버(키는 가짜). 질문 읽어 주기는 꺼 둔다(미리 만들기가 네트워크를 쓴다)."""
    settings = Settings(
        ai_mode="live",
        anthropic_api_key="test-key",
        openai_api_key="test-key",
        tts_enabled=False,
        usage_ledger_path="",
        store="memory",
        log_level="WARNING",
    )
    return TestClient(create_app(settings))


@pytest.fixture
def live() -> Iterator[TestClient]:
    with live_client() as c:
        yield c


@pytest.fixture
def offline() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def seeded_assignment(client: TestClient, sample_id: str = "chem-lab") -> dict[str, Any]:
    seeded = client.post("/api/demo/seed")
    assert seeded.status_code == 201, seeded.text
    return next(a for a in seeded.json()["assignments"] if a["sample_id"] == sample_id)


def join(client: TestClient, assignment: dict[str, Any], **form: str) -> Any:
    data = {"student_name": "심사위원", "sample_id": assignment["sample_id"]} | form
    return client.post(f"/api/assignments/{assignment['id']}/submissions", data=data)


def test_health_tells_how_demo_assignments_handle_answers(
    live: TestClient, offline: TestClient
) -> None:
    assert live.get("/api/health").json()["demo_answers"] == "live"
    assert offline.get("/api/health").json()["demo_answers"] == "scripted"


def test_joining_a_seeded_assignment_is_instant_and_live_handled(live: TestClient) -> None:
    assignment = seeded_assignment(live)
    # 화면은 demo 과제에서 늘 scenario를 보낸다(기본 "직접 설명" = honest)
    response = join(live, assignment, scenario="honest")
    assert response.status_code == 201, response.text  # 대본 질문: 생성 없이 바로
    body = response.json()
    assert body["mode"] == "demo" and body["answers"] == "live"
    assert body["scenario"] is None
    assert body["typed_answers_allowed"] is False  # 실제 시험과 같은 규칙
    assert len(body["questions"]) == 3
    assert body["questions"][0]["prompt"].startswith("표시한 그래프에서 당량점을 정하셨는데")
    again = live.get(f"/api/sessions/{body['id']}").json()
    assert (again["answers"], again["typed_answers_allowed"]) == ("live", False)
    listed = next(x for x in live.get("/api/sessions").json() if x["id"] == body["id"])
    assert listed["answers"] == "live"


def test_seeded_students_and_chosen_simulations_stay_scripted(live: TestClient) -> None:
    seeded = live.post("/api/demo/seed").json()
    assert {x["answers"] for x in seeded["sessions"]} == {"scripted"}
    assignment = next(a for a in seeded["assignments"] if a["sample_id"] == "chem-lab")
    relayed = join(live, assignment, scenario="relayed").json()
    assert (relayed["answers"], relayed["scenario"]) == ("scripted", "relayed")
    assert relayed["typed_answers_allowed"] is True
    # 과제 없이 `mode: demo`로 여는 것은 "네트워크 없이"를 고른 것이다
    direct = live.post(
        "/api/sessions",
        json={
            "student_name": "홍길동",
            "source": {"kind": "sample", "sample_id": "chem-lab"},
            "mode": "demo",
        },
    ).json()
    assert (direct["answers"], direct["scenario"]) == ("scripted", "honest")


def test_async_receipt_reports_the_same_answer_handling(live: TestClient) -> None:
    assignment = seeded_assignment(live)
    response = live.post(
        f"/api/assignments/{assignment['id']}/submissions",
        params={"async": "1"},
        data={"student_name": "심사위원", "sample_id": "chem-lab", "scenario": "honest"},
    )
    body = response.json()
    assert response.status_code in (201, 202), response.text
    assert (body["answers"], body["scenario"]) == ("live", None)
    assert body["typed_answers_allowed"] is False


def test_without_real_adapters_nothing_changes(offline: TestClient) -> None:
    assignment = seeded_assignment(offline)
    body = join(offline, assignment, scenario="honest").json()
    assert (body["mode"], body["answers"], body["scenario"]) == ("demo", "scripted", "honest")
    assert body["typed_answers_allowed"] is True
    live_session = offline.post(
        "/api/sessions",
        json={"student_name": "홍길동", "source": {"kind": "sample", "sample_id": "word-count"}},
    ).json()
    assert (live_session["mode"], live_session["answers"]) == ("live", "live")
