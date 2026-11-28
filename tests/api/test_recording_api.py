"""응시 녹화 API: 과제 설정 → 학생 동의 → 조각 올리기 → 마무리 → 교수 재생(Range·표시) → 삭제."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.infrastructure.recording_store import FfmpegRemuxer
from tests.api.test_assignments import finish
from tests.api.test_flow import PROBLEM, make_client
from tests.api.test_professor_control import create
from tests.api.test_recording_settings_api import EVIDENCE, FULL_CAMERA, join
from tests.infrastructure.test_recording_store import (
    FFMPEG,
    assert_plays,
    make_segment,
)

WEBM = {"Content-Type": "video/webm;codecs=vp8,opus"}
WEBM_HEAD = b"\x1aE\xdf\xa3"  # 녹화기가 처음 내놓는 조각의 첫 4바이트(EBML 머리)
# 받은 그대로 보관한다(ffmpeg 없이) — 결과가 어느 기계에서나 같게
PLAIN = {"recording_remux": False}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client(**PLAIN) as c:
        yield c


def recorded(client: TestClient, **extra: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """전체 녹화 과제와, 동의까지 마친 응시."""
    assignment = create(client, recording=FULL_CAMERA, **extra)
    session = join(client, assignment)
    agreed = client.post(f"/api/sessions/{session['id']}/recordings/consent", json={"agreed": True})
    assert agreed.status_code == 200, agreed.text
    return assignment, session


def chunk(
    client: TestClient,
    sid: str,
    seq: int,
    data: bytes,
    *,
    source: str = "camera",
    started_at_ms: int | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    params: dict[str, Any] = {"seq": seq}
    if started_at_ms is not None:
        params["started_at_ms"] = started_at_ms
    return client.post(
        f"/api/sessions/{sid}/recordings/{source}/chunks",
        params=params,
        content=data,
        headers=WEBM if headers is None else headers,
    )


def test_an_evidence_assignment_accepts_nothing_about_recording(client: TestClient) -> None:
    session = join(client, create(client))
    assert session["recording"] == EVIDENCE
    # 근거 사진 과제에서는 녹화와 관련된 것을 아무것도 받지 않는다
    sid = session["id"]
    for r in (
        client.post(f"/api/sessions/{sid}/recordings/consent", json={"agreed": True}),
        chunk(client, sid, 0, b"x", started_at_ms=1),
        client.post(f"/api/sessions/{sid}/recordings/camera/finish"),
    ):
        assert r.status_code == 409 and r.json()["code"] == "RECORDING_NOT_ENABLED", r.text
        assert r.headers["content-type"].startswith(PROBLEM)
    listing = client.get(f"/api/sessions/{sid}/recordings").json()
    assert listing == {
        "session_id": sid,
        "mode": "evidence",
        "consent_at": None,
        "retention_until": None,
        "items": [],
        "markers": [],
    }
    assert client.get(f"/api/sessions/{sid}/recordings/camera/media").status_code == 404


# ── 동의 ────────────────────────────────────────────────────────────────


def test_nothing_is_recorded_before_the_student_agrees(client: TestClient) -> None:
    assignment = create(client, recording=FULL_CAMERA)
    session = join(client, assignment)
    sid = session["id"]
    assert session["recording"] == FULL_CAMERA and session["recording_consent_at"] is None
    early = chunk(client, sid, 0, b"x" * 10, started_at_ms=1)
    assert early.status_code == 409 and early.json()["code"] == "RECORDING_CONSENT_REQUIRED"
    assert early.json()["message"] == "녹화 안내에 동의한 뒤에 시작할 수 있어요."
    refused = client.post(f"/api/sessions/{sid}/recordings/consent", json={"agreed": False})
    assert refused.status_code == 422
    assert client.post(f"/api/sessions/{sid}/recordings/consent", json={}).status_code == 422
    assert client.get(f"/api/sessions/{sid}").json()["recording_consent_at"] is None
    assert client.get(f"/api/sessions/{sid}/recordings").json()["items"] == []

    agreed = client.post(f"/api/sessions/{sid}/recordings/consent", json={"agreed": True})
    assert agreed.status_code == 200
    consent_at = agreed.json()["recording_consent_at"]
    again = client.post(f"/api/sessions/{sid}/recordings/consent", json={"agreed": True})
    assert again.json() == {"recording_consent_at": consent_at}  # 다시 보내도 처음 시각
    assert client.get(f"/api/sessions/{sid}").json()["recording_consent_at"] == consent_at
    assert chunk(client, sid, 0, b"x" * 10, started_at_ms=1).status_code == 201
    listing = client.get(f"/api/sessions/{sid}/recordings").json()
    assert listing["mode"] == "full" and listing["consent_at"] == consent_at
    missing = client.post("/api/sessions/nope/recordings/consent", json={"agreed": True})
    assert missing.status_code == 404 and missing.json()["code"] == "SESSION_NOT_FOUND"


# ── 조각 ────────────────────────────────────────────────────────────────


def test_chunks_append_in_order_resends_are_idempotent_and_gaps_are_refused(
    client: TestClient,
) -> None:
    _, session = recorded(client)
    sid = session["id"]
    first = chunk(client, sid, 0, b"AAAA", started_at_ms=1_000)
    assert first.status_code == 201
    assert first.json() == {"source": "camera", "next_seq": 1, "received_bytes": 4}
    second = chunk(client, sid, 1, b"BBB")
    assert second.json() == {"source": "camera", "next_seq": 2, "received_bytes": 7}
    # 이미 받은 번호를 다시 보내면 그때와 같은 답(200), 붙이지 않는다
    resend = chunk(client, sid, 0, b"AAAA", started_at_ms=1_000)
    assert resend.status_code == 200 and resend.json() == first.json()
    assert chunk(client, sid, 1, b"BBB").json() == second.json()
    # 같은 번호라도 내용이 다르면 재전송이 아니다: 버리지 않고 다음 번호를 알려 준다
    for other in (b"XXX", b"different", b""):
        changed = chunk(client, sid, 1, other)
        assert changed.status_code == 409 and changed.json()["code"] == "RECORDING_OUT_OF_ORDER"
        assert changed.json()["expected_seq"] == 2
    gap = chunk(client, sid, 3, b"DD")
    assert gap.status_code == 409 and gap.headers["content-type"].startswith(PROBLEM)
    assert gap.json()["code"] == "RECORDING_OUT_OF_ORDER" and gap.json()["expected_seq"] == 2
    third = chunk(client, sid, 2, b"CC", headers={"Content-Type": "application/octet-stream"})
    assert third.status_code == 201 and third.json()["received_bytes"] == 9
    media = client.get(f"/api/sessions/{sid}/recordings/camera/media")
    assert media.status_code == 200 and media.content == b"AAAABBBCC"
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    assert (
        item["status"] == "recording" and item["size_bytes"] == 9 and item["mime"] == "video/webm"
    )
    assert item["started_at"] == "1970-01-01T00:00:01Z" and item["duration_ms"] is None


def test_chunk_requests_are_validated(client: TestClient) -> None:
    _, session = recorded(client)
    sid = session["id"]
    assert chunk(client, sid, -1, b"x").status_code == 422
    no_seq = client.post(f"/api/sessions/{sid}/recordings/camera/chunks", content=b"x")
    assert no_seq.status_code == 422 and no_seq.json()["errors"][0]["loc"] == ["query", "seq"]
    first_gap = chunk(client, sid, 2, b"x", started_at_ms=1)
    assert first_gap.status_code == 409 and first_gap.json()["expected_seq"] == 0
    wrong = chunk(client, sid, 0, b"x", started_at_ms=1, headers={"Content-Type": "image/png"})
    assert wrong.status_code == 415 and wrong.json()["code"] == "RECORDING_UNSUPPORTED_TYPE"
    # 과제가 정하지 않은 대상, 정해지지 않은 이름(파일 이름으로 쓰이는 값은 둘뿐이다)
    screen = chunk(client, sid, 0, b"x", source="screen", started_at_ms=1)
    assert screen.status_code == 409 and screen.json()["code"] == "RECORDING_NOT_ENABLED"
    for name in ("side", "..%2F..%2Fetc", "camera.webm"):
        assert chunk(client, sid, 0, b"x", source=name, started_at_ms=1).status_code in (404, 422)
    assert chunk(client, "nope", 0, b"x", started_at_ms=1).json()["code"] == "SESSION_NOT_FOUND"
    assert client.get(f"/api/sessions/{sid}/recordings").json()["items"] == []
    mp4 = chunk(client, sid, 0, b"ftyp", started_at_ms=5, headers={"Content-Type": "video/mp4"})
    assert mp4.status_code == 201
    mixed = chunk(client, sid, 1, b"webm")  # 같은 녹화에 다른 형식을 섞지 못한다
    assert mixed.status_code == 415
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    assert item["mime"] == "video/mp4" and item["size_bytes"] == 4


@pytest.mark.parametrize(
    ("head", "mime"),
    [
        (b"\x1aE\xdf\xa3\x9fB\x86\x81\x01", "video/webm"),  # EBML 머리
        (b"\x00\x00\x00\x1cftypiso5\x00\x00", "video/mp4"),  # 사파리의 조각난 MP4
        (b"?", "video/webm"),  # 알 수 없으면 WebM으로 둔다(받은 것은 그대로 남는다)
    ],
)
@pytest.mark.parametrize("content_type", ["", "application/octet-stream", None])
def test_a_first_chunk_without_a_type_is_recognised_by_its_first_bytes(
    client: TestClient, head: bytes, mime: str, content_type: str | None
) -> None:
    """브라우저의 `blob.type`이 비어 있을 수 있다 — 형식을 적지 않아도 받는다."""
    _, session = recorded(client)
    sid = session["id"]
    headers = {} if content_type is None else {"Content-Type": content_type}
    first = chunk(client, sid, 0, head + b"-rest", started_at_ms=1_000, headers=headers)
    assert first.status_code == 201, first.text
    assert chunk(client, sid, 1, b"more", headers=headers).json()["received_bytes"] == len(head) + 9
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    assert item["mime"] == mime
    media = client.get(f"/api/sessions/{sid}/recordings/camera/media")
    assert media.content == head + b"-rest" + b"more" and media.headers["content-type"] == mime


def test_without_started_at_ms_the_server_estimates_when_the_recorder_started(
    client: TestClient,
) -> None:
    """화면이 녹화기 시작 시각을 보내지 않아도 받는다: 0번 조각이 온 때로 어림한다."""
    _, session = recorded(client)
    sid = session["id"]
    before = int(time.time() * 1000)
    first = chunk(client, sid, 0, b"AAAA")
    assert first.status_code == 201 and first.json()["next_seq"] == 1
    assert chunk(client, sid, 1, b"BB").status_code == 201
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    started = datetime.fromisoformat(item["started_at"]).timestamp() * 1000
    assert before - 1 <= started <= time.time() * 1000
    resend = chunk(client, sid, 0, b"AAAA")
    assert resend.status_code == 200 and resend.json() == first.json()


def test_a_refreshed_page_restarts_from_zero_and_is_told_where_to_continue(
    client: TestClient,
) -> None:
    """새로 고침 뒤: 새 녹화기가 0번부터 다시 보낸다. 조용히 버리지 않고, 새 구간으로 이어 받는다."""
    _, session = recorded(client)
    sid = session["id"]
    chunk(client, sid, 0, WEBM_HEAD + b"first-recorder", started_at_ms=1_000)
    chunk(client, sid, 1, b"cluster-1")
    chunk(client, sid, 2, b"cluster-2")
    # 새 녹화기의 첫 조각(새 머리 + 새 시작 시각)을 0번으로 보낸다 → 내용이 달라 409 + 다음 번호
    fresh = WEBM_HEAD + b"second-recorder"
    refused = chunk(client, sid, 0, fresh, started_at_ms=90_000)
    assert refused.status_code == 409 and refused.json()["code"] == "RECORDING_OUT_OF_ORDER"
    assert refused.json()["expected_seq"] == 3
    # 화면은 같은 조각을 그 번호로 다시 보낸다(시작 시각은 0번에만 붙이므로 이번에는 없다)
    resumed = chunk(client, sid, 3, fresh)
    assert resumed.status_code == 201
    assert resumed.json() == {"source": "camera", "next_seq": 4, "received_bytes": 55}
    assert chunk(client, sid, 3, fresh).status_code == 200  # 그 조각의 재전송
    assert chunk(client, sid, 4, b"cluster-3").json()["next_seq"] == 5
    # 새 머리로 시작하는 조각은 앞 조각 뒤에 붙이지 않고 구간 파일을 따로 둔다
    recording = client.app.state.container.recordings._store.get(sid)  # type: ignore[attr-defined]
    segments = recording.tracks["camera"].segments
    assert [len(segment.chunk_sizes) for segment in segments] == [3, 2]
    # 돌려보낸 0번 조각에 붙어 있던 시작 시각을 새 구간이 쓴다
    assert [segment.started_at_ms for segment in segments] == [1_000, 90_000]
    assert not segments[1].started_at_estimated
    media = client.get(f"/api/sessions/{sid}/recordings/camera/media")
    assert media.content == WEBM_HEAD + b"first-recordercluster-1cluster-2"  # 첫 구간은 온전하다
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    assert item["status"] == "recording" and item["started_at"] == "1970-01-01T00:00:01Z"
    assert item["size_bytes"] == 64  # 18 + 9 + 9 + 19 + 9
    # 같은 화면에서 녹화기만 바뀐 경우(화면 공유를 다시 잡음): 번호는 이어지고 머리로 새 구간을 안다
    assert chunk(client, sid, 5, WEBM_HEAD + b"third").status_code == 201
    recording = client.app.state.container.recordings._store.get(sid)  # type: ignore[attr-defined]
    third = recording.tracks["camera"].segments[2]
    assert third.started_at_estimated and third.chunk_sizes == [9]
    # 다른 시작 시각이 붙어 온 조각도 새 구간이다
    assert chunk(client, sid, 6, b"no-head", started_at_ms=200_000).status_code == 201
    recording = client.app.state.container.recordings._store.get(sid)  # type: ignore[attr-defined]
    assert [s.started_at_ms for s in recording.tracks["camera"].segments][3] == 200_000
    # ffmpeg가 없는 서버: 구간을 잇지 못하면 재생용 파일은 첫 구간만(깨지지 않게), 나머지는 그대로 둔다
    assert client.post(f"/api/sessions/{sid}/recordings/camera/finish").json()["status"] == "ready"
    media = client.get(f"/api/sessions/{sid}/recordings/camera/media")
    assert media.content == WEBM_HEAD + b"first-recordercluster-1cluster-2"


def test_limits_refuse_chunks_with_413_and_keep_what_was_stored() -> None:
    limits = {"max_recording_chunk_bytes": 10, "max_recording_session_bytes": 25}
    with make_client(**PLAIN, **limits, max_recording_store_bytes=40) as client:
        _, session = recorded(client)
        sid = session["id"]
        big = chunk(client, sid, 0, b"x" * 11, started_at_ms=1)
        assert big.status_code == 413 and big.json()["code"] == "RECORDING_TOO_LARGE"
        assert big.json()["message"] == "녹화 용량 한도를 넘어 더 저장하지 못했어요."
        assert client.get(f"/api/sessions/{sid}/recordings").json()["items"] == []
        for seq in range(2):
            assert chunk(client, sid, seq, b"y" * 10, started_at_ms=1).status_code == 201
        # 응시 하나의 한도(25바이트): 남은 5바이트까지만
        over = chunk(client, sid, 2, b"z" * 6)
        assert over.status_code == 413
        assert chunk(client, sid, 2, b"z" * 5).json()["received_bytes"] == 25
        assert chunk(client, sid, 3, b"!").status_code == 413
        assert (
            chunk(client, sid, 1, b"y" * 10).status_code == 200
        )  # 받은 조각의 재전송은 여전히 200
        media = client.get(f"/api/sessions/{sid}/recordings/camera/media")
        assert media.content == b"y" * 20 + b"z" * 5
        # 서버 전체 한도(40바이트): 다른 학생은 남은 15바이트까지만
        _, other = recorded(client)
        assert chunk(client, other["id"], 0, b"a" * 10, started_at_ms=1).status_code == 201
        assert chunk(client, other["id"], 1, b"b" * 6).status_code == 413
        assert chunk(client, other["id"], 1, b"b" * 5).status_code == 201
        full = chunk(client, other["id"], 2, b"c")
        assert full.status_code == 413 and "가득" in full.json()["detail"]
        # 교수가 지우면 자리가 난다
        assert client.delete(f"/api/sessions/{sid}/recordings").status_code == 204
        assert chunk(client, other["id"], 2, b"c").status_code == 201


# ── 마무리 ────────────────────────────────────────────────────────────────


def test_finish_closes_the_recording_and_only_a_new_recorder_reopens_it(
    client: TestClient,
) -> None:
    _, session = recorded(client)
    sid = session["id"]
    nothing = client.post(f"/api/sessions/{sid}/recordings/camera/finish")
    assert nothing.status_code == 404 and nothing.json()["code"] == "RECORDING_NOT_FOUND"
    chunk(client, sid, 0, b"AAAA", started_at_ms=1_000)
    chunk(client, sid, 1, b"BB")
    done = client.post(f"/api/sessions/{sid}/recordings/camera/finish")
    assert done.status_code == 200 and done.json() == {"source": "camera", "status": "ready"}
    assert client.post(f"/api/sessions/{sid}/recordings/camera/finish").json() == done.json()
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    assert item["status"] == "ready" and item["size_bytes"] == 6
    # 정리한 녹화에는 더 붙이지 못한다. 받은 조각의 재전송은 그대로 200
    late = chunk(client, sid, 2, b"CC")
    assert late.status_code == 409 and late.json()["code"] == "RECORDING_CLOSED"
    assert chunk(client, sid, 1, b"BB").status_code == 200
    # 응시 중에 녹화기가 다시 시작되면(새로 고침) 새 구간으로 다시 연다
    fresh = WEBM_HEAD + b"again"
    refused = chunk(client, sid, 0, fresh, started_at_ms=60_000)
    assert refused.status_code == 409 and refused.json()["expected_seq"] == 2
    reopened = chunk(client, sid, 2, fresh)
    assert reopened.status_code == 201
    assert reopened.json() == {"source": "camera", "next_seq": 3, "received_bytes": 15}
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    assert item["status"] == "recording" and item["started_at"] == "1970-01-01T00:00:01Z"
    assert client.post(f"/api/sessions/{sid}/recordings/camera/finish").json()["status"] == "ready"


def test_completing_the_session_does_not_close_the_recording(client: TestClient) -> None:
    """마지막 조각과 마무리 요청은 응시 완료 뒤에 온다. 닫는 것은 `finish`(또는 자동 마무리)뿐이다."""
    _, session = recorded(client)
    sid = session["id"]
    started = int(time.time() * 1000) - 2_000
    assert chunk(client, sid, 0, b"AAAA", started_at_ms=started).status_code == 201
    early = client.get(f"/api/sessions/{sid}/report")
    assert early.status_code == 409  # 완료 전
    finish(client, session)  # POST …/complete
    listing = client.get(f"/api/sessions/{sid}/recordings").json()
    (item,) = listing["items"]
    assert item["status"] == "recording" and item["duration_ms"] is None
    assert client.get(f"/api/sessions/{sid}/report").json()["recordings_available"] is True
    tail = chunk(client, sid, 1, b"TAIL")  # 완료 뒤에 도착한 마지막 조각
    assert tail.status_code == 201 and tail.json()["received_bytes"] == 8
    restarted = chunk(client, sid, 2, WEBM_HEAD + b"new")  # 완료 뒤라도 마무리 전이면 받는다
    assert restarted.status_code == 201
    done = client.post(f"/api/sessions/{sid}/recordings/camera/finish")
    assert done.json() == {"source": "camera", "status": "ready"}
    listing = client.get(f"/api/sessions/{sid}/recordings").json()
    (item,) = listing["items"]
    assert item["status"] == "ready" and item["duration_ms"] is not None
    assert listing["retention_until"] is not None and listing["consent_at"] is not None
    # 마무리한 뒤에야 닫힌다: 이어 붙이기도, 새 녹화기도 받지 않는다
    for seq, data in (
        (3, b"more"),
        (3, WEBM_HEAD + b"again"),
        (0, WEBM_HEAD + b"again"),
        (9, b"x"),
    ):
        closed = chunk(client, sid, seq, data, started_at_ms=started + 99_000)
        assert closed.status_code == 409 and closed.json()["code"] == "RECORDING_CLOSED", seq
    assert chunk(client, sid, 1, b"TAIL").status_code == 200  # 받은 조각의 재전송은 여전히 200
    assert client.post(f"/api/sessions/{sid}/reevaluate").json()["recordings_available"] is True
    assert client.post(f"/api/sessions/{sid}/complete").status_code == 200  # 완료는 멱등


def test_a_recording_never_finished_is_finalized_by_the_server_after_a_while() -> None:
    """학생이 창을 닫아 `finish`가 오지 않았다: 조각이 한동안 오지 않으면 조회할 때 서버가 마무리한다."""
    with make_client(recording_remux=False, recording_auto_finish_sec=0.4) as client:
        _, session = recorded(client)
        sid = session["id"]
        chunk(client, sid, 0, b"AAAA", started_at_ms=int(time.time() * 1000))
        finish(client, session)
        (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
        assert item["status"] == "recording"  # 아직은 조각이 올 수 있다
        assert chunk(client, sid, 1, b"TAIL").status_code == 201
        time.sleep(0.5)
        (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
        assert item["status"] == "ready" and item["size_bytes"] == 8
        assert chunk(client, sid, 2, b"late").json()["code"] == "RECORDING_CLOSED"


def test_restarts_keep_fresh_recordings_open_and_finish_abandoned_ones(tmp_path: Path) -> None:
    disk = {"store": "file", "data_dir": str(tmp_path), "recording_remux": False}
    with make_client(**disk) as client:
        _, session = recorded(client)
        sid = session["id"]
        chunk(client, sid, 0, b"AAAA", started_at_ms=int(time.time() * 1000))
        chunk(client, sid, 1, b"BB")
    assert (tmp_path / "recordings" / sid / "camera.seg0.webm").read_bytes() == b"AAAABB"
    with make_client(
        **disk
    ) as client:  # 서버가 다시 켜졌다: 방금까지 오던 녹화는 그대로 이어 받는다
        assert client.get(f"/api/sessions/{sid}").json()["recording_consent_at"] is not None
        assert chunk(client, sid, 1, b"BB").status_code == 200
        assert chunk(client, sid, 2, b"!").json() == {
            "source": "camera",
            "next_seq": 3,
            "received_bytes": 7,
        }
        (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
        assert item["status"] == "recording"
    # 오래 멈춘 녹화(여기서는 기준을 0초로)는 켤 때 서버가 마무리한다
    with make_client(**disk, recording_auto_finish_sec=0) as client:
        for _ in range(100):
            (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
            if item["status"] == "ready":
                break
            time.sleep(0.02)
        assert item["status"] == "ready"
        assert client.get(f"/api/sessions/{sid}/recordings/camera/media").content == b"AAAABB!"
        assert (tmp_path / "recordings" / sid / "camera.webm").exists()
        assert chunk(client, sid, 3, b"more").json()["code"] == "RECORDING_CLOSED"


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg가 없다")
def test_with_ffmpeg_a_refreshed_recording_becomes_one_seekable_file(tmp_path: Path) -> None:
    """실제 영상으로: 녹화기 둘(2초·3초)의 조각이 한 파일(약 5초)이 되고, 표시는 구간을 넘어 놓인다.

    새로 고침 뒤 녹화기는 트랙 순서가 다를 수 있다(이슈 #18: 앞은 영상 → 소리, 뒤는 소리 → 영상)."""
    first = make_segment(tmp_path / "a.webm", 2)
    second = make_segment(tmp_path / "b.webm", 3, audio_first=True)
    assert first[:4] == WEBM_HEAD == second[:4]
    with make_client() as client:  # ffmpeg를 쓴다
        _, session = recorded(client)
        sid = session["id"]
        t0 = int(time.time() * 1000) - 60_000
        half = len(first) // 2
        assert chunk(client, sid, 0, first[:half], started_at_ms=t0).status_code == 201
        assert chunk(client, sid, 1, first[half:]).status_code == 201
        # 새로 고침: 10초 뒤에 새 녹화기가 시작됐다
        cut = len(second) // 2
        refused = chunk(client, sid, 0, second[:cut], started_at_ms=t0 + 10_000)
        assert refused.status_code == 409 and refused.json()["expected_seq"] == 2
        assert chunk(client, sid, 2, second[:cut]).status_code == 201
        assert chunk(client, sid, 3, second[cut:]).json()["next_seq"] == 4
        done = client.post(f"/api/sessions/{sid}/recordings/camera/finish")
        assert done.json()["status"] == "processing"
        for _ in range(200):
            (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
            if item["status"] != "processing":
                break
            time.sleep(0.05)
        assert item["status"] == "ready" and 4_500 <= item["duration_ms"] <= 5_500
        media = client.get(item["url"])
        assert media.status_code == 200 and len(media.content) == item["size_bytes"]
        (tmp_path / "joined.webm").write_bytes(media.content)
        remuxer = FfmpegRemuxer.detect()
        assert remuxer is not None
        assert remuxer.duration_ms(tmp_path / "joined.webm") == item["duration_ms"]
        track = client.app.state.container.recordings._store.get(sid).tracks["camera"]  # type: ignore[attr-defined]
        durations = [segment.duration_ms for segment in track.segments]
        assert all(segment.merged for segment in track.segments)
        assert 1_800 <= durations[0] <= 2_300 and 2_800 <= durations[1] <= 3_300
        assert track.offset_of(t0 + 1_000) == 1_000
        assert track.offset_of(t0 + 5_000) == durations[0]  # 녹화가 끊긴 사이: 앞 구간의 끝
        assert track.offset_of(t0 + 11_000) == durations[0] + 1_000  # 둘째 구간의 1초 지점
        assert_plays(tmp_path / "joined.webm", [durations[0]])  # 둘째 구간으로 건너뛰어도 풀린다


# ── 교수: 재생 ────────────────────────────────────────────────────────────


def test_media_supports_range_requests(client: TestClient) -> None:
    _, session = recorded(client)
    sid = session["id"]
    data = bytes(range(256)) * 4  # 1024바이트
    chunk(client, sid, 0, data[:600], started_at_ms=1_000)
    chunk(client, sid, 1, data[600:])
    client.post(f"/api/sessions/{sid}/recordings/camera/finish")
    (item,) = client.get(f"/api/sessions/{sid}/recordings").json()["items"]
    url = item["url"]
    assert url.startswith(f"/api/sessions/{sid}/recordings/camera/media?v=")

    whole = client.get(url)
    assert whole.status_code == 200 and whole.content == data
    assert whole.headers["content-type"] == "video/webm"
    assert whole.headers["accept-ranges"] == "bytes" and whole.headers["content-length"] == "1024"
    assert "content-range" not in whole.headers and "no-store" in whole.headers["cache-control"]

    def ranged(value: str) -> Any:
        return client.get(url, headers={"Range": value})

    start = ranged("bytes=0-99")
    assert start.status_code == 206 and start.content == data[:100]
    assert start.headers["content-range"] == "bytes 0-99/1024"
    assert start.headers["content-length"] == "100" and start.headers["accept-ranges"] == "bytes"
    assert start.headers["content-type"] == "video/webm"
    middle = ranged("bytes=500-700")
    assert middle.status_code == 206 and middle.content == data[500:701]
    assert middle.headers["content-range"] == "bytes 500-700/1024"
    open_end = ranged("bytes=1000-")
    assert (
        open_end.content == data[1000:]
        and open_end.headers["content-range"] == "bytes 1000-1023/1024"
    )
    suffix = ranged("bytes=-24")
    assert suffix.status_code == 206 and suffix.content == data[-24:]
    assert suffix.headers["content-range"] == "bytes 1000-1023/1024"
    assert ranged("bytes=-5000").content == data  # 파일보다 긴 꼬리는 전체
    clipped = ranged("bytes=1000-9999")
    assert clipped.status_code == 206 and clipped.headers["content-range"] == "bytes 1000-1023/1024"
    assert ranged("bytes=0-0").content == data[:1]
    assert ranged("bytes=0-9,20-29").status_code == 200  # 여러 구간은 전체로 답한다
    for invalid in (
        "bytes=1024-",
        "bytes=2000-3000",
        "bytes=700-500",
        "bytes=-0",
        "bytes=-",
        "frames=0-1",
        "bytes=a-b",
    ):
        bad = ranged(invalid)
        assert bad.status_code == 416, invalid
        assert bad.headers["content-range"] == "bytes */1024"
        assert bad.json()["code"] == "RANGE_NOT_SATISFIABLE"
    assert (
        client.get(f"/api/sessions/{sid}/recordings/screen/media").json()["code"]
        == "RECORDING_NOT_FOUND"
    )
    assert (
        client.get("/api/sessions/nope/recordings/camera/media").json()["code"]
        == "SESSION_NOT_FOUND"
    )


def test_markers_are_offsets_into_each_recording() -> None:
    with make_client(**PLAIN) as client:
        assignment = create(
            client,
            exam_mode="pc_side_camera",
            recording={"mode": "full", "sources": ["camera", "screen"]},
        )
        session = join(client, assignment)
        sid = session["id"]
        client.post(f"/api/sessions/{sid}/recordings/consent", json={"agreed": True})
        t0 = int(time.time() * 1000) - 60_000  # 카메라 녹화기를 시작한 때(학생 기기 시계)
        chunk(client, sid, 0, b"CAM", started_at_ms=t0)
        chunk(client, sid, 0, b"SCREEN", source="screen", started_at_ms=t0 + 200)
        q1 = session["questions"][0]
        shown = t0 + 12_000
        r = client.post(
            f"/api/sessions/{sid}/questions/{q1['id']}/turns/{q1['turns'][0]['id']}/answer",
            data={
                "duration_sec": "20",
                "transcript": "음, 객담 때문에 산소가 떨어져서요.",
                "shown_at_ms": str(shown),
                "record_started_ms": str(shown + 40),
                "speech_onset_ms": str(shown + 1_500),
            },
        )
        assert r.status_code == 200, r.text
        follow = r.json()["next_turn"]
        while follow:
            r = client.post(
                f"/api/sessions/{sid}/questions/{q1['id']}/turns/{follow['id']}/answer",
                data={"duration_sec": "10", "transcript": "음, 객담 때문에 산소가 떨어져서요."},
            )
            follow = r.json()["next_turn"]
        choice = q1["tap_task"]["choices"][0]["id"]
        client.post(
            f"/api/sessions/{sid}/questions/{q1['id']}/tap",
            json={"selected": choice, "elapsed_ms": 4_200},
        )
        rest = dict(session, questions=session["questions"][1:])
        finish(client, rest)

        listing = client.get(f"/api/sessions/{sid}/recordings").json()
        assert [i["source"] for i in listing["items"]] == ["camera", "screen"]
        markers = listing["markers"]
        assert [m["at_ms"] for m in markers] == sorted(m["at_ms"] for m in markers)
        first = next(m for m in markers if m["kind"] == "question")
        assert first == {
            "at_ms": 12_000,
            "source_offset_ms": {"camera": 12_000, "screen": 11_800},
            "kind": "question",
            "question_id": q1["id"],
            "turn_id": q1["turns"][0]["id"],
            "label": "질문 1",
            "detail": "말 시작까지 1.5초 · 답변 20초",
        }
        labels = [m["label"] for m in markers]
        assert labels[0] == "질문 1" and labels[-1] == "응시 완료"
        assert "꼬리질문 1-1" in labels and "손으로 답하기 1" in labels
        assert {"질문 2", "꼬리질문 2-1"} <= set(labels)
        tap = next(m for m in markers if m["kind"] == "tap")
        assert tap["question_id"] == q1["id"] and tap["turn_id"] is None
        assert tap["detail"] == "4.2초 걸림"
        done = markers[-1]
        assert done["kind"] == "complete" and done["question_id"] is None
        # 서버 시각으로 잡은 순간들도 녹화 시작(1분 전) 뒤에 놓인다
        assert all(m["at_ms"] >= 12_000 for m in markers)
        assert all(
            m["source_offset_ms"]["camera"] - m["source_offset_ms"]["screen"] == 200
            for m in markers
        )
        report = client.get(f"/api/sessions/{sid}/report").json()
        signal_labels = {s["label_ko"] for item in report["items"] for s in item["signals"]}
        assert {m["label"] for m in markers if m["kind"] == "signal"} <= signal_labels
        assert "부정" not in str(listing)


def test_moments_before_a_recording_started_have_no_offset_in_it(client: TestClient) -> None:
    _, session = recorded(client)
    sid = session["id"]
    chunk(client, sid, 0, b"late start", started_at_ms=int(time.time() * 1000) + 3_600_000)
    finish(client, session)
    markers = client.get(f"/api/sessions/{sid}/recordings").json()["markers"]
    assert markers and all(m["at_ms"] == 0 and m["source_offset_ms"] == {} for m in markers)


# ── 교수: 삭제 · 접근 ─────────────────────────────────────────────────────


def test_delete_removes_everything_and_is_idempotent(client: TestClient) -> None:
    _, session = recorded(client)
    sid = session["id"]
    chunk(client, sid, 0, b"AAAA", started_at_ms=int(time.time() * 1000))
    finish(client, session)
    assert client.get(f"/api/sessions/{sid}/report").json()["recordings_available"] is True
    gone = client.delete(f"/api/sessions/{sid}/recordings")
    assert gone.status_code == 204 and gone.content == b""
    assert client.delete(f"/api/sessions/{sid}/recordings").status_code == 204
    listing = client.get(f"/api/sessions/{sid}/recordings").json()
    assert listing["items"] == [] and listing["markers"] == [] and listing["consent_at"] is None
    assert listing["mode"] == "full" and listing["retention_until"] is None
    assert client.get(f"/api/sessions/{sid}/recordings/camera/media").status_code == 404
    assert client.get(f"/api/sessions/{sid}/report").json()["recordings_available"] is False
    assert client.get(f"/api/sessions/{sid}").json()["recording_consent_at"] is None
    assert client.delete("/api/sessions/nope/recordings").status_code == 404


def test_only_the_professor_reads_recordings_and_students_need_their_own_token() -> None:
    strict = {"professor_token": "prof-secret", "require_session_token": True}
    prof = {"Authorization": "Bearer prof-secret"}
    with make_client(**PLAIN, **strict) as client:
        assignment = client.post(
            "/api/assignments",
            json={"title": "t", "goals": ["하나"], "mode": "demo", "recording": FULL_CAMERA},
            headers=prof,
        ).json()
        mine = join(client, assignment)
        other = join(client, assignment, "다른 학생")
        sid, token = mine["id"], {"X-Session-Token": mine["session_token"]}
        consent_url = f"/api/sessions/{sid}/recordings/consent"
        assert (
            client.post(consent_url, json={"agreed": True}).json()["code"] == "SESSION_UNAUTHORIZED"
        )
        stranger = {"X-Session-Token": other["session_token"]}
        denied = client.post(consent_url, json={"agreed": True}, headers=stranger)
        assert denied.status_code == 403 and denied.json()["code"] == "SESSION_FORBIDDEN"
        assert client.post(consent_url, json={"agreed": True}, headers=token).status_code == 200
        assert chunk(client, sid, 0, b"x", started_at_ms=1).status_code == 401
        assert (
            chunk(client, sid, 0, b"x", started_at_ms=1, headers=WEBM | stranger).status_code == 403
        )
        sent = chunk(client, sid, 0, b"video", started_at_ms=1, headers=WEBM | token)
        assert sent.status_code == 201
        finish_url = f"/api/sessions/{sid}/recordings/camera/finish"
        assert client.post(finish_url).status_code == 401
        assert client.post(finish_url, headers=token).status_code == 200
        # 학생(자기 토큰이 있어도)은 녹화를 보거나 지우지 못한다
        media_url = f"/api/sessions/{sid}/recordings/camera/media"
        for headers in ({}, token, {"Authorization": f"Bearer {mine['session_token']}"}):
            for method, url in (
                ("GET", f"/api/sessions/{sid}/recordings"),
                ("GET", media_url),
                ("DELETE", f"/api/sessions/{sid}/recordings"),
            ):
                r = client.request(method, url, headers=headers)
                assert r.status_code == 401 and r.json()["code"] == "PROFESSOR_UNAUTHORIZED"
        assert (
            client.get(media_url, params={"session_token": mine["session_token"]}).status_code
            == 401
        )
        assert client.get(f"/api/sessions/{sid}/recordings", headers=prof).status_code == 200
        assert client.get(media_url, headers=prof).content == b"video"
        # <video>는 헤더를 못 싣는다: 주소의 professor_token으로도 열린다
        by_query = client.get(media_url, params={"professor_token": "prof-secret"})
        assert by_query.status_code == 200 and by_query.content == b"video"
        assert client.get(media_url, params={"professor_token": "nope"}).status_code == 401
        assert client.delete(f"/api/sessions/{sid}/recordings", headers=prof).status_code == 204
