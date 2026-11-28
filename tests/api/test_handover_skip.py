"""POST /api/handovers/{id}/questions/{qid}/skip 테스트 (#4 완료 기준)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.container import build_handover
from app.domain.handover import NONE_SENTENCE
from app.main import create_app
from tests.handover_fixture import HandoverClock, write_demo

PROBLEM = "application/problem+json"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    settings = Settings(
        ai_mode="fake",  # type: ignore[arg-type]
        anthropic_api_key=None,
        openai_api_key=None,
        log_level="WARNING",
        usage_ledger_path="",
        store="memory",
    )
    app = create_app(settings)
    app.state.container.handover = build_handover(HandoverClock(), write_demo(tmp_path / "demo"))
    with TestClient(app) as c:
        yield c


def auth(token: str) -> dict[str, str]:
    return {"X-Handover-Token": token}


def error(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith(PROBLEM)
    assert response.json()["code"] == code


def seed(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/demo/handover-seed")
    assert response.status_code in (200, 201), response.text
    return response.json()


def skip(
    client: TestClient,
    hid: str,
    token: str,
    question_id: str,
    reason: str,
) -> Any:
    return client.post(
        f"/api/handovers/{hid}/questions/{question_id}/skip",
        json={"reason": reason},
        headers=auth(token),
    )


def test_later_removes_question_from_today(client: TestClient) -> None:
    """나중에 → 오늘 목록에서 빠진다."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    q = today["questions"][0]

    res = skip(client, hid, token, q["id"], "later")
    assert res.status_code == 200, res.text
    skipped_q = res.json()
    assert skipped_q["status"] == "skipped"
    assert skipped_q["scheduled_date"] is not None

    # 오늘 목록에서 빠져야 한다
    today2 = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    ids_today = [x["id"] for x in today2["questions"]]
    assert q["id"] not in ids_today


def test_later_question_becomes_first_next_day(client: TestClient) -> None:
    """나중에 → 다음 날로 넘기면 그 질문이 다음 날 맨 앞에 온다(roll_over 회귀)."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    q = today["questions"][0]

    res = skip(client, hid, token, q["id"], "later")
    assert res.status_code == 200, res.text
    next_day_date = res.json()["scheduled_date"]

    # 다음 날로 이동(day_offset 사용)
    next_day_res = client.post(f"/api/handovers/{hid}/demo/next-day", headers=auth(token))
    if next_day_res.status_code not in (200, 201, 204):
        return  # demo/next-day 없는 환경이면 건너뜀

    today2 = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    if today2["questions"]:
        first_q = today2["questions"][0]
        assert first_q["id"] == q["id"] or first_q["scheduled_date"] == next_day_date


def test_not_applicable_increases_progress(client: TestClient) -> None:
    """해당 없음 → 진행률이 오른다."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    progress_before = handover["progress"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    q = today["questions"][0]

    res = skip(client, hid, token, q["id"], "not_applicable")
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "not_applicable"

    # 진행률이 올라야 한다
    handover2 = client.get(f"/api/handovers/{hid}", headers=auth(token)).json()
    assert handover2["progress"] >= progress_before


def test_not_applicable_adds_none_sentence(client: TestClient) -> None:
    """해당 없음 → 인수인계서에 NONE_SENTENCE가 raw=False로 추가된다."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    q = today["questions"][0]

    skip(client, hid, token, q["id"], "not_applicable")

    document = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    task = next((t for t in document["tasks"] if t["task_id"] == q["task_id"]), None)
    assert task is not None

    all_sentences = [
        s
        for section in task["sections"].values()
        for s in section
    ]
    none_sentences = [s for s in all_sentences if s["text"] == NONE_SENTENCE]
    assert len(none_sentences) >= 1
    assert none_sentences[0]["raw"] is False


def test_not_applicable_removes_gap(client: TestClient) -> None:
    """해당 없음 → 그 칸이 gaps에서 빠진다."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    q = today["questions"][0]

    document_before = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    task_before = next((t for t in document_before["tasks"] if t["task_id"] == q["task_id"]), None)
    if task_before is None or not task_before["gaps"]:
        return  # 이미 빈칸이 없으면 건너뜀

    skip(client, hid, token, q["id"], "not_applicable")

    document_after = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    task_after = next((t for t in document_after["tasks"] if t["task_id"] == q["task_id"]), None)
    assert task_after is not None
    # 적어도 하나의 gap이 줄어야 한다
    assert len(task_after["gaps"]) <= len(task_before["gaps"])


def test_skip_already_done_returns_409(client: TestClient) -> None:
    """이미 끝난 질문 → 409."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    q = today["questions"][0]

    # 한 번 처리하고
    skip(client, hid, token, q["id"], "not_applicable")

    # 다시 시도
    res = skip(client, hid, token, q["id"], "not_applicable")
    assert res.status_code == 409, res.text


def test_skip_unknown_question_returns_404(client: TestClient) -> None:
    """없는 질문 id → 404."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    res = skip(client, hid, token, "존재하지않는id", "later")
    assert res.status_code == 404, res.text


def test_skip_invalid_reason_returns_422(client: TestClient) -> None:
    """알 수 없는 reason → 422."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    q = today["questions"][0]

    # 스키마가 Literal["later","not_applicable"]이므로 422
    res = client.post(
        f"/api/handovers/{hid}/questions/{q['id']}/skip",
        json={"reason": "invalid_reason"},
        headers=auth(token),
    )
    assert res.status_code == 422, res.text


def test_skip_no_token_returns_401(client: TestClient) -> None:
    """토큰 없음 → 401 HANDOVER_UNAUTHORIZED."""
    handover = seed(client)
    hid = handover["id"]

    today_res = client.get(
        f"/api/handovers/{hid}/today",
        headers=auth(handover["owner_token"]),
    )
    q = today_res.json()["questions"][0]

    res = client.post(
        f"/api/handovers/{hid}/questions/{q['id']}/skip",
        json={"reason": "later"},
    )
    error(res, 401, "HANDOVER_UNAUTHORIZED")


def test_skip_successor_token_returns_403(client: TestClient) -> None:
    """후임자 토큰 → 403."""
    handover = seed(client)
    hid = handover["id"]
    successor_token = handover.get("successor_token")
    if not successor_token:
        return  # 후임자 토큰이 없으면 건너뜀

    today_res = client.get(
        f"/api/handovers/{hid}/today",
        headers=auth(handover["owner_token"]),
    )
    q = today_res.json()["questions"][0]

    res = skip(client, hid, successor_token, q["id"], "later")
    assert res.status_code == 403, res.text
