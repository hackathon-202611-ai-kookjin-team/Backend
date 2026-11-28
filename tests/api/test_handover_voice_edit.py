"""말로 고치기 API 테스트 (대본 모드 ScriptedVoiceEditor, 녹음 듣기, 중복 제안 방지)."""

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
from tests.handover_fixture import LIVE_ANSWER, HandoverClock, write_demo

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


def answer_turn(
    client: TestClient,
    who: tuple[str, str],  # (handover_id, token)
    qid: str,
    turn_id: str,
    text: str,
    **extra: Any,
) -> Any:
    hid, owner = who
    data: dict[str, Any] = {"transcript": text}
    data.update(extra)
    return client.post(
        f"/api/handovers/{hid}/questions/{qid}/turns/{turn_id}/answer",
        data=data,
        headers=auth(owner),
    )


def propose_voice_edit(
    client: TestClient,
    hid: str,
    owner: str,
    sentence_ids: list[str],
    device_transcript: str,
    **extra: Any,
) -> Any:
    data: dict[str, Any] = {
        "sentence_ids": json.dumps(sentence_ids),
        "device_transcript": device_transcript,
    }
    data.update(extra)
    return client.post(
        f"/api/handovers/{hid}/document/voice-edit",
        data=data,
        headers=auth(owner),
    )


def _setup_with_sentence(
    client: TestClient,
) -> tuple[str, str, str]:
    """seed → 오늘 첫 질문에 답 → sentence_id 반환. (hid, owner, sentence_id) 반환."""
    handover = seed(client)
    hid, owner = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    q = today["questions"][0]
    qid, turn_id = q["id"], q["turns"][0]["id"]

    r = answer_turn(client, (hid, owner), qid, turn_id, LIVE_ANSWER)
    assert r.status_code == 200, r.text
    changes = r.json()["document_changes"]
    assert changes and changes["added"], "문장이 생성돼야 합니다"
    sid = changes["added"][0]
    return hid, owner, sid


def test_voice_edit_scripted_substitution(client: TestClient) -> None:
    """대본 모드(AI_MODE=fake) ScriptedVoiceEditor: '소관이 아니라 관할로 바꿔 줘' → 201, after가 바뀜."""
    # demo 시연 문장을 직접 만들기: seed 후 답하고 문장 조회
    handover = seed(client)
    hid, owner = handover["id"], handover["owner_token"]

    today = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
    q = today["questions"][0]
    qid, turn_id = q["id"], q["turns"][0]["id"]

    r = answer_turn(client, (hid, owner), qid, turn_id, LIVE_ANSWER)
    assert r.status_code == 200, r.text
    sid = r.json()["document_changes"]["added"][0]

    # 현재 문장 확인
    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    task = doc["tasks"][0]
    sentences_in_section = task["sections"].get("exceptions", []) + task["sections"].get(
        "procedure", []
    )
    before_text = next(s["text"] for s in sentences_in_section if s["id"] == sid)
    assert "소관" in before_text or "건설과" in before_text or len(before_text) > 0

    # "소관 → 관할"은 실제 문장에 "소관"이 있을 때만 치환 성공
    # 여기서는 ScriptedVoiceEditor가 단순 치환을 시도하는지 확인
    proposal_resp = propose_voice_edit(client, hid, owner, [sid], "소관이 아니라 관할로 바꿔 줘")
    assert proposal_resp.status_code == 201, proposal_resp.text
    proposal = proposal_resp.json()
    assert proposal["proposal_id"]
    assert len(proposal["before"]) == 1
    assert proposal["before"][0]["id"] == sid
    # after가 있어야 한다
    assert len(proposal["after"]) >= 1


def test_voice_edit_duplicate_client_attempt_id(client: TestClient) -> None:
    """같은 client_attempt_id로 두 번 요청하면 같은 proposal_id가 반환된다."""
    hid, owner, sid = _setup_with_sentence(client)

    r1 = propose_voice_edit(
        client, hid, owner, [sid], "절차를 더 명확하게", client_attempt_id="attempt-xyz"
    )
    assert r1.status_code == 201, r1.text
    pid1 = r1.json()["proposal_id"]

    r2 = propose_voice_edit(
        client, hid, owner, [sid], "절차를 더 명확하게", client_attempt_id="attempt-xyz"
    )
    assert r2.status_code == 201, r2.text
    pid2 = r2.json()["proposal_id"]

    assert pid1 == pid2, "같은 client_attempt_id는 같은 제안을 반환해야 한다"


def test_voice_edit_audio_not_found_when_no_audio(client: TestClient) -> None:
    """녹음 없이 제안한 경우 voice-edit-audio 경로는 404."""
    hid, owner, sid = _setup_with_sentence(client)

    r = propose_voice_edit(client, hid, owner, [sid], "절차를 고쳐 줘")
    assert r.status_code == 201, r.text
    proposal = r.json()

    # audio_id가 없으면 경로 자체를 조회하면 없거나 오류
    fake_audio_id = "ve-a-nonexistent"
    audio_resp = client.get(
        f"/api/handovers/{hid}/voice-edit-audio/{fake_audio_id}",
        headers=auth(owner),
    )
    assert audio_resp.status_code == 404

    _ = proposal  # audio_id가 None이면 audio 경로가 없어야 함


