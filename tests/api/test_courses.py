"""수업 단위 보기·수업 노트 API(#26): 묶기·추이·눈여겨볼 학생·강조한 낱말 찾기·저장."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.infrastructure.sources.samples import SAMPLE_DATA_DIR
from tests.api.test_flow import answer, make_client
from tests.infrastructure.pages_fixture import report_pdf

COURSE = "간호 실습"
NURSING_READY = (SAMPLE_DATA_DIR / "nursing_care" / "demo.json").is_file()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def create(client: TestClient, course: str, title: str) -> str:
    body = {
        "course": course,
        "title": title,
        "instructions": "간호진단의 우선순위를 정하고 그 근거를 제시하시오.",
        "goals": ["진단의 우선순위를 설명할 수 있다", "중재의 기전을 설명할 수 있다"],
        "mode": "demo",
    }
    r = client.post("/api/assignments", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def submit(client: TestClient, aid: str, name: str) -> dict[str, Any]:
    r = client.post(
        f"/api/assignments/{aid}/submissions",
        data={"student_name": name},
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
    )
    assert r.status_code == 201, r.text
    return dict(r.json())


def take(client: TestClient, aid: str, name: str, text: str, verdict: str | None) -> str:
    """응시해서 끝내고, `verdict`가 있으면 모든 질문에 그 교수 판정을 넣는다."""
    session = submit(client, aid, name)
    for q in session["questions"]:
        turn = q["turns"][0]["id"]
        while turn:
            r = answer(client, session["id"], q["id"], turn, text=text)
            assert r.status_code == 200, r.text
            turn = (r.json()["next_turn"] or {}).get("id")
    assert client.post(f"/api/sessions/{session['id']}/complete").status_code == 200
    if verdict:
        for q in session["questions"]:
            r = client.put(
                f"/api/sessions/{session['id']}/questions/{q['id']}/judgment",
                json={"verdict": verdict},
            )
            assert r.status_code == 200, r.text
    return str(session["id"])


def overview(client: TestClient, course: str = COURSE) -> dict[str, Any]:
    r = client.get("/api/courses/overview", params={"course": course})
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_courses_group_by_exact_name_and_show_trends(client: TestClient) -> None:
    first = create(client, f"  {COURSE} ", "1차")  # 앞뒤 공백만 정리해 같은 수업
    second = create(client, COURSE, "2차")
    create(client, "간호실습", "띄어쓰기가 다른 수업")  # 글자가 다르면 다른 수업
    create(client, "", "수업 이름 없음")  # 빠진다
    take(client, first, "가", "SpO2가 낮아서 심장부터 봤어요.", "understood")
    take(client, first, "나", "잘 모르겠어요.", "not_explained")
    submit(client, first, "다")  # 응시 중: 점수·판정에서 빠진다
    take(client, second, "가", "잘 모르겠어요.", "not_explained")
    take(client, second, "가", "spo2 수치를 다시 봤어요.", "understood")  # 가장 최근에 끝낸 응시
    preview = client.post(
        f"/api/assignments/{second}/preview",
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
    )
    assert preview.status_code == 201, preview.text

    listed = client.get("/api/courses").json()
    assert listed == [
        {"name": "간호실습", "assignments": 1, "students": 0},  # 최근 과제가 있는 수업이 먼저
        {"name": COURSE, "assignments": 2, "students": 3},
    ]

    body = overview(client, f" {COURSE}")
    assert body["course"] == COURSE
    rows = body["assignments"]
    assert [(a["id"], a["title"], a["completed"]) for a in rows] == [
        (first, "1차", 2),
        (second, "2차", 1),
    ]
    asked = sum(rows[0]["counts"].values())
    assert rows[0]["counts"] == {
        "understood": asked // 2,
        "partial": 0,
        "not_explained": asked // 2,
    }
    assert rows[0]["mean_percent"] == 50.0 and rows[1]["mean_percent"] == 100.0
    assert body["students"] == [
        {"student_name": "가", "percents": [100.0, 100.0], "needs_check": 0},
        {"student_name": "나", "percents": [0.0, None], "needs_check": 0},
    ]
    assert body["watch"] == []
    assert body["notes"]["emphasis"] == []
    # 1차의 두 학생이 같은 기준에서 같은 개념을 설명하지 못했다(2차는 한 명뿐이라 세지 않는다)
    stuck = body["notes"]["stuck"]
    assert stuck and all(row["plan"] is None for row in stuck)
    assert all(
        row["items"] == [{"assignment_id": first, "title": "1차", "count": 2, "total": 2}]
        for row in stuck
    )
    concept = stuck[0]["concept"]
    r = client.put(
        "/api/courses/notes/stuck",
        params={"course": COURSE},
        json={"concept": concept, "plan": "done"},
    )
    assert r.status_code == 204
    planned = {row["concept"]: row["plan"] for row in overview(client)["notes"]["stuck"]}
    assert planned[concept] == "done"


def test_watch_shows_a_drop_with_the_fact(client: TestClient) -> None:
    first = create(client, COURSE, "1차")
    second = create(client, COURSE, "2차")
    take(client, first, "가", "잘 모르겠어요.", "understood")
    take(client, second, "가", "잘 모르겠어요.", "not_explained")
    assert overview(client)["watch"] == [
        {
            "student_name": "가",
            "kind": "dropped",
            "label_ko": "이번 과제에서 크게 내려갔어요",
            "percents": [100.0, 0.0],
        }
    ]


def test_emphasis_notes_count_students_who_said_the_words(client: TestClient) -> None:
    first = create(client, COURSE, "1차")
    second = create(client, COURSE, "2차")
    take(client, first, "가", "SpO2가 낮아서 심장  기능부터 봤어요.", None)
    take(client, first, "나", "물을 많이 마시게 했어요.", None)
    take(client, second, "가", "신장을 먼저 봤어요.", None)

    r = client.post(
        "/api/courses/notes/emphasis",
        params={"course": COURSE},
        json={
            "text": "수분을 늘리기 전에는 심장과 신장 기능부터 본다.",
            "keywords": ["심장 기능", "신장"],
            "source": "8주차 강의",
        },
    )
    assert r.status_code == 201, r.text
    note = r.json()
    assert note["keywords"] == ["심장 기능", "신장"] and note["source"] == "8주차 강의"
    assert [(c["assignment_id"], c["title"], c["said"], c["total"]) for c in note["checks"]] == [
        (first, "1차", 1, 2),
        (second, "2차", 1, 1),
    ]
    emphasis = overview(client)["notes"]["emphasis"]
    assert [e["id"] for e in emphasis] == [note["id"]]
    assert emphasis[0]["checks"] == note["checks"]

    url = f"/api/courses/notes/emphasis/{note['id']}"
    assert client.delete(url, params={"course": COURSE}).status_code == 204
    gone = client.delete(url, params={"course": COURSE})
    assert gone.status_code == 404 and gone.json()["code"] == "NOTE_NOT_FOUND"
    assert overview(client)["notes"]["emphasis"] == []


def test_note_validation_and_unknown_course(client: TestClient) -> None:
    create(client, COURSE, "1차")
    missing = client.get("/api/courses/overview", params={"course": "없는 수업"})
    assert missing.status_code == 404 and missing.json()["code"] == "COURSE_NOT_FOUND"
    post = client.post(
        "/api/courses/notes/emphasis",
        params={"course": "없는 수업"},
        json={"text": "가", "keywords": ["가"]},
    )
    assert post.status_code == 404 and post.json()["code"] == "COURSE_NOT_FOUND"
    for bad in (
        {"text": "", "keywords": ["가"]},
        {"text": "가" * 201, "keywords": ["가"]},
        {"text": "가", "keywords": []},
        {"text": "가", "keywords": ["가", "나", "다", "라", "마", "바"]},
        {"text": "가", "keywords": ["가" * 21]},
        {"text": "가", "keywords": ["   "]},
        {"text": "가", "keywords": ["가"], "source": "가" * 61},
    ):
        r = client.post("/api/courses/notes/emphasis", params={"course": COURSE}, json=bad)
        assert r.status_code == 422, (bad, r.text)
        assert r.json()["code"] == "VALIDATION_ERROR"
    for plan in ("next", "done", None):
        r = client.put(
            "/api/courses/notes/stuck",
            params={"course": COURSE},
            json={"concept": "수분을 늘리기 전 확인", "plan": plan},
        )
        assert r.status_code == 204, r.text
    wrong = client.put(
        "/api/courses/notes/stuck",
        params={"course": COURSE},
        json={"concept": "수분", "plan": "later"},
    )
    assert wrong.status_code == 422


def test_notes_survive_a_restart_with_the_file_store(tmp_path: Any) -> None:
    options = {"store": "file", "data_dir": str(tmp_path)}
    with make_client(**options) as first:
        create(first, COURSE, "1차")
        note = first.post(
            "/api/courses/notes/emphasis",
            params={"course": COURSE},
            json={"text": "평가 자료가 바뀌면 계획도 바뀐다.", "keywords": ["체위배액"]},
        ).json()
        r = first.put(
            "/api/courses/notes/stuck",
            params={"course": COURSE},
            json={"concept": "중재 수정", "plan": "next"},
        )
        assert r.status_code == 204
    with make_client(**options) as second:
        emphasis = overview(second)["notes"]["emphasis"]
        assert [(e["id"], e["text"], e["keywords"]) for e in emphasis] == [
            (note["id"], "평가 자료가 바뀌면 계획도 바뀐다.", ["체위배액"])
        ]
        container = second.app.state.container  # type: ignore[attr-defined]
        plans = container.courses._notes.get(COURSE).stuck_plans
        assert plans == {"중재 수정": "next"}


# ── 시연 데이터: 같은 수업의 지난 과제와 수업 노트 예시 ─────────────────────

NURSING_COURSE = "성인간호학실습 Ⅱ"


def parse(at: str) -> datetime:
    return datetime.fromisoformat(at.replace("Z", "+00:00"))


@pytest.mark.skipif(not NURSING_READY, reason="시연 과제가 아직 없다")
def test_seed_lays_three_rounds_of_the_same_course(client: TestClient) -> None:
    body = client.post("/api/demo/seed").json()
    nursing = [a for a in body["assignments"] if a["sample_id"] == "nursing-care"]
    assert [a["title"] for a in nursing] == [
        "폐렴 환자 사례 1차 — 사정과 간호진단",
        "폐렴 환자 사례 2차 — 간호계획",
        "폐렴 환자 사례 간호과정 보고서",
    ]
    first, second, current = nursing
    # 지금 과제(3차)의 학생 구성은 그대로
    assert current["stats"]["students"] == 29 and current["stats"]["completed"] == 22
    now = parse(current["created_at"])
    assert timedelta(weeks=6) - (now - parse(first["created_at"])) < timedelta(minutes=5)
    assert timedelta(weeks=3) - (now - parse(second["created_at"])) < timedelta(minutes=5)
    for past in (first, second):
        # 지금 과제에서 응시를 끝낸 학생만, 모두 끝냈고, 모든 질문에 교수 판정이 있다("판단 남음"이 없다)
        assert past["stats"]["students"] == past["stats"]["completed"] == 22
        rows = client.get("/api/sessions", params={"assignment_id": past["id"]}).json()
        assert all(r["reviewed_count"] == len(r["questions"]) == 3 for r in rows)
        opened = parse(past["created_at"])
        for row in rows:  # 그 과제를 낸 시각 근처에 응시했다
            assert timedelta(0) < parse(row["created_at"]) - opened < timedelta(days=3)
            assert parse(row["completed_at"]) > parse(row["created_at"])

    view = overview(client, NURSING_COURSE)
    assert [a["id"] for a in view["assignments"]] == [a["id"] for a in nursing]
    understood = [
        a["counts"]["understood"] / sum(a["counts"].values()) for a in view["assignments"]
    ]
    assert understood[0] < understood[1] < understood[2]
    students = {s["student_name"]: s for s in view["students"]}
    assert len(students) == 22
    falling = students["송민혁"]["percents"]
    assert falling[0] > falling[1] > falling[2]
    rising = students["윤시우"]["percents"]
    assert rising[0] < rising[1] < rising[2]
    assert students["최도윤"]["needs_check"] == 2
    watch = {w["student_name"]: w["kind"] for w in view["watch"]}
    assert watch == {"송민혁": "falling", "최도윤": "checks", "윤시우": "rising"}

    notes = view["notes"]
    assert len(notes["emphasis"]) == 3
    for note in notes["emphasis"]:
        said = [c["said"] for c in note["checks"]]
        assert [c["total"] for c in note["checks"]] == [22, 22, 22]
        assert any(said) and not all(n == 22 for n in said), note["text"]  # 일부 학생만 말했다
    plans = {row["concept"]: row["plan"] for row in notes["stuck"]}
    assert sorted(p for p in plans.values() if p) == ["done", "next"]


@pytest.mark.skipif(not NURSING_READY, reason="시연 과제가 아직 없다")
def test_reseeding_swaps_demo_notes_and_keeps_the_professors_own(client: TestClient) -> None:
    client.post("/api/demo/seed")
    mine = client.post(
        "/api/courses/notes/emphasis",
        params={"course": NURSING_COURSE},
        json={"text": "교수가 직접 남긴 노트", "keywords": ["산소"]},
    ).json()
    client.post("/api/demo/seed")  # 이미 있으면 그대로(노트도)
    kept = overview(client, NURSING_COURSE)["notes"]["emphasis"]
    assert len(kept) == 4 and kept[-1]["id"] == mine["id"]
    client.post("/api/demo/seed", params={"reset": "true"})
    again = overview(client, NURSING_COURSE)["notes"]["emphasis"]
    assert len(again) == 4  # 시드 노트가 두 벌이 되지 않는다
    assert mine["id"] in {e["id"] for e in again}
    assert len(overview(client, NURSING_COURSE)["assignments"]) == 3
