"""넘겨줘 API 흐름(대본 대역, 테스트용 작은 demo.json, 고정 시계 2026-12-03).

시드 → 오늘 3일차 → live 질문에 타자 답 → "보통은"을 인용한 꼬리질문 → 답 → 인수인계서에 근거 붙은 예외 문장
→ 다음 날 → 승인(빈칸 409 → accept_gaps) → 후임자 묻기 answered + 녹음 없는 답 404 → 근거 없는 질문 forwarded
→ 전임자 오늘 몫 맨 앞에 successor 질문. 그리고 만들기·시작·토큰 오류.
"""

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
from tests.handover_fixture import (
    FORWARD_ASK,
    LIVE_ANSWER,
    LIVE_FOLLOW_UP,
    LIVE_PROMPT,
    LIVE_SENTENCE,
    SUCCESSOR_ANSWER,
    SUCCESSOR_ASK,
    TASK_1,
    TASK_2,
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


def seed(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/demo/handover-seed")
    assert response.status_code == 201, response.text
    return response.json()


def answer(
    client: TestClient,
    who: tuple[str, str],  # (인수인계 id, 토큰)
    qid: str,
    turn_id: str,
    text: str | None = None,
    **extra: Any,
) -> Any:
    hid, token = who
    data = {"transcript": text} if text is not None else {}
    files = extra.pop("files", None)
    return client.post(
        f"/api/handovers/{hid}/questions/{qid}/turns/{turn_id}/answer",
        data=data | extra,
        files=files,
        headers=auth(token),
    )


def error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith(PROBLEM)
    body: dict[str, Any] = response.json()
    assert body["code"] == code
    return body


def test_demo_flow_from_seed_to_successor(client: TestClient) -> None:
    handover = seed(client)
    hid, owner, successor = handover["id"], handover["owner_token"], handover["successor_token"]
    assert successor and handover["successor_url"] == f"/handover/{hid}/successor?token={successor}"
    assert (handover["today"], handover["day_index"], handover["phase"]) == (
        "2026-12-03",
        3,
        "interview",
    )
    assert handover["demo"] is True
    assert handover["departure_date"] == "2026-12-13" and handover["complete_by"] == "2026-12-10"
    assert [t["name"] for t in handover["tasks"]] == [TASK_1, TASK_2]
    assert handover["plan"]["answered"] == 4 and handover["plan"]["total_questions"] == 8

    again = client.post("/api/demo/handover-seed")
    assert again.status_code == 200 and again.json()["id"] == hid
    viewed = client.get(f"/api/handovers/{hid}", headers=auth(owner)).json()
    assert viewed["owner_token"] is None and viewed["successor_url"] is None

    # 오늘(3일차): live 질문이 첫째, 문서의 한 곳을 짚는다
    today = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    assert (today["day_index"], today["done"], today["total"]) == (3, 0, 2)
    live = today["questions"][0]
    assert live["turns"][0]["prompt"] == LIVE_PROMPT and live["kind"] == "exception"
    assert live["anchor"]["excerpt"] == "접수 후 3일 이내 소관 부서로 이관한다."
    assert live["anchor"]["label"] == "위반건축물_처리지침 1쪽"
    assert (
        f"/questions/{live['id']}/turns/{live['id']}-t1/speech?v=" in live["turns"][0]["speech_url"]
    )

    # 음성 합성이 꺼져 있으면(fake) 읽어 주기는 404, 화면은 글로 진행한다
    speech = client.get(live["turns"][0]["speech_url"], headers=auth(owner))
    error(speech, 404, "SPEECH_NOT_AVAILABLE")

    # 타자 답 → "보통은"을 인용한 꼬리질문, 대본 문장이 근거와 함께 생긴다
    first = answer(
        client, (hid, owner), live["id"], f"{live['id']}-t1", LIVE_ANSWER, client_attempt_id="try-1"
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["transcript"] == LIVE_ANSWER and body["question_done"] is False
    assert body["next_turn"]["quote"] == "보통은" and "보통은" in LIVE_ANSWER
    assert (
        body["next_turn"]["prompt"] == LIVE_FOLLOW_UP and body["next_turn"]["status"] == "pending"
    )
    assert body["document_changes"]["raw"] == 0 and len(body["document_changes"]["added"]) == 1
    exception_id = body["document_changes"]["added"][0]
    # 같은 시도를 다시 보내면 같은 결과
    replay = answer(
        client, (hid, owner), live["id"], f"{live['id']}-t1", LIVE_ANSWER, client_attempt_id="try-1"
    )
    assert replay.json()["answer_id"] == body["answer_id"]
    assert replay.json()["document_changes"] == body["document_changes"]
    # 이미 답한 차례에 다른 답
    error(
        answer(client, (hid, owner), live["id"], f"{live['id']}-t1", "다른 답"),
        409,
        "TURN_NOT_ANSWERABLE",
    )

    follow = answer(
        client, (hid, owner), live["id"], body["next_turn"]["id"], "도로를 점용했으면 건설과예요."
    )
    assert follow.status_code == 200, follow.text
    assert follow.json()["question_done"] is True and follow.json()["next_turn"] is None
    assert follow.json()["document_changes"]["raw"] == 1  # 대본에 없는 말은 원문 그대로

    document = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    task1 = document["tasks"][0]
    sentence = next(s for s in task1["sections"]["exceptions"] if s["id"] == exception_id)
    assert sentence["text"] == LIVE_SENTENCE and sentence["is_new_today"] is True
    assert sentence["basis"] == [
        {
            "answer_id": body["answer_id"],
            "question_id": live["id"],
            "turn_id": f"{live['id']}-t1",
            "quote": "도로를 점용한 경우는 건설과로 넘겨요",
            "start_ms": None,
            "end_ms": None,
        }
    ]
    assert "exceptions" not in task1["gaps"] and "schedule" in task1["gaps"]
    notes = document["approval_notes"]
    assert notes is not None
    assert notes["gaps"] >= 1  # 적어도 "일정" 칸은 비어 있다
    assert isinstance(notes["raw_sentences"], int)
    assert isinstance(notes["pii_check_sentences"], int)
    assert notes["audio_pii_notice"] is False  # 타자 답만 했으므로

    # 다음 날: 답하지 않은 3일차 질문이 4일차 맨 앞으로
    leftover = today["questions"][1]["id"]
    moved = client.post(f"/api/handovers/{hid}/demo/next-day", headers=auth(owner)).json()
    assert (moved["today"], moved["day_index"]) == ("2026-12-04", 4)
    day4 = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    assert day4["questions"][0]["id"] == leftover and day4["total"] == 2

    # 승인: 빈칸이 있으면 409, 확인하면 승인
    gaps = error(
        client.post(f"/api/handovers/{hid}/approve", json={}, headers=auth(owner)),
        409,
        "GAPS_REMAIN",
    )
    assert "procedure" in gaps["gaps"][handover["tasks"][0]["id"]]
    approved = client.post(
        f"/api/handovers/{hid}/approve", json={"accept_gaps": True}, headers=auth(owner)
    )
    assert approved.status_code == 200 and approved.json()["phase"] == "preview"
    assert approved.json()["approved_at"] is not None

    # 후임자: 읽기(original_text 없음)·묻기
    read = client.get(f"/api/handovers/{hid}/successor/document", headers=auth(successor))
    assert read.status_code == 200
    first_sentence = read.json()["tasks"][0]["sections"]["exceptions"][0]
    assert "original_text" not in first_sentence and "approval_notes" not in read.json()

    asked = client.post(
        f"/api/handovers/{hid}/successor/ask",
        json={"question": SUCCESSOR_ASK},
        headers=auth(successor),
    ).json()
    assert asked["status"] == "answered" and asked["answer"] == SUCCESSOR_ANSWER
    assert asked["sentences"] == [exception_id] and asked["forwarded_question_id"] is None
    assert asked["basis"][0]["answer_id"] == body["answer_id"]
    # 타자 답이라 녹음이 없다(<audio>는 ?token=)
    audio = client.get(f"/api/handovers/{hid}/answers/{body['answer_id']}/audio?token={successor}")
    error(audio, 404, "AUDIO_NOT_FOUND")

    # 근거 없는 질문은 지어내지 않고 넘긴다 → 전임자 오늘 몫 맨 앞
    forwarded = client.post(
        f"/api/handovers/{hid}/successor/ask",
        json={"question": FORWARD_ASK},
        headers=auth(successor),
    ).json()
    assert forwarded == {
        "status": "forwarded",
        "answer": None,
        "sentences": [],
        "basis": [],
        "forwarded_question_id": forwarded["forwarded_question_id"],
    }
    qid = forwarded["forwarded_question_id"]
    assert qid
    owner_today = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    head = owner_today["questions"][0]
    assert (head["id"], head["kind"], head["anchor"]) == (qid, "successor", None)
    assert head["turns"][0]["prompt"] == FORWARD_ASK
    pending = client.get(f"/api/handovers/{hid}/successor/asked", headers=auth(successor)).json()
    assert [(x["question_id"], x["status"]) for x in pending] == [(qid, "pending")]

    # 전임자가 답하면 반영되고(승인 후 바뀜), 넘긴 질문은 answered
    reply = answer(client, (hid, owner), qid, f"{qid}-t1", "견인은 교통행정과 주차단속팀이 해요.")
    assert reply.status_code == 200, reply.text
    assert reply.json()["question_done"] is True
    added = reply.json()["document_changes"]["added"]
    after = client.get(f"/api/handovers/{hid}/successor/document", headers=auth(successor)).json()
    new = [
        s
        for t in after["tasks"]
        for cell in t["sections"].values()
        for s in cell
        if s["id"] in added
    ]
    assert new and all(s["changed_after_approval"] for s in new)
    done = client.get(f"/api/handovers/{hid}/successor/asked", headers=auth(successor)).json()
    assert done[0]["status"] == "answered"


def test_token_errors(client: TestClient) -> None:
    handover = seed(client)
    hid, owner, successor = handover["id"], handover["owner_token"], handover["successor_token"]
    other = client.post(
        "/api/handovers",
        data={
            "title": "다른 자리",
            "owner_name": "이서준",
            "departure_date": "2026-12-20",
            "task_names": json.dumps(["회계"]),
        },
    ).json()

    error(client.get(f"/api/handovers/{hid}"), 401, "HANDOVER_UNAUTHORIZED")
    error(client.put(f"/api/handovers/{hid}/plan"), 401, "HANDOVER_UNAUTHORIZED")  # 본문보다 먼저
    error(client.get(f"/api/handovers/{hid}", headers=auth(successor)), 403, "HANDOVER_FORBIDDEN")
    error(
        client.get(f"/api/handovers/{hid}", headers=auth(other["owner_token"])),
        403,
        "HANDOVER_FORBIDDEN",
    )
    error(client.get("/api/handovers/nope", headers=auth(owner)), 404, "HANDOVER_NOT_FOUND")
    # 후임자 경로는 승인 전이면 409(전임자 토큰이어도)
    error(
        client.get(f"/api/handovers/{hid}/successor/document", headers=auth(successor)),
        409,
        "NOT_APPROVED_YET",
    )
    error(
        client.get(f"/api/handovers/{hid}/successor/asked", headers=auth(owner)),
        409,
        "NOT_APPROVED_YET",
    )
    error(
        client.get(
            f"/api/handovers/{hid}/successor/document", headers=auth(other["successor_token"])
        ),
        403,
        "HANDOVER_FORBIDDEN",
    )
    # 시연용이 아니면 다음 날로 못 넘긴다
    error(
        client.post(
            f"/api/handovers/{other['id']}/demo/next-day", headers=auth(other["owner_token"])
        ),
        403,
        "DEMO_ONLY",
    )


def test_create_plan_start_and_answer_with_audio(client: TestClient) -> None:
    error(
        client.post(
            "/api/handovers",
            data={
                "title": "자리",
                "owner_name": "이서준",
                "departure_date": "2026-12-06",
                "task_names": '["회계"]',
            },
        ),
        422,
        "DEPARTURE_TOO_SOON",
    )
    error(
        client.post(
            "/api/handovers",
            data={"title": "자리", "owner_name": "이서준", "departure_date": "2026-12-20"},
        ),
        422,
        "VALIDATION_ERROR",
    )

    created = client.post(
        "/api/handovers",
        data={
            "title": "자리",
            "owner_name": "이서준",
            "departure_date": "2026-12-20",
            "task_names": json.dumps(["회계", "민원 회신"]),
        },
    )
    assert created.status_code == 201, created.text
    handover = created.json()
    hid, owner = handover["id"], handover["owner_token"]
    assert handover["phase"] == "setup" and handover["documents"] == []
    assert [(t["name"], t["source"]) for t in handover["tasks"]] == [
        ("회계", "manual"),
        ("민원 회신", "manual"),
    ]
    assert handover["plan"]["total_questions"] == 10 and handover["plan"]["days"] == 3

    plan = client.put(
        f"/api/handovers/{hid}/plan", json={"questions_per_day": 5}, headers=auth(owner)
    )
    assert plan.json()["plan"]["questions_per_day"] == 5
    error(
        client.put(
            f"/api/handovers/{hid}/plan", json={"questions_per_day": 11}, headers=auth(owner)
        ),
        422,
        "VALIDATION_ERROR",
    )

    started = client.post(f"/api/handovers/{hid}/start", headers=auth(owner))
    assert started.status_code == 200, started.text
    assert started.json()["phase"] == "interview" and started.json()["day_index"] == 1
    assert started.json()["plan"]["finish_date"] == "2026-12-04"
    error(client.post(f"/api/handovers/{hid}/start", headers=auth(owner)), 409, "ALREADY_STARTED")

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    assert today["total"] == 5 and today["estimated_minutes"] == 10
    question = today["questions"][0]
    assert question["turns"][0]["prompt"] == "회계 업무에서 절차대로 하기 애매했던 경우가 있었나요?"
    turn_id = question["turns"][0]["id"]

    error(answer(client, (hid, owner), question["id"], turn_id, "  "), 422, "EMPTY_ANSWER")
    clip = {"audio": ("a.webm", b"webm-bytes", "audio/webm")}
    error(
        answer(client, (hid, owner), question["id"], turn_id, files=clip, duration_sec="3"),
        503,
        "TRANSCRIPTION_FAILED",
    )
    voiced = answer(
        client,
        (hid, owner),
        question["id"],
        turn_id,
        files=clip,
        duration_sec="3.5",
        device_transcript="결산 때는 조심해야 해요.",
    )
    assert voiced.status_code == 200, voiced.text
    result = voiced.json()
    assert result["next_turn"]["quote"] == "조심해야"
    assert result["document_changes"]["raw"] == 1
    played = client.get(f"/api/handovers/{hid}/answers/{result['answer_id']}/audio?token={owner}")
    assert played.status_code == 200 and played.content == b"webm-bytes"

    # "없어요"면 꼬리질문 없이 끝난다
    done = answer(client, (hid, owner), question["id"], result["next_turn"]["id"], "없어요")
    assert done.json()["question_done"] is True and done.json()["next_turn"] is None

    # 직접 고치기 → 전임자 수정, 빈 글이면 지운다
    sid = result["document_changes"]["added"][0]
    edited = client.patch(
        f"/api/handovers/{hid}/document/sentences/{sid}",
        json={"text": "결산 때는 날짜를 확인한다."},
        headers=auth(owner),
    )
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert body["edited"] is True and body["raw"] is False
    assert body["original_text"] == "결산 때는 조심해야 해요."
    assert body["basis"][0]["answer_id"] == result["answer_id"]
    assert body["basis"][0]["start_ms"] == 0 and body["basis"][0]["end_ms"] == 3500
    removed = client.patch(
        f"/api/handovers/{hid}/document/sentences/{sid}", json={"text": " "}, headers=auth(owner)
    )
    assert removed.status_code == 204
    error(
        client.patch(
            f"/api/handovers/{hid}/document/sentences/{sid}",
            json={"text": "x"},
            headers=auth(owner),
        ),
        404,
        "SENTENCE_NOT_FOUND",
    )


def test_create_from_documents(client: TestClient) -> None:
    def create(name: str, content: bytes) -> dict[str, Any]:
        response = client.post(
            "/api/handovers",
            data={
                "title": "자리",
                "owner_name": "이서준",
                "departure_date": "2026-12-20",
                "kinds": ["manual"],
            },
            files=[("files", (name, content, "application/pdf"))],
        )
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body

    known = create("위반건축물_처리지침.pdf", b"%PDF-manual")
    assert known["tasks_status"] == "ready"
    assert [(t["name"], t["source"]) for t in known["tasks"]] == [
        (TASK_1, "document"),
        (TASK_2, "document"),
    ]
    # 가짜 PDF 바이트라 쪽 그림으로 바꾸지 못한다: 그 문서만 failed, 만들기·업무 뽑기는 계속(SPEC §7)
    assert known["documents"][0]["kind"] == "manual"
    assert known["documents"][0]["status"] == "failed" and known["documents"][0]["pages"] == 0

    started = client.post(
        f"/api/handovers/{known['id']}/start", headers=auth(known["owner_token"])
    ).json()
    assert started["plan"]["total_questions"] == 8
    today = client.get(
        f"/api/handovers/{known['id']}/today", headers=auth(known["owner_token"])
    ).json()
    assert today["questions"][0]["anchor"]["document_id"] == known["documents"][0]["id"]

    unknown = create("모르는문서.pdf", b"other")
    assert unknown["tasks_status"] == "failed" and unknown["tasks"] == []
    error(
        client.post(f"/api/handovers/{unknown['id']}/start", headers=auth(unknown["owner_token"])),
        422,
        "NO_TASKS",
    )


def test_handover_moved_read_only(client: TestClient) -> None:
    """발령일 뒤에는 전임자 답하기·고치기·승인이 409 MOVED_READ_ONLY, 후임자 묻기는 그대로."""
    handover = seed(client)
    hid, owner, successor = handover["id"], handover["owner_token"], handover["successor_token"]

    # 빈 칸 허용하고 승인 → preview 단계
    client.post(f"/api/handovers/{hid}/approve", json={"accept_gaps": True}, headers=auth(owner))
    state = client.get(f"/api/handovers/{hid}", headers=auth(owner)).json()
    assert state["phase"] == "preview"

    # departure_date = 2026-12-13, 현재 2026-12-03 → 10번 넘기면 moved
    for _ in range(10):
        client.post(f"/api/handovers/{hid}/demo/next-day", headers=auth(owner))

    state = client.get(f"/api/handovers/{hid}", headers=auth(owner)).json()
    assert state["phase"] == "moved"

    # 답하기 → 409 MOVED_READ_ONLY
    today = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    q = today["questions"][0]
    error(
        answer(client, (hid, owner), q["id"], f"{q['id']}-t1", "답입니다"),
        409,
        "MOVED_READ_ONLY",
    )

    # 승인(다시 시도) → 409 MOVED_READ_ONLY
    error(
        client.post(f"/api/handovers/{hid}/approve", json={}, headers=auth(owner)),
        409,
        "MOVED_READ_ONLY",
    )

    # 나중에(skip) → 409 MOVED_READ_ONLY
    error(
        client.post(
            f"/api/handovers/{hid}/questions/{q['id']}/skip",
            json={"reason": "later"},
            headers=auth(owner),
        ),
        409,
        "MOVED_READ_ONLY",
    )

    # 계획 바꾸기(change_plan) → 409 MOVED_READ_ONLY
    error(
        client.put(
            f"/api/handovers/{hid}/plan",
            json={"questions_per_day": 3},
            headers=auth(owner),
        ),
        409,
        "MOVED_READ_ONLY",
    )

    # 후임자 묻기 → 200 (승인됨, moved여도 후임자 경로는 열려 있다)
    succ_resp = client.post(
        f"/api/handovers/{hid}/successor/ask",
        json={"question": "절차가 어떻게 되나요?"},
        headers=auth(successor),
    )
    assert succ_resp.status_code == 200


def test_seed_reset_replaces_only_the_seeded_handover(client: TestClient) -> None:
    first = seed(client)
    reset = client.post("/api/demo/handover-seed?reset=true")
    assert reset.status_code == 201 and reset.json()["id"] != first["id"]
    error(
        client.get(f"/api/handovers/{first['id']}", headers=auth(first["owner_token"])),
        404,
        "HANDOVER_NOT_FOUND",
    )


def test_handover_approval_notes_in_document(client: TestClient) -> None:
    """approval_notes 필드: gaps 합계·raw·pii_check 문장 수·녹음 여부."""
    handover = seed(client)
    hid, owner = handover["id"], handover["owner_token"]

    # 답하기 전: 빈 칸만 있고 문장 없음
    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    notes = doc["approval_notes"]
    assert notes is not None
    assert notes["gaps"] >= 1
    assert notes["raw_sentences"] == 0
    assert notes["pii_check_sentences"] == 0
    assert notes["audio_pii_notice"] is False

    # 타자 답 하나 → 문장 추가, 오디오 없으므로 audio_pii_notice 여전히 False
    today = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    live = today["questions"][0]
    answer(client, (hid, owner), live["id"], f"{live['id']}-t1", LIVE_ANSWER)
    doc2 = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    notes2 = doc2["approval_notes"]
    assert notes2["audio_pii_notice"] is False
    # 문장이 생겼으니 gaps는 줄었거나 같다
    assert notes2["gaps"] <= notes["gaps"]
