"""POST /api/handovers/{id}/document/sentences/{sid}/reask 테스트 (#5 완료 기준)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.container import build_handover
from app.main import create_app
from tests.handover_fixture import (
    LIVE_SENTENCE,
    HandoverClock,
    write_demo,
)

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


def reask(
    client: TestClient,
    hid: str,
    token: str,
    sentence_id: str,
    note: str = "",
) -> Any:
    return client.post(
        f"/api/handovers/{hid}/document/sentences/{sentence_id}/reask",
        json={"note": note},
        headers=auth(token),
    )


def answer(
    client: TestClient,
    hid: str,
    token: str,
    *,
    qid: str,
    turn_id: str,
    text: str,
) -> Any:
    return client.post(
        f"/api/handovers/{hid}/questions/{qid}/turns/{turn_id}/answer",
        data={"transcript": text},
        headers=auth(token),
    )


def get_sentence_by_text(
    client: TestClient, hid: str, token: str, text: str
) -> dict[str, Any] | None:
    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    for task in doc["tasks"]:
        for sentences in task["sections"].values():
            for s in sentences:
                if s["text"] == text:
                    return s
    return None


def test_reask_adds_question_first_today(client: TestClient) -> None:
    """reask → 오늘 맨 앞에 kind: reask 질문이 생긴다."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    # 시드에서 이미 있는 문장 사용
    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    sentence = None
    for task in doc["tasks"]:
        for sentences in task["sections"].values():
            if sentences:
                sentence = sentences[0]
                break
        if sentence:
            break
    assert sentence is not None, "시드에 문장이 없어요"

    res = reask(client, hid, token, sentence["id"])
    assert res.status_code == 201, res.text
    q = res.json()
    assert q["kind"] == "reask"

    # 오늘 목록 맨 앞에 있어야 한다
    today = client.get(f"/api/handovers/{hid}/today", headers=auth(token)).json()
    assert today["questions"][0]["id"] == q["id"]


def test_reask_same_sentence_twice_returns_same_question(client: TestClient) -> None:
    """같은 문장에 reask를 두 번 → 같은 질문 id."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    sentence = None
    for task in doc["tasks"]:
        for sentences in task["sections"].values():
            if sentences:
                sentence = sentences[0]
                break
        if sentence:
            break
    assert sentence is not None

    res1 = reask(client, hid, token, sentence["id"])
    assert res1.status_code == 201, res1.text
    res2 = reask(client, hid, token, sentence["id"])
    assert res2.status_code == 201, res2.text

    assert res1.json()["id"] == res2.json()["id"]


def _all_sentences(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for task in doc["tasks"] for segs in task["sections"].values() for s in segs]


def test_reask_answer_updates_original_sentence(client: TestClient) -> None:
    """reask 질문에 답하면 원래 문장 id의 text가 바뀌고 basis가 추가된다. 새 문장은 없다."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    # LIVE_SENTENCE(people 칸)를 사용해 reask 질문이 다른 칸에 들어가는 경우도 커버
    sentence = get_sentence_by_text(client, hid, token, LIVE_SENTENCE)
    assert sentence is not None, "시드에 LIVE_SENTENCE가 없어요"

    orig_id = sentence["id"]
    orig_text = sentence["text"]
    orig_basis_count = len(sentence["basis"])

    doc_before = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    sentence_count_before = len(_all_sentences(doc_before))

    res = reask(client, hid, token, orig_id)
    assert res.status_code == 201, res.text
    q = res.json()

    # 답하기
    turn_id = q["turns"][0]["id"]
    ans = answer(client, hid, token, qid=q["id"], turn_id=turn_id, text="건설과 도로관리팀으로 넘겨요.")
    assert ans.status_code == 200, ans.text

    doc2 = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    sentences_after = _all_sentences(doc2)

    # 원래 문장 id가 여전히 있어야 한다
    revised = next((s for s in sentences_after if s["id"] == orig_id), None)
    assert revised is not None, "원래 문장 id가 사라졌어요"

    # text가 바뀌고, basis가 추가되고, edited는 False
    assert revised["text"] != orig_text, "text가 그대로예요 — _revise_original_sentence가 작동하지 않아요"
    assert len(revised["basis"]) == orig_basis_count + 1, "basis가 추가되지 않았어요"
    assert revised.get("edited") is False, "AI 재정리는 edited=False여야 해요"

    # 새 문장이 생기지 않았어야 한다 (원래 문장을 고쳤지 추가한 게 아님)
    assert len(sentences_after) == sentence_count_before, "새 문장이 추가됐어요"


def test_reask_fallback_prompt_uses_template(client: TestClient) -> None:
    """AI 꼬리질문이 없을 때(대본 대역) note 없으면 틀 문장으로 질문이 만들어진다."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    sentence = None
    for task in doc["tasks"]:
        for sentences in task["sections"].values():
            if sentences:
                sentence = sentences[0]
                break
        if sentence:
            break
    assert sentence is not None

    # note 없이 reask — fake AI는 꼬리질문을 안 내므로 틀 문장 길
    res = reask(client, hid, token, sentence["id"], note="")
    assert res.status_code == 201, res.text
    q = res.json()
    prompt = q["turns"][0]["prompt"]
    # 직접 메모("해당 없음" 등)가 아닌 틀 문장('에 대해 조금 더 구체적으로')
    assert "에 대해" in prompt or "구체적" in prompt or sentence["text"][:5] in prompt


def test_reask_unknown_sentence_returns_404(client: TestClient) -> None:
    """없는 문장 id → 404."""
    handover = seed(client)
    hid, token = handover["id"], handover["owner_token"]

    res = reask(client, hid, token, "존재하지않는id")
    assert res.status_code == 404, res.text


def test_reask_no_token_returns_401(client: TestClient) -> None:
    """토큰 없음 → 401 HANDOVER_UNAUTHORIZED."""
    handover = seed(client)
    hid = handover["id"]
    token = handover["owner_token"]

    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(token)).json()
    sentence = None
    for task in doc["tasks"]:
        for sentences in task["sections"].values():
            if sentences:
                sentence = sentences[0]
                break
        if sentence:
            break
    assert sentence is not None

    res = client.post(
        f"/api/handovers/{hid}/document/sentences/{sentence['id']}/reask",
        json={"note": ""},
    )
    error(res, 401, "HANDOVER_UNAUTHORIZED")
