"""HWPX 내보내기 API 테스트 (GET /api/handovers/{id}/export.hwpx).

FakeHwpxExporter를 주입해 엔진 없이 테스트한다.
실제 node 엔진 테스트는 tests/infrastructure/test_handover_hwpx_engine.py 에 있다.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.container import build_handover
from app.domain.handover import ExportFailedError, ExportUnavailableError
from app.infrastructure.ai.hwpx_exporter import FakeHwpxExporter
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
    svc = build_handover(HandoverClock(), write_demo(tmp_path / "demo"))
    # FakeHwpxExporter를 명시적으로 주입
    svc._exporter = FakeHwpxExporter()
    app.state.container.handover = svc
    with TestClient(app) as c:
        yield c


def _auth(token: str) -> dict[str, str]:
    return {"X-Handover-Token": token}


def _seed(client: TestClient) -> dict[str, Any]:
    r = client.post("/api/demo/handover-seed")
    assert r.status_code == 201, r.text
    return r.json()


def test_owner_can_export_before_approval(client: TestClient) -> None:
    """전임자 토큰 → 200, Content-Type: application/hwp+zip, Content-Disposition 있음."""
    data = _seed(client)
    hid = data["id"]
    owner_token = data["owner_token"]
    r = client.get(f"/api/handovers/{hid}/export.hwpx", headers=_auth(owner_token))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/hwp+zip"
    assert "Content-Disposition" in r.headers or "content-disposition" in r.headers
    cd = r.headers.get("content-disposition") or r.headers.get("Content-Disposition", "")
    assert "attachment" in cd
    assert r.content == b"FAKE_HWPX"


def test_successor_before_approval_gets_409(client: TestClient) -> None:
    """후임자 토큰 + 승인 전 → 409 NOT_APPROVED_YET."""
    data = _seed(client)
    hid = data["id"]
    succ_token = data["successor_token"]
    r = client.get(f"/api/handovers/{hid}/export.hwpx", headers=_auth(succ_token))
    assert r.status_code == 409, r.text
    assert r.headers["content-type"] == PROBLEM
    assert r.json()["code"] == "NOT_APPROVED_YET"


def test_successor_after_approval_can_export(client: TestClient) -> None:
    """후임자 토큰 + 승인 뒤 → 200."""
    data = _seed(client)
    hid = data["id"]
    owner_token = data["owner_token"]
    succ_token = data["successor_token"]
    # 전임자가 승인
    r_approve = client.post(
        f"/api/handovers/{hid}/approve",
        json={"accept_gaps": True},
        headers=_auth(owner_token),
    )
    assert r_approve.status_code == 200, r_approve.text
    # 후임자가 내려받기
    r = client.get(f"/api/handovers/{hid}/export.hwpx", headers=_auth(succ_token))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/hwp+zip"


def test_query_param_token_works(client: TestClient) -> None:
    """?token= 쿼리 파라미터로 전달해도 작동한다."""
    data = _seed(client)
    hid = data["id"]
    owner_token = data["owner_token"]
    r = client.get(f"/api/handovers/{hid}/export.hwpx?token={owner_token}")
    assert r.status_code == 200, r.text
    assert r.content == b"FAKE_HWPX"


def test_no_token_returns_401(client: TestClient) -> None:
    """토큰 없음 → 401 HANDOVER_UNAUTHORIZED."""
    data = _seed(client)
    hid = data["id"]
    r = client.get(f"/api/handovers/{hid}/export.hwpx")
    assert r.status_code == 401, r.text
    assert r.json()["code"] == "HANDOVER_UNAUTHORIZED"


def test_engine_failure_returns_503(client: TestClient) -> None:
    """엔진 실패 → 503 EXPORT_FAILED."""
    data = _seed(client)
    hid = data["id"]
    owner_token = data["owner_token"]

    failing_exporter = AsyncMock()
    failing_exporter.export_hwpx = AsyncMock(side_effect=ExportFailedError("테스트용 엔진 오류"))
    client.app.state.container.handover._exporter = failing_exporter  # type: ignore[attr-defined]

    r = client.get(f"/api/handovers/{hid}/export.hwpx", headers=_auth(owner_token))
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "EXPORT_FAILED"


def test_engine_unavailable_returns_503(client: TestClient) -> None:
    """엔진 없음 → 503 EXPORT_UNAVAILABLE."""
    data = _seed(client)
    hid = data["id"]
    owner_token = data["owner_token"]

    unavailable_exporter = AsyncMock()
    unavailable_exporter.export_hwpx = AsyncMock(
        side_effect=ExportUnavailableError("엔진 파일 없음")
    )
    client.app.state.container.handover._exporter = unavailable_exporter  # type: ignore[attr-defined]

    r = client.get(f"/api/handovers/{hid}/export.hwpx", headers=_auth(owner_token))
    assert r.status_code == 503, r.text
    assert r.json()["code"] == "EXPORT_UNAVAILABLE"
