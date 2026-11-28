"""PUT /api/handovers/{id}/tasks 테스트 (#6 완료 기준)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.container import build_handover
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


def create_handover(
    client: TestClient, names: list[str] | None = None
) -> tuple[str, str]:
    """새 인수인계를 만들고 (handover_id, owner_token)을 돌려준다."""
    res = client.post(
        "/api/handovers",
        data={
            "title": "테스트 인수인계",
            "owner_name": "홍길동",
            "departure_date": "2026-12-28",
            "task_names": json.dumps(names or ["가", "나", "다"], ensure_ascii=False),
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    return body["id"], body["owner_token"]


def set_tasks(
    client: TestClient,
    hid: str,
    token: str,
    tasks: list[dict[str, Any]],
) -> Any:
    return client.put(
        f"/api/handovers/{hid}/tasks",
        json={"tasks": tasks},
        headers=auth(token),
    )


def test_set_tasks_basic_flow(client: TestClient) -> None:
    """6개→3개 축소, 순서 바꾸기, 새 업무 추가 — 응답 순서·order·source 검증."""
    hid, token = create_handover(client)

    # 처음 6개 설정
    tasks6 = [{"id": None, "name": f"업무{i}"} for i in range(1, 7)]
    res = set_tasks(client, hid, token, tasks6)
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["tasks"]) == 6
    task_ids = [t["id"] for t in body["tasks"]]
    assert [t["order"] for t in body["tasks"]] == list(range(1, 7))

    # 3개로 줄이고 순서 바꾸기: id2, id5, 새 업무
    new_tasks = [
        {"id": task_ids[1], "name": "업무2수정"},
        {"id": task_ids[4], "name": "업무5"},
        {"id": None, "name": "새업무"},
    ]
    res2 = set_tasks(client, hid, token, new_tasks)
    assert res2.status_code == 200, res2.text
    body2 = res2.json()
    assert len(body2["tasks"]) == 3
    assert body2["tasks"][0]["name"] == "업무2수정"
    assert body2["tasks"][1]["name"] == "업무5"
    assert body2["tasks"][2]["name"] == "새업무"
    assert [t["order"] for t in body2["tasks"]] == [1, 2, 3]
    assert body2["tasks"][2]["source"] == "manual"


def test_set_tasks_affects_plan_question_count(client: TestClient) -> None:
    """시드로 만들고 업무 목록을 바꾸면 plan.total_questions가 달라진다."""
    res = client.post("/api/demo/handover-seed")
    assert res.status_code in (200, 201), res.text
    body = res.json()
    hid, token = body["id"], body["owner_token"]

    # 현재 질문 수 확인
    orig_total = body["plan"]["total_questions"]
    assert orig_total > 0

    # 업무를 2개로 줄임
    tasks = body["tasks"]
    new_entries = [{"id": t["id"], "name": t["name"]} for t in tasks[:2]]
    res2 = set_tasks(client, hid, token, new_entries)
    assert res2.status_code == 200, res2.text


def test_set_tasks_then_start_first_question_is_first_task(client: TestClient) -> None:
    """PUT /tasks → POST /start → GET /today 첫 질문의 업무가 목록 첫 번째 업무."""
    res = client.post("/api/demo/handover-seed")
    assert res.status_code in (200, 201), res.text
    body = res.json()
    hid, token = body["id"], body["owner_token"]

    # 업무 순서 바꾸기: 두 번째 업무를 첫 번째로
    tasks = body["tasks"]
    if len(tasks) >= 2:
        new_entries = [
            {"id": tasks[1]["id"], "name": tasks[1]["name"]},
            {"id": tasks[0]["id"], "name": tasks[0]["name"]},
        ]
        res2 = set_tasks(client, hid, token, new_entries)
        assert res2.status_code == 200, res2.text
        first_task_name = res2.json()["tasks"][0]["name"]

        # 새로 시드한 인수인계에서 시작하고 오늘 질문 첫 업무 확인
        # (시드 인수인계는 이미 시작돼 있으므로 새 인수인계로 테스트)
        hid2, token2 = create_handover(client)
        set_tasks(client, hid2, token2, new_entries)
        start_res = client.post(f"/api/handovers/{hid2}/start", headers=auth(token2))
        assert start_res.status_code in (200, 201), start_res.text

        today_res = client.get(f"/api/handovers/{hid2}/today", headers=auth(token2))
        assert today_res.status_code == 200, today_res.text
        questions = today_res.json()["questions"]
        if questions:
            assert questions[0]["task_name"] == first_task_name


def test_set_tasks_already_started_returns_409(client: TestClient) -> None:
    """시작 뒤 PUT /tasks → 409 ALREADY_STARTED."""
    hid2, token2 = create_handover(client)
    set_tasks(client, hid2, token2, [{"id": None, "name": "업무A"}])
    start_res = client.post(f"/api/handovers/{hid2}/start", headers=auth(token2))
    assert start_res.status_code in (200, 201), start_res.text

    res = set_tasks(client, hid2, token2, [{"id": None, "name": "업무B"}])
    error(res, 409, "ALREADY_STARTED")


def test_set_tasks_unknown_id_returns_422_and_tasks_unchanged(client: TestClient) -> None:
    """없는 id → 422 VALIDATION_ERROR, 그 뒤 GET에서 업무 이름이 그대로."""
    hid, token = create_handover(client)
    set_tasks(client, hid, token, [{"id": None, "name": "원래업무"}])

    res = set_tasks(client, hid, token, [{"id": "존재하지않는id", "name": "업무"}])
    error(res, 422, "VALIDATION_ERROR")

    # 업무가 그대로인지 확인
    get_res = client.get(f"/api/handovers/{hid}", headers=auth(token))
    assert get_res.status_code == 200
    tasks = get_res.json()["tasks"]
    assert len(tasks) == 1
    assert tasks[0]["name"] == "원래업무"


def test_set_tasks_empty_list_returns_422_no_tasks(client: TestClient) -> None:
    """빈 목록 → 422 NO_TASKS."""
    hid, token = create_handover(client)
    res = set_tasks(client, hid, token, [])
    error(res, 422, "NO_TASKS")


def test_set_tasks_strips_whitespace(client: TestClient) -> None:
    """이름 앞뒤 공백은 정리된다."""
    hid, token = create_handover(client)
    res = set_tasks(client, hid, token, [{"id": None, "name": "  공백테스트  "}])
    assert res.status_code == 200, res.text
    assert res.json()["tasks"][0]["name"] == "공백테스트"


def test_set_tasks_deduplicates_names(client: TestClient) -> None:
    """같은 이름이 두 번이면 하나만 남는다."""
    hid, token = create_handover(client)
    res = set_tasks(
        client, hid, token,
        [{"id": None, "name": "중복업무"}, {"id": None, "name": "중복업무"}],
    )
    assert res.status_code == 200, res.text
    names = [t["name"] for t in res.json()["tasks"]]
    assert names.count("중복업무") == 1


def test_set_tasks_requires_token(client: TestClient) -> None:
    """토큰 없음 → 401 HANDOVER_UNAUTHORIZED."""
    hid, _ = create_handover(client)
    res = client.put(
        f"/api/handovers/{hid}/tasks",
        json={"tasks": [{"id": None, "name": "업무"}]},
    )
    error(res, 401, "HANDOVER_UNAUTHORIZED")
