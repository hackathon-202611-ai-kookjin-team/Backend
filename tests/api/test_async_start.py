"""비동기 세션 시작(`?async=1`)과 멱등 키(`Idempotency-Key`). 둘 다 쓰지 않으면 예전 그대로다."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_flow import make_client
from tests.api.test_professor_control import THREE_CRITERIA, create
from tests.infrastructure.pages_fixture import blank_pdf, report_pdf


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def poll(client: TestClient, session_id: str) -> dict[str, Any]:
    for _ in range(400):
        body = client.get(f"/api/sessions/{session_id}").json()
        if body["status"] != "generating":
            return body
        time.sleep(0.01)
    raise AssertionError("질문 생성이 끝나지 않았다")


def upload(client: TestClient, aid: str, pdf: bytes, **kw: Any) -> Any:
    return client.post(
        f"/api/assignments/{aid}/submissions",
        data={"student_name": "김하늘"},
        files={"file": ("report.pdf", pdf, "application/pdf")},
        **kw,
    )


def test_async_submission_is_accepted_at_once_and_polling_shows_the_questions(
    client: TestClient,
) -> None:
    a = create(client, criteria=THREE_CRITERIA)
    r = upload(client, a["id"], report_pdf(), params={"async": "1"})
    assert r.status_code == 202, r.text
    accepted = r.json()
    assert accepted["status"] == "generating" and accepted["questions"] == []
    assert accepted["assignment_id"] == a["id"] and accepted["student_name"] == "김하늘"
    assert accepted["progress"] == {"done": 0, "total": 3}
    assert accepted["submission"]["source_label"] == "report.pdf"
    assert accepted["generation_error"] is None and accepted["current_question_id"] is None
    ready = poll(client, accepted["id"])
    assert ready["id"] == accepted["id"] and ready["status"] == "in_progress"
    assert len(ready["questions"]) == 3 and ready["generation_error"] is None
    rows = client.get("/api/sessions", params={"assignment_id": a["id"]}).json()
    assert [row["id"] for row in rows] == [accepted["id"]]


def test_async_start_without_assignment_and_review_mode(client: TestClient) -> None:
    body = {"student_name": "홍길동", "mode": "demo",
            "source": {"kind": "sample", "sample_id": "word-count"}}  # fmt: skip
    r = client.post("/api/sessions", json=body, params={"async": "true"})
    assert r.status_code == 202 and r.json()["submission"]["material"] == "code"
    assert poll(client, r.json()["id"])["status"] == "in_progress"
    review = create(client, review_mode="review")
    waiting = upload(client, review["id"], report_pdf(), params={"async": "1"}).json()
    assert poll(client, waiting["id"])["status"] == "awaiting_review"


def test_failed_generation_is_reported_and_can_be_retried(client: TestClient) -> None:
    a = create(client)
    accepted = upload(client, a["id"], blank_pdf(), params={"async": "1"}).json()
    failed = poll(client, accepted["id"])
    assert failed["status"] == "generation_failed" and failed["questions"] == []
    assert failed["generation_error"]["code"] == "EMPTY_SOURCE"
    assert failed["generation_error"]["status"] == 422
    assert "다시 올려 주세요" in failed["generation_error"]["message"]
    # 아직 세션이 아니다: 답변·제출물 조회는 404, 교수 목록에도 없다
    assert client.get(f"/api/sessions/{accepted['id']}/submission").status_code == 404
    assert client.get("/api/sessions", params={"assignment_id": a["id"]}).json() == []
    retry = client.post(f"/api/sessions/{accepted['id']}/generation/retry")
    assert retry.status_code == 202 and retry.json()["status"] == "generating"
    assert poll(client, accepted["id"])["status"] == "generation_failed"  # 같은 파일이면 또 실패
    assert client.post("/api/sessions/nope/generation/retry").status_code == 404


def test_idempotency_key_returns_the_same_session_instead_of_a_second_one(
    client: TestClient,
) -> None:
    a = create(client)
    headers = {"Idempotency-Key": "phone-1-attempt"}
    first = upload(client, a["id"], report_pdf(), headers=headers)
    again = upload(client, a["id"], report_pdf(), headers=headers)
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert first.json()["questions"] == again.json()["questions"]
    other = upload(client, a["id"], report_pdf(), headers={"Idempotency-Key": "phone-2"})
    plain = upload(client, a["id"], report_pdf())  # 키가 없으면 예전처럼 매번 새 세션
    rows = client.get("/api/sessions", params={"assignment_id": a["id"]}).json()
    assert {row["id"] for row in rows} == {
        first.json()["id"],
        other.json()["id"],
        plain.json()["id"],
    }
    # 비동기 시작도 같은 키면 같은 접수·같은 세션
    key = {"Idempotency-Key": "phone-3"}
    one = upload(client, a["id"], report_pdf(), headers=key, params={"async": "1"}).json()
    two = upload(client, a["id"], report_pdf(), headers=key, params={"async": "1"}).json()
    assert one["id"] == two["id"]
    poll(client, one["id"])
    done = upload(client, a["id"], report_pdf(), headers=key, params={"async": "1"})
    assert done.status_code == 201 and done.json()["id"] == one["id"]
    too_long = upload(client, a["id"], report_pdf(), headers={"Idempotency-Key": "x" * 201})
    assert too_long.status_code == 422
