"""원격 시험(PC+측면 카메라) E2E: 페어링 → 3채널 프레임 → 관찰·끼어들기 → 완료 → 증거 구간."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.application.use_cases.evidence import merge_windows
from app.domain.integrity import IntegritySignal, SignalCode
from tests.api.test_flow import CONCRETE, answer, make_client, start

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"
T0 = 1_700_000_000_000


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def upload(client: TestClient, sid: str, channel: str, at: int, **extra: Any) -> Any:
    return client.post(
        f"/api/sessions/{sid}/frames",
        params={"channel": channel},
        data={"captured_at_ms": str(at), **extra},
        files={"frame": ("f.jpg", JPEG, "image/jpeg")},
    )


def test_pairing_frames_observations_and_evidence(client: TestClient) -> None:
    session = start(client, mode="demo", exam_mode="pc_side_camera")
    sid = session["id"]
    assert session["exam_mode"] == "pc_side_camera"
    channels = session["channels"]
    assert {channels[k]["status"] for k in ("screen", "webcam", "side_camera")} == {"missing"}
    assert all(channels[k]["required"] for k in ("screen", "webcam", "side_camera"))
    q1 = session["questions"][0]
    assert 2 <= len(q1["interjections"]) <= 4
    assert q1["interjections"][0]["trigger_terms"]

    # 측면 카메라 페어링: 일회용 토큰 → 업로드 토큰
    pairing = client.post(f"/api/sessions/{sid}/pairing").json()
    assert pairing["pair_url"].endswith(pairing["pair_token"])
    device = client.post(f"/api/pair/{pairing['pair_token']}").json()
    assert device["session_id"] == sid and device["upload_token"]
    reused = client.post(f"/api/pair/{pairing['pair_token']}")
    assert reused.status_code == 410 and reused.json()["code"] == "PAIRING_TOKEN_INVALID"

    side = client.post(
        f"/api/sessions/{sid}/side-frames",
        data={"captured_at_ms": str(T0 + 11_000)},
        files={"frame": ("s.jpg", JPEG, "image/jpeg")},
        headers={"Authorization": f"Bearer {device['upload_token']}"},
    )
    assert side.status_code == 201 and side.json()["channel"] == "side_camera"
    unauthorized = client.post(
        f"/api/sessions/{sid}/side-frames",
        data={"captured_at_ms": str(T0)},
        files={"frame": ("s.jpg", JPEG, "image/jpeg")},
        headers={"Authorization": "Bearer wrong"},
    )
    assert unauthorized.status_code == 401 and unauthorized.json()["code"] == "UPLOAD_UNAUTHORIZED"

    # 화면·웹캠 프레임 + 화면 공유 대상
    assert upload(client, sid, "screen", T0 + 10_000, screen_surface="monitor").status_code == 201
    assert upload(client, sid, "webcam", T0 + 12_000).status_code == 201
    bad = client.post(
        f"/api/sessions/{sid}/frames",
        params={"channel": "webcam"},
        data={"captured_at_ms": str(T0)},
        files={"frame": ("x.gif", b"GIF89a", "image/gif")},
    )
    assert bad.status_code == 422 and bad.json()["code"] == "INVALID_FRAME"
    state = client.get(f"/api/sessions/{sid}").json()["channels"]
    assert {state[k]["status"] for k in ("screen", "webcam", "side_camera")} == {"connected"}
    assert state["screen_surface"] == "monitor"
    client.post(f"/api/sessions/{sid}/screen-surface", json={"surface": "window"})
    assert client.get(f"/api/sessions/{sid}").json()["channels"]["screen"]["status"] == "missing"

    # 관찰 보고
    obs = client.post(
        f"/api/sessions/{sid}/observations",
        json=[
            {
                "channel": "side_camera",
                "at_ms": T0 + 11_000,
                "kind": "second_device",
                "detail": "휴대폰",
            },
            {"channel": "webcam", "at_ms": T0 + 13_000, "kind": "gaze_off_while_speaking"},
        ],
    )
    assert obs.json() == {"accepted": 2}
    invalid = client.post(
        f"/api/sessions/{sid}/observations",
        json=[{"channel": "webcam", "at_ms": 1, "kind": "cheating"}],
    )
    assert invalid.status_code == 422

    # 1번 질문: 실제 타이밍(질문 표시 T0)과 끼어들기 표시를 함께 보낸다 → 이후 질문은 그냥 진행
    interjection = q1["interjections"][0]
    telemetry = {
        "shown_at_ms": T0,
        "record_started_ms": T0 + 40,
        "speech_onset_ms": T0 + 1_500,
        "speech_segments": [
            [T0 + 1_500, T0 + 6_000],
            [T0 + 6_200, T0 + 12_400],
            [T0 + 22_000, T0 + 30_000],
        ],
        "visibility_events": [],
        "interjections_shown": [{"id": interjection["id"], "at_ms": T0 + 12_000}],
    }
    r = answer(
        client, sid, q1["id"], q1["turns"][0]["id"], text=CONCRETE, telemetry=telemetry, duration=31
    )
    assert r.status_code == 200, r.text
    turn: dict[str, Any] | None = r.json()["next_turn"]
    for q in session["questions"]:
        if q["id"] != q1["id"]:
            turn = q["turns"][0]
        while turn is not None:
            turn = answer(client, sid, q["id"], turn["id"], text=CONCRETE).json()["next_turn"]
    assert client.post(f"/api/sessions/{sid}/complete").json()["report_ready"]

    report = client.get(f"/api/sessions/{sid}/report").json()
    assert report["exam_mode"] == "pc_side_camera"
    item1 = report["items"][0]
    codes = {s["code"] for s in item1["signals"]}
    assert {"second_device", "gaze_off_while_speaking", "stall_after_interjection"} <= codes
    assert report["integrity"]["needs_check"] is True
    timeline = item1["turns"][0]["attempts"][0]["timeline"]
    assert timeline["interjections_shown"] == [{"id": interjection["id"], "at_ms": 12_000}]
    assert item1["interjections"] == q1["interjections"]

    evidence = client.get(f"/api/sessions/{sid}/evidence", params={"question_id": q1["id"]}).json()
    window = evidence["windows"][0]
    assert window["start_ms"] <= T0 + 11_000 <= window["end_ms"]
    assert "second_device" in window["reason_codes"]
    assert "다른 기기 화면이 보임" in window["reason_labels_ko"]
    assert [f["at_ms"] for f in window["frames"]["side"]] == [T0 + 11_000]
    assert len(window["frames"]["screen"]) == 1 and len(window["frames"]["webcam"]) == 1
    image = client.get(window["frames"]["side"][0]["url"])
    assert image.status_code == 200 and image.content == JPEG
    assert image.headers["content-type"] == "image/jpeg"
    assert client.get("/api/frames/nope").json()["code"] == "FRAME_NOT_FOUND"

    rows = client.get("/api/sessions").json()
    assert rows[0]["needs_check"] is True and rows[0]["exam_mode"] == "pc_side_camera"


def test_evidence_requires_a_completed_session(client: TestClient) -> None:
    session = start(client)
    r = client.get(f"/api/sessions/{session['id']}/evidence")
    assert r.status_code == 409 and r.json()["code"] == "REPORT_NOT_READY"


def test_demo_seed_relayed_has_three_channel_evidence(client: TestClient) -> None:
    rows = client.post("/api/demo/seed").json()["sessions"]
    relayed = rows[1]
    assert relayed["exam_mode"] == "pc_side_camera"
    report = client.get(f"/api/sessions/{relayed['id']}/report").json()
    codes = {s["code"] for item in report["items"] for s in item["signals"]}
    assert {
        "second_device",
        "gaze_off_while_speaking",
        "question_echo",
        "stall_after_interjection",
    } <= codes
    device = next(
        s for item in report["items"] for s in item["signals"] if s["code"] == "second_device"
    )
    assert "본 답변 0:11" in device["detail_ko"]
    evidence = client.get(f"/api/sessions/{relayed['id']}/evidence").json()
    assert evidence["windows"]
    first = evidence["windows"][0]
    assert all(first["frames"][k] for k in ("screen", "webcam", "side"))
    frame = client.get(first["frames"]["side"][0]["url"])
    assert frame.content[:2] == b"\xff\xd8"  # JPEG
    honest = client.get(f"/api/sessions/{rows[0]['id']}/report").json()
    assert honest["integrity"]["needs_check"] is False
    assert "부정행위" not in json.dumps(report, ensure_ascii=False)


def test_evidence_windows_stay_short_enough_to_tell_which_signal_they_show(
    client: TestClient,
) -> None:
    """증거 구간이 세션 전체 하나(신호 8종)로 뭉치지 않는다(#9): 구간은 30초 이내, 여러 개로 나뉜다."""
    rows = client.post("/api/demo/seed").json()["sessions"]
    relayed = next(r for r in rows if r["student_name"] == "이서연")
    windows = client.get(f"/api/sessions/{relayed['id']}/evidence").json()["windows"]
    assert len(windows) >= 4
    assert all(w["end_ms"] - w["start_ms"] <= 30_000 for w in windows)
    assert max(len(w["reason_codes"]) for w in windows) <= 4
    assert [w["start_ms"] for w in windows] == sorted(w["start_ms"] for w in windows)
    report = client.get(f"/api/sessions/{relayed['id']}/report").json()
    timed = {s["code"] for i in report["items"] for s in i["signals"] if s["at_ms"] is not None}
    assert {c for w in windows for c in w["reason_codes"]} == timed  # 빠진 신호는 없다


def test_nearby_signals_merge_only_up_to_the_window_cap() -> None:
    def signal(code: SignalCode, at_sec: int) -> IntegritySignal:
        return IntegritySignal(code, "", 1.0, None, at_ms=at_sec * 1000)

    chain = [
        signal(SignalCode.SLOW_ONSET, 100),
        signal(SignalCode.WRITTEN_STYLE, 108),  # 가까운 신호는 한 구간으로
        signal(SignalCode.LEFT_APP, 125),  # 합치면 30초를 넘는다 → 새 구간
        signal(SignalCode.SECOND_DEVICE, 300),  # 멀리 떨어진 신호
    ]
    windows = merge_windows(chain)
    assert [(s // 1000, e // 1000, codes) for s, e, codes in windows] == [
        (90, 118, [SignalCode.SLOW_ONSET, SignalCode.WRITTEN_STYLE]),
        (115, 135, [SignalCode.LEFT_APP]),
        (290, 310, [SignalCode.SECOND_DEVICE]),
    ]
