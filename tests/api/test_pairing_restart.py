"""이슈 #5: 서버를 다시 켜도(코드 갱신·도커 재배포) 측면 카메라가 같은 업로드 토큰으로 계속 올린다."""

from __future__ import annotations

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from tests.api.test_flow import make_client, start

JPEG = b"\xff\xd8\xff\xe0fake-jpeg"


def side_frame(client: TestClient, sid: str, upload_token: str, at: int) -> httpx.Response:
    return client.post(
        f"/api/sessions/{sid}/side-frames",
        headers={"Authorization": f"Bearer {upload_token}"},
        data={"captured_at_ms": str(at)},
        files={"frame": ("f.jpg", JPEG, "image/jpeg")},
    )


def test_side_camera_keeps_uploading_after_a_server_restart(tmp_path: Path) -> None:
    options = {"store": "file", "data_dir": str(tmp_path / "data")}
    with make_client(**options) as client:
        sid = start(client, mode="demo", exam_mode="pc_side_camera")["id"]
        pairing = client.post(f"/api/sessions/{sid}/pairing").json()
        device = client.post(f"/api/pair/{pairing['pair_token']}").json()
        assert side_frame(client, sid, device["upload_token"], 1_000).status_code == 201
        spare = client.post(f"/api/sessions/{sid}/pairing").json()  # 아직 안 찍은 QR

    with make_client(**options) as client:  # 같은 데이터 폴더로 다시 켠다
        assert side_frame(client, sid, device["upload_token"], 3_000).status_code == 201
        channels = client.get(f"/api/sessions/{sid}").json()["channels"]
        assert channels["side_camera"]["status"] == "connected"
        # 켜기 전에 띄운 QR도 10분 안이면 찍을 수 있고, 이미 쓴 QR은 여전히 못 쓴다
        assert client.post(f"/api/pair/{spare['pair_token']}").status_code == 200
        reused = client.post(f"/api/pair/{pairing['pair_token']}")
        assert reused.status_code == 410 and reused.json()["code"] == "PAIRING_TOKEN_INVALID"


def test_memory_store_still_forgets_on_restart() -> None:
    """테스트·개발용 메모리 저장소는 지금처럼 켤 때마다 비어 있다."""
    with make_client() as client:
        sid = start(client, mode="demo", exam_mode="pc_side_camera")["id"]
        pairing = client.post(f"/api/sessions/{sid}/pairing").json()
        token = client.post(f"/api/pair/{pairing['pair_token']}").json()["upload_token"]
    with make_client() as client:
        gone = side_frame(client, sid, token, 1_000)
        assert gone.status_code == 401 and gone.json()["code"] == "UPLOAD_UNAUTHORIZED"
