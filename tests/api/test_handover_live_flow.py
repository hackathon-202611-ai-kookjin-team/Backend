"""넘겨줘 답하기 흐름에 실제 Claude 구현(스텁 클라이언트) + 감싸기를 끼우면: 꼬리질문·문장이 Claude 것으로
나오고, 근거가 맞지 않으면 대본 대역(답 원문)으로 넘어간다. 네트워크 없음."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.application.use_cases.handover import HandoverService
from app.config import Settings
from app.infrastructure.ai.claude_handover import (
    ClaudeHandoverSummarizer,
    ClaudeInterviewFollowUp,
)
from app.infrastructure.ai.handover_fallback import (
    FallbackHandoverSummarizer,
    FallbackInterviewFollowUp,
)
from app.infrastructure.ai.scripted_handover import HandoverDemoLoader, scripted_handover_ai
from app.infrastructure.handover_store import InMemoryHandoverRepository
from app.infrastructure.system import RandomIdGenerator, SecureTokenGenerator
from app.main import create_app
from tests.handover_fixture import LIVE_ANSWER, LIVE_PROMPT, HandoverClock, write_demo

CLAUDE_FOLLOW_UP = "'보통은'이라고 하셨는데, 건설과로 넘긴 때는 무엇을 보고 정하셨어요?"
CLAUDE_SENTENCE = "도로를 점용한 위반건축물 민원은 건설과로 넘긴다."


class StubClaude:
    def __init__(self, *responses: dict[str, Any]) -> None:
        self.responses = list(responses)

    async def complete_json(self, **kwargs: Any) -> dict[str, Any]:
        return self.responses.pop(0)


def _client(tmp_path: Path, *responses: dict[str, Any]) -> TestClient:
    settings = Settings(
        ai_mode="fake",  # type: ignore[arg-type]
        anthropic_api_key=None,
        openai_api_key=None,
        log_level="WARNING",
        usage_ledger_path="",
        store="memory",
    )
    app = create_app(settings)
    demo = HandoverDemoLoader(write_demo(tmp_path / "demo"))
    scripted = scripted_handover_ai(demo)
    stub = StubClaude(*responses)
    ai = replace(
        scripted,
        follow_up=FallbackInterviewFollowUp(
            ClaudeInterviewFollowUp(stub, model="h"),  # type: ignore[arg-type]
            scripted.follow_up,
            timeout_sec=5,
        ),
        summarizer=FallbackHandoverSummarizer(
            ClaudeHandoverSummarizer(stub, model="s"),  # type: ignore[arg-type]
            scripted.summarizer,
            timeout_sec=5,
        ),
    )
    app.state.container.handover = HandoverService(
        repository=InMemoryHandoverRepository(),
        ai=ai,
        demo=demo,
        clock=HandoverClock(),
        ids=RandomIdGenerator(),
        tokens=SecureTokenGenerator(),
    )
    return TestClient(app)


def _answer_live_question(client: TestClient) -> dict[str, Any]:
    handover = client.post("/api/demo/handover-seed").json()
    headers = {"X-Handover-Token": handover["owner_token"]}
    today = client.get(f"/api/handovers/{handover['id']}/today", headers=headers).json()
    live = today["questions"][0]
    assert live["turns"][0]["prompt"] == LIVE_PROMPT
    response = client.post(
        f"/api/handovers/{handover['id']}/questions/{live['id']}/turns/{live['id']}-t1/answer",
        data={"transcript": LIVE_ANSWER},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    document = client.get(f"/api/handovers/{handover['id']}/document", headers=headers).json()
    body["exceptions"] = [s for task in document["tasks"] for s in task["sections"]["exceptions"]]
    return body


def test_live_follow_up_and_sentence_reach_the_document(tmp_path: Path) -> None:
    follow_up = {"need_follow_up": True, "quoted_phrase": "보통은", "prompt": CLAUDE_FOLLOW_UP}
    summary = {
        "sentences": [
            {
                "section": "exceptions",
                "text": CLAUDE_SENTENCE,
                "basis": [{"turn": 0, "quote": "도로를 점용한 경우는 건설과로 넘겨요"}],
            }
        ]
    }
    with _client(tmp_path, follow_up, summary) as client:
        body = _answer_live_question(client)
    assert body["next_turn"]["prompt"] == CLAUDE_FOLLOW_UP
    assert body["next_turn"]["quote"] == "보통은"
    added = [s for s in body["exceptions"] if s["id"] in body["document_changes"]["added"]]
    assert [s["text"] for s in added] == [CLAUDE_SENTENCE]
    assert added[0]["basis"][0]["quote"] == "도로를 점용한 경우는 건설과로 넘겨요"


def test_live_sentence_with_bad_basis_twice_falls_back_to_scripted(tmp_path: Path) -> None:
    no_follow_up = {"need_follow_up": False, "quoted_phrase": "", "prompt": ""}
    bad = {
        "sentences": [
            {
                "section": "exceptions",
                "text": "건설과로 보낸다.",
                "basis": [{"turn": 0, "quote": "건설과로 보낸다"}],
            }
        ]
    }
    with _client(tmp_path, no_follow_up, bad, bad) as client:
        body = _answer_live_question(client)
    assert body["next_turn"] is None and body["question_done"] is True
    added = [s for s in body["exceptions"] if s["id"] in body["document_changes"]["added"]]
    assert added and all(s["text"] != "건설과로 보낸다." for s in added)