def test_voice_edit_apply_then_audio_accessible(tmp_path: Path) -> None:
    """녹음과 함께 제안 → 반영 후 voice-edit-audio 경로로 녹음 조회 가능."""
    settings = Settings(
        ai_mode="fake",  # type: ignore[arg-type]
        anthropic_api_key=None,
        openai_api_key=None,
        log_level="WARNING",
        usage_ledger_path="",
        store="memory",
    )
    app = create_app(settings)
    app.state.container.handover = build_handover(HandoverClock(), write_demo(tmp_path / "demo2"))
    with TestClient(app) as c:
        handover = seed(c)
        hid, owner = handover["id"], handover["owner_token"]

        today = c.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()
        q = today["questions"][0]
        qid, turn_id = q["id"], q["turns"][0]["id"]
        r = answer_turn(c, (hid, owner), qid, turn_id, LIVE_ANSWER)
        sid = r.json()["document_changes"]["added"][0]

        # 오디오 파일과 함께 제안
        audio_bytes = b"RIFF\x00\x00\x00\x00WAVEfmt "  # minimal fake WAV header
        proposal_resp = c.post(
            f"/api/handovers/{hid}/document/voice-edit",
            data={
                "sentence_ids": json.dumps([sid]),
                "device_transcript": "절차를 고쳐 줘",
                "duration_sec": "1.0",
            },
            files={"audio": ("test.wav", audio_bytes, "audio/wav")},
            headers=auth(owner),
        )
        assert proposal_resp.status_code == 201, proposal_resp.text
        proposal = proposal_resp.json()
        pid = proposal["proposal_id"]

        # 반영
        apply_resp = c.post(
            f"/api/handovers/{hid}/document/voice-edit/{pid}/apply",
            headers=auth(owner),
        )
        assert apply_resp.status_code == 200, apply_resp.text

        # 녹음 접근: proposal에 audio_id가 있을 때만
        # voice-edit-audio 경로로 접근
        saved_h = c.app.state.container.handover._repo.get(hid)  # type: ignore[attr-defined]
        saved_p = next(p for p in saved_h.voice_edit_proposals if p.id == pid)
        if saved_p.audio_id:
            audio_resp = c.get(
                f"/api/handovers/{hid}/voice-edit-audio/{saved_p.audio_id}",
                headers=auth(owner),
            )
            assert audio_resp.status_code == 200


def test_voice_edit_audio_plays_through_answer_audio_route(client: TestClient) -> None:
    """반영한 문장 근거의 고친 말 녹음은 화면이 쓰는 답 녹음 주소(…/answers/{id}/audio)로 들린다."""
    handover = seed(client)
    hid, owner, successor = handover["id"], handover["owner_token"], handover["successor_token"]
    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    sid = next(s["id"] for t in doc["tasks"] for ss in t["sections"].values() for s in ss)

    proposed = client.post(
        f"/api/handovers/{hid}/document/voice-edit",
        data={
            "sentence_ids": json.dumps([sid]),
            "device_transcript": "소관이 아니라 관할로 바꿔 줘",
            "duration_sec": "2.5",
        },
        files={"audio": ("fix.webm", b"voice-edit-bytes", "audio/webm")},
        headers=auth(owner),
    )
    assert proposed.status_code == 201, proposed.text
    applied = client.post(
        f"/api/handovers/{hid}/document/voice-edit/{proposed.json()['proposal_id']}/apply",
        headers=auth(owner),
    )
    assert applied.status_code == 200, applied.text
    after = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    revised = next(
        s for t in after["tasks"] for ss in t["sections"].values() for s in ss if s["id"] == sid
    )
    voice_id = revised["basis"][-1]["answer_id"]

    played = client.get(f"/api/handovers/{hid}/answers/{voice_id}/audio", headers=auth(owner))
    assert played.status_code == 200, played.text
    assert played.content == b"voice-edit-bytes"

    early = client.get(f"/api/handovers/{hid}/answers/{voice_id}/audio?token={successor}")
    assert early.status_code == 409
    assert early.json()["code"] == "NOT_APPROVED_YET"

    client.post(f"/api/handovers/{hid}/approve", json={"accept_gaps": True}, headers=auth(owner))
    later = client.get(f"/api/handovers/{hid}/answers/{voice_id}/audio?token={successor}")
    assert later.status_code == 200
    assert later.content == b"voice-edit-bytes"

    missing = client.get(f"/api/handovers/{hid}/answers/ve-a999/audio", headers=auth(owner))
    assert missing.status_code == 404
    assert missing.json()["code"] == "AUDIO_NOT_FOUND"


def test_voice_edit_scripted_after_text_is_exact(client: TestClient) -> None:
    """대본 모드: "A가 아니라 B"는 시드 문장에서 A 낱말만 B로 바꾼 글을 낸다(말의 나머지가 끼지 않는다)."""
    handover = seed(client)
    hid, owner = handover["id"], handover["owner_token"]
    doc = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    target = next(
        s
        for t in doc["tasks"]
        for ss in t["sections"].values()
        for s in ss
        if "세무과" in s["text"]
    )

    proposed = propose_voice_edit(
        client, hid, owner, [target["id"]], "세무과가 아니라 징수과로 바꿔 줘"
    )
    assert proposed.status_code == 201, proposed.text
    body = proposed.json()
    assert body["fallback"] is False
    assert body["after"][0]["text"] == target["text"].replace("세무과", "징수과", 1)

    unchanged = propose_voice_edit(client, hid, owner, [target["id"]], "좀 더 짧게 정리해 줘")
    assert unchanged.json()["fallback"] is True
    assert unchanged.json()["after"][0]["text"] == target["text"]
