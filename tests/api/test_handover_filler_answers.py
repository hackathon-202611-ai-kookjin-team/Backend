"""넘겨줘 내용 없는 답(대본 대역, 테스트용 demo.json, 고정 시계): 문장을 남기지 않고, 꼬리질문의 답이면
그 질문을 끝낸다. 본 질문의 "없어요"는 전처럼 "없음(전임자 답)"."""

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

VAGUE = "그건 그때그때 달라요."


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


def first_question(client: TestClient) -> tuple[str, str, dict[str, Any]]:
    seeded = client.post("/api/demo/handover-seed")
    assert seeded.status_code == 201, seeded.text
    hid, token = seeded.json()["id"], seeded.json()["owner_token"]
    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    return hid, token, today["questions"][0]


def answer(
    client: TestClient, who: tuple[str, str], qid: str, turn_id: str, text: str
) -> dict[str, Any]:
    hid, token = who
    response = client.post(
        f"/api/handovers/{hid}/questions/{qid}/turns/{turn_id}/answer",
        data={"transcript": text},
        headers=auth(token),
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def task_sentences(client: TestClient, hid: str, token: str, task_id: str) -> list[dict[str, Any]]:
    document = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    task = next(t for t in document["tasks"] if t["task_id"] == task_id)
    return [s for cell in task["sections"].values() for s in cell]


def vague_main_answer(client: TestClient) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    hid, token, question = first_question(client)
    before = task_sentences(client, hid, token, question["task_id"])
    body = answer(client, (hid, token), question["id"], question["turns"][0]["id"], VAGUE)
    assert body["question_done"] is False
    assert body["next_turn"]["quote"] == "그때그때"  # 사례를 묻는 꼬리질문은 낸다
    assert body["document_changes"]["added"] == [] and body["document_changes"]["raw"] == 0
    assert task_sentences(client, hid, token, question["task_id"]) == before
    return hid, token, question, body


def test_vague_main_answer_asks_follow_up_without_sentence(client: TestClient) -> None:
    vague_main_answer(client)


@pytest.mark.parametrize(
    "closing", ["네 그게 다예요.", "그 정도예요.", "딱히 정해진 건 없어요", "그건 그때그때 달라요."]
)
def test_closing_or_none_follow_up_answer_ends_question(client: TestClient, closing: str) -> None:
    hid, token, question, body = vague_main_answer(client)
    before = task_sentences(client, hid, token, question["task_id"])
    done = answer(client, (hid, token), question["id"], body["next_turn"]["id"], closing)
    assert done["question_done"] is True and done["next_turn"] is None
    changes = done["document_changes"]
    assert changes["added"] == [] and changes["raw"] == 0 and changes["updated"] == []
    after = task_sentences(client, hid, token, question["task_id"])
    assert after == before  # 빈칸은 빈칸으로 남는다(원칙 4)
    assert all(s["text"] not in (closing, NONE_SENTENCE) for s in after)


def test_concrete_follow_up_answer_still_writes_a_sentence(client: TestClient) -> None:
    hid, token, question, body = vague_main_answer(client)
    concrete = "도로를 점용했으면 건설과로 넘겨요."
    reply = answer(client, (hid, token), question["id"], body["next_turn"]["id"], concrete)
    assert len(reply["document_changes"]["added"]) == 1
    texts = [s["text"] for s in task_sentences(client, hid, token, question["task_id"])]
    assert concrete in texts  # 대본에 없는 말은 원문 그대로(raw)


def test_none_main_answer_keeps_none_sentence(client: TestClient) -> None:
    hid, token, question = first_question(client)
    body = answer(client, (hid, token), question["id"], question["turns"][0]["id"], "없어요")
    assert body["question_done"] is True and body["next_turn"] is None
    assert len(body["document_changes"]["added"]) == 1 and body["document_changes"]["raw"] == 0
    sentences = task_sentences(client, hid, token, question["task_id"])
    added = next(s for s in sentences if s["id"] == body["document_changes"]["added"][0])
    assert added["text"] == NONE_SENTENCE
