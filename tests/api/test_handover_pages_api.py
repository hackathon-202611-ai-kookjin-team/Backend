"""넘겨줘 문서 쪽 그림 경로(실제 시연 데이터로 시드): 토큰, PNG, 크기 조절, 없는 쪽, 승인 전 후임자."""

from __future__ import annotations

import io
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.container import build_handover
from app.main import create_app
from tests.handover_fixture import HandoverClock

Q9_EXCERPT = "접수 후 3일 이내 소관 부서로 이관한다."


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    settings = Settings(
        ai_mode="fake",  # type: ignore[arg-type]
        anthropic_api_key=None,
        openai_api_key=None,
        log_level="WARNING",
        usage_ledger_path="",
        store="memory",
    )
    app = create_app(settings)
    app.state.container.handover = build_handover(HandoverClock())  # 실제 demo.json·시연 PDF
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="module")
def seeded(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/demo/handover-seed")
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def page_url(handover: dict[str, Any], doc_index: int, page: int) -> str:
    doc = handover["documents"][doc_index]
    return f"/api/handovers/{handover['id']}/documents/{doc['id']}/pages/{page}.png"


def code(response: Any) -> str:
    value: str = response.json()["code"]
    return value


def test_seed_documents_are_converted(seeded: dict[str, Any]) -> None:
    docs = {d["name"]: (d["status"], d["pages"]) for d in seeded["documents"]}
    assert docs == {"업무분장표.hwp": ("ready", 1), "위반건축물_처리지침.pdf": ("ready", 3)}


def test_seeded_anchors_carry_boxes(client: TestClient, seeded: dict[str, Any]) -> None:
    service = client.app.state.container.handover  # type: ignore[attr-defined]
    handover = service.owner(seeded["id"], seeded["owner_token"])
    q9 = next(q for q in handover.questions if q.anchor and q.anchor.excerpt == Q9_EXCERPT)
    assert q9.anchor.page == 1 and q9.anchor.box is not None and q9.anchor.block is not None
    assert q9.anchor.label == "위반건축물_처리지침 1쪽"
    boxed = [q for q in handover.questions if q.anchor is not None]
    assert boxed and all(q.anchor.box is not None for q in boxed)  # 시연 인용은 모두 문서에 있다
    today = client.get(
        f"/api/handovers/{seeded['id']}/today", headers={"X-Handover-Token": seeded["owner_token"]}
    ).json()
    anchors = [q["anchor"] for q in today["questions"] if q["anchor"]]
    assert anchors and all(
        len(a["box"]) == 4 and a["region_kind"] == "text" and a["block"] >= 1 for a in anchors
    )


def test_page_image_route(client: TestClient, seeded: dict[str, Any]) -> None:
    url = page_url(seeded, 1, 1)
    owner = {"X-Handover-Token": seeded["owner_token"]}

    missing = client.get(url)
    assert missing.status_code == 401 and code(missing) == "HANDOVER_UNAUTHORIZED"

    image = client.get(url, headers=owner)
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert image.content.startswith(b"\x89PNG")
    assert "immutable" in image.headers["cache-control"]

    thumb = client.get(f"{url}?w=360&token={seeded['owner_token']}")  # <img>용 ?token=
    assert thumb.status_code == 200
    with Image.open(io.BytesIO(thumb.content)) as opened:
        assert opened.width == 360

    no_page = client.get(page_url(seeded, 1, 4), headers=owner)
    assert no_page.status_code == 404 and code(no_page) == "PAGE_NOT_FOUND"
    no_doc = client.get(f"/api/handovers/{seeded['id']}/documents/d99/pages/1.png", headers=owner)
    assert no_doc.status_code == 404 and code(no_doc) == "PAGE_NOT_FOUND"
    assert client.get(f"{url}?w=100", headers=owner).status_code == 422


def test_successor_sees_pages_only_after_approval(
    client: TestClient, seeded: dict[str, Any]
) -> None:
    url = page_url(seeded, 0, 1)
    successor = {"X-Handover-Token": seeded["successor_token"]}
    before = client.get(url, headers=successor)
    assert before.status_code == 409 and code(before) == "NOT_APPROVED_YET"
    other = client.get(url, headers={"X-Handover-Token": "someone-else"})
    assert other.status_code == 403 and code(other) == "HANDOVER_FORBIDDEN"

    approved = client.post(
        f"/api/handovers/{seeded['id']}/approve",
        json={"accept_gaps": True},
        headers={"X-Handover-Token": seeded["owner_token"]},
    )
    assert approved.status_code == 200, approved.text
    after = client.get(url, headers=successor)
    assert after.status_code == 200 and after.headers["content-type"] == "image/png"
