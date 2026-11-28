"""과제의 녹화 방식 설정: 기본값(근거 사진 몇 장), 전체 녹화 켜기·고치기, 맞지 않는 값."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_flow import make_client
from tests.api.test_professor_control import create

FULL_CAMERA = {"mode": "full", "sources": ["camera"], "retention_days": 30}
EVIDENCE = {"mode": "evidence", "sources": [], "retention_days": 30}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def join(client: TestClient, assignment: dict[str, Any], name: str = "홍길동") -> dict[str, Any]:
    r = client.post(
        f"/api/assignments/{assignment['id']}/submissions",
        data={"student_name": name, "sample_id": "word-count"},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_recording_defaults_to_evidence_everywhere(client: TestClient) -> None:
    assignment = create(client)
    assert assignment["recording"] == EVIDENCE
    assert client.get(f"/api/assignments/{assignment['id']}").json()["recording"] == EVIDENCE
    assert client.get("/api/assignments").json()[0]["recording"] == EVIDENCE
    public = client.get(f"/api/assignments/{assignment['id']}/public").json()
    assert public["recording"] == EVIDENCE
    session = join(client, assignment)
    assert session["recording"] == EVIDENCE and session["recording_consent_at"] is None
    alone = client.post(
        "/api/sessions",
        json={"student_name": "혼자", "source": {"kind": "sample", "sample_id": "word-count"}},
    ).json()
    assert alone["recording"] == EVIDENCE and alone["recording_consent_at"] is None


def test_full_recording_is_stored_shown_to_the_student_and_can_be_updated(
    client: TestClient,
) -> None:
    both = {"mode": "full", "sources": ["screen", "camera"], "retention_days": 7}
    assignment = create(client, exam_mode="pc_side_camera", recording=both)
    stored = {"mode": "full", "sources": ["camera", "screen"], "retention_days": 7}
    assert assignment["recording"] == stored
    aid = assignment["id"]
    assert client.get(f"/api/assignments/{aid}/public").json()["recording"] == stored
    assert join(client, assignment)["recording"] == stored
    # 고칠 때 recording을 빼면 그대로 둔다(예전 화면이 설정을 지우지 않게)
    base = {k: assignment[k] for k in ("course", "title", "instructions", "criteria", "exam_mode")}
    kept = client.put(f"/api/assignments/{aid}", json=base)
    assert kept.status_code == 200 and kept.json()["recording"] == stored
    off = client.put(f"/api/assignments/{aid}", json=base | {"recording": {"mode": "evidence"}})
    assert off.json()["recording"] == EVIDENCE
    on = client.put(
        f"/api/assignments/{aid}", json=base | {"exam_mode": "classroom", "recording": FULL_CAMERA}
    )
    assert on.json()["recording"] == FULL_CAMERA and on.json()["exam_mode"] == "classroom"
    # 화면 녹화를 켠 채, recording 없이 화면 공유가 없는 방식으로만 바꾸면 사유와 함께 거절한다
    client.put(f"/api/assignments/{aid}", json=base | {"recording": both})
    clash = client.put(f"/api/assignments/{aid}", json=base | {"exam_mode": "voice_only"})
    assert clash.status_code == 422 and clash.json()["code"] == "INVALID_ASSIGNMENT"
    assert "화면 녹화" in clash.json()["message"]


@pytest.mark.parametrize(
    ("recording", "exam_mode", "loc"),
    [
        ({"mode": "full", "sources": []}, "voice_only", ["body", "recording", "sources"]),
        ({"mode": "full"}, "pc_side_camera", ["body", "recording", "sources"]),
        ({"mode": "full", "sources": ["screen"]}, "voice_only", ["body", "recording", "sources"]),
        (
            {"mode": "full", "sources": ["camera", "screen"]},
            "classroom",
            ["body", "recording", "sources"],
        ),
        ({"mode": "full", "sources": ["phone"]}, "voice_only", ["body", "recording", "sources", 0]),
        ({"mode": "always"}, "voice_only", ["body", "recording", "mode"]),
        (
            FULL_CAMERA | {"retention_days": 0},
            "voice_only",
            ["body", "recording", "retention_days"],
        ),
        (
            FULL_CAMERA | {"retention_days": 181},
            "voice_only",
            ["body", "recording", "retention_days"],
        ),
    ],
)
def test_invalid_recording_settings_are_field_errors(
    client: TestClient, recording: dict[str, Any], exam_mode: str, loc: list[Any]
) -> None:
    body = {"title": "t", "goals": ["하나를 설명할 수 있다"], "mode": "demo"}
    bad = client.post(
        "/api/assignments", json=body | {"exam_mode": exam_mode, "recording": recording}
    )
    assert bad.status_code == 422 and bad.json()["code"] == "VALIDATION_ERROR", bad.text
    assert [e["loc"] for e in bad.json()["errors"]] == [loc]
    assert client.get("/api/assignments").json() == []
    made = create(client)
    update = {k: made[k] for k in ("course", "title", "instructions", "criteria")}
    again = client.put(
        f"/api/assignments/{made['id']}",
        json=update | {"exam_mode": exam_mode, "recording": recording},
    )
    assert again.status_code == 422 and [e["loc"] for e in again.json()["errors"]] == [loc]
    assert client.get(f"/api/assignments/{made['id']}").json()["recording"] == EVIDENCE
