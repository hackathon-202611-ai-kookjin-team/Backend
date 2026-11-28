"""원칙 6: 학생에게 위치 번호(쪽·문단·슬라이드·줄 번호)로 말하지 않는다.
학생 화면에 나가는 모든 이름표·문장을 시연 과제마다 훑는다. 교수 화면은 쪽 정보를 그대로 가진다."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.domain.submission import has_position_number, student_label
from tests.api.test_flow import answer, make_client
from tests.infrastructure.pages_fixture import handwriting_png, report_pdf

SAMPLES = ["nursing-care", "chem-lab", "biz-case", "calc-handwriting", "sleep-report"]
# 학생이 읽는 글이 담기는 칸. (제출물 본문 `text`·`excerpt`·`evidence`는 학생이 쓴 글이라 보지 않는다.)
SPOKEN_KEYS = {"label", "prompt", "topic", "goal", "reason"}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def spoken(payload: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in SPOKEN_KEYS and isinstance(value, str):
                yield f"{path}.{key}", value
            else:
                yield from spoken(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for i, value in enumerate(payload):
            yield from spoken(value, f"{path}[{i}]")


def student_view(client: TestClient, session: dict[str, Any]) -> list[Any]:
    """학생이 응시하며 받는 응답 전부: 세션, 제출물 본문, 턴마다의 답변 응답(꼬리질문)."""
    seen: list[Any] = [session, client.get(f"/api/sessions/{session['id']}/submission").json()]
    for q in session["questions"]:
        turn = q["turns"][0]["id"]
        while turn:
            r = answer(
                client, session["id"], q["id"], turn, text="음, 자료를 보고 그렇게 판단했어요."
            )
            assert r.status_code == 200, r.text
            seen.append(r.json())
            turn = (r.json()["next_turn"] or {}).get("id")
    seen.append(client.get(f"/api/sessions/{session['id']}").json())
    return seen


def assert_no_positions(payloads: list[Any]) -> None:
    found = [
        (where, text) for p in payloads for where, text in spoken(p) if has_position_number(text)
    ]
    assert found == []


@pytest.mark.parametrize("sample", SAMPLES)
def test_student_payload_of_every_sample_has_no_page_or_paragraph_numbers(
    client: TestClient, sample: str
) -> None:
    body = {
        "student_name": "홍길동",
        "mode": "demo",
        "source": {"kind": "sample", "sample_id": sample},
    }
    r = client.post("/api/sessions", json=body)
    if r.status_code == 404:
        pytest.skip(f"{sample} 시연 과제가 아직 없다")
    assert r.status_code == 201, r.text
    session = r.json()
    payloads = student_view(client, session)
    assert_no_positions(payloads)
    labels = [q["anchor"]["label"] for q in session["questions"]]
    assert all(label.strip() for label in labels)  # 이름표가 비지는 않는다


@pytest.mark.parametrize(
    ("filename", "content", "kind"),
    [("report.pdf", report_pdf(), "application/pdf"), ("풀이.png", handwriting_png(), "image/png")],
)
def test_student_payload_of_an_uploaded_file_has_no_position_numbers(
    client: TestClient, filename: str, content: bytes, kind: str
) -> None:
    r = client.post(
        "/api/sessions",
        data={"student_name": "홍길동", "mode": "demo"},
        files={"file": (filename, content, kind)},
    )
    assert r.status_code == 201, r.text
    assert_no_positions(student_view(client, r.json()))


def test_professor_still_sees_where_on_the_paper_it_was(client: TestClient) -> None:
    body = {"student_name": "홍길동", "mode": "demo",
            "source": {"kind": "sample", "sample_id": "nursing-care"}}  # fmt: skip
    r = client.post("/api/sessions", json=body)
    if r.status_code == 404:
        pytest.skip("간호 시연 과제가 아직 없다")
    session = r.json()
    student_labels = [q["anchor"]["label"] for q in session["questions"]]
    assert "표 3 · 간호진단 우선순위" in student_labels  # 그것의 이름만
    student_view(client, session)
    assert client.post(f"/api/sessions/{session['id']}/complete").status_code == 200
    report = client.get(f"/api/sessions/{session['id']}/report").json()
    assert "2쪽 표 3 · 간호진단 우선순위" in [i["anchor"]["label"] for i in report["items"]]
    assert report["submission"]["source_label"] == "폐렴 환자 간호과정 보고서"  # 내부 id가 아니다
    row = next(x for x in client.get("/api/sessions").json() if x["id"] == session["id"])
    assert any(has_position_number(q["anchor_label"]) for q in row["questions"])
    sheets = client.get(f"/api/sessions/{session['id']}/submission").json()["sheets"]
    assert any(
        has_position_number(b["label"]) for s in sheets for b in s["blocks"]
    )  # 끝난 뒤(교수)


def test_code_keeps_its_line_numbers(client: TestClient) -> None:
    body = {"student_name": "홍길동", "mode": "demo",
            "source": {"kind": "sample", "sample_id": "word-count"}}  # fmt: skip
    session = client.post("/api/sessions", json=body).json()
    assert all("행" in q["anchor"]["label"] for q in session["questions"])
    assert all("행" in c["label"] for q in session["questions"] for c in q["tap_task"]["choices"])
    assert session["submission"]["source_label"] == session["submission"]["title"]


def test_student_label_rules() -> None:
    cases = {
        ("2쪽 표 3 · 간호진단 우선순위", ""): "표 3 · 간호진단 우선순위",
        ("1쪽 첫째 문단 · 대상자 소개", ""): "대상자 소개",
        ("2쪽 셋째 문단", ""): "문단",
        ("3번 슬라이드 · 5 Forces 표", ""): "5 Forces 표",
        ("3번 슬라이드 첫째 문단", ""): "문단",
        ("풀이 2번째 줄", ""): "풀이 줄",
        ("2쪽 풀이 1번째 줄", ""): "풀이 줄",
        ("2쪽 3문단", ""): "문단",
        ("1쪽 표 1", "Table 1. vital signs"): "표 1",  # 학생이 직접 붙인 번호는 남긴다
        ("1쪽 표 1", "진단 | 근거"): "표",  # 서버가 센 번호는 종이에 없다
        ("그래프 스케치", ""): "그래프 스케치",
        ("19행", ""): "19행",
    }
    for (label, text), expected in cases.items():
        assert student_label(label, text) == expected, label
        assert not has_position_number(student_label(label, text))
