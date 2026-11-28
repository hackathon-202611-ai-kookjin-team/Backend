"""과제 흐름 E2E: 과제 만들기 → goal 초안 → 학생 제출(시연 과제·파일·사진) → 쪽 그림 →
응시 → 반 전체 이해도 지도, 그리고 시연 시드의 모양."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.application.use_cases.seed_demo import DEFAULT_CLASSES, LEGACY_RELAYED_TAG, NURSING_PAST
from app.domain.session import DemoScenario
from app.infrastructure.sources.samples import SAMPLE_DATA_DIR
from tests.api.test_flow import answer, make_client, start
from tests.infrastructure.pages_fixture import handwriting_png, report_pdf

NURSING_READY = (SAMPLE_DATA_DIR / "nursing_care" / "demo.json").is_file()
# 시드가 낭독 대본(relayed)으로 돌리는 학생. 이름이 아니라 시드 정의의 시나리오로 정해진다(#17).
RELAYED_STUDENTS = {
    s.name for c in DEFAULT_CLASSES for s in c.students if s.scenario is DemoScenario.RELAYED
}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def create(client: TestClient, **extra: Any) -> dict[str, Any]:
    body = {
        "course": "성인간호학실습",
        "title": "폐렴 환자 간호과정 보고서",
        "instructions": "간호진단의 우선순위를 정하고 그 근거를 제시하시오.",
        "goals": ["진단의 우선순위를 설명할 수 있다", "중재의 기전을 설명할 수 있다"],
        "mode": "demo",
    } | extra
    response = client.post("/api/assignments", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def finish(client: TestClient, session: dict[str, Any]) -> None:
    for q in session["questions"]:
        turn = q["turns"][0]["id"]
        while turn:
            r = answer(
                client, session["id"], q["id"], turn, text="음, 객담 때문에 산소가 떨어져서요."
            )
            assert r.status_code == 200, r.text
            turn = (r.json()["next_turn"] or {}).get("id")
    assert client.post(f"/api/sessions/{session['id']}/complete").status_code == 200


def test_create_list_get_and_validation(client: TestClient) -> None:
    created = create(client, exam_mode="pc_side_camera")
    assert created["join_path"] == f"/a/{created['id']}"
    assert {"pdf", "hwp", "hwpx", "docx", "pptx", "image", "github"} == set(created["accepts"])
    assert created["stats"] == {
        "students": 0,
        "completed": 0,
        "reviewed": 0,
        "needs_check": 0,
        "awaiting_review": 0,
    }
    newer = create(client, title="둘째 과제")
    rows = client.get("/api/assignments").json()
    assert [r["id"] for r in rows][:2] == [newer["id"], created["id"]]  # 최신순
    assert client.get(f"/api/assignments/{created['id']}").json()["exam_mode"] == "pc_side_camera"
    missing = client.get("/api/assignments/nope")
    assert missing.status_code == 404 and missing.json()["code"] == "ASSIGNMENT_NOT_FOUND"
    no_goal = client.post("/api/assignments", json={"title": "t", "goals": []})
    assert no_goal.status_code == 422 and no_goal.json()["code"] == "INVALID_ASSIGNMENT"
    five = client.post("/api/assignments", json={"title": "t", "goals": list("abcde")})
    assert five.status_code == 422


def test_goal_drafting_endpoint(client: TestClient) -> None:
    r = client.post(
        "/api/assignments/goals",
        json={
            "instructions": "오차의 원인을 분석하고 이론값과 실험값을 비교하시오.",
            "mode": "demo",
        },
    )
    assert r.status_code == 200
    goals = r.json()["goals"]
    assert 2 <= len(goals) <= 4
    assert "오차의 원인을 분석한 과정을 자기 말로 설명할 수 있다" in goals
    blank = client.post("/api/assignments/goals", json={"instructions": "   "})
    assert blank.json()["code"] == "INVALID_ASSIGNMENT"


def test_file_and_photo_submissions_become_pages_sessions_with_page_images(
    client: TestClient,
) -> None:
    assignment = create(client)
    aid = assignment["id"]
    files = {"file": ("report.pdf", report_pdf(), "application/pdf")}
    r = client.post(
        f"/api/assignments/{aid}/submissions", data={"student_name": "김하늘"}, files=files
    )
    assert r.status_code == 201, r.text
    session = r.json()
    assert session["assignment_id"] == aid and session["mode"] == "demo"
    assert session["submission"]["material"] == "pages"
    for q in session["questions"]:
        assert q["anchor"]["kind"] == "region" and len(q["anchor"]["box"]) == 4
        assert q["goal_index"] in (0, 1) and q["goal"] == assignment["goals"][q["goal_index"]]
        assert q["lens"] in {"근거", "과정", "바꿔 보기", "연결", "대안"}
        assert q["tap_task"]["choice_kind"] == "region"
        assert all(c["page"] and len(c["box"]) == 4 for c in q["tap_task"]["choices"])
    body = client.get(f"/api/sessions/{session['id']}/submission").json()
    assert body["pages"] == [] and body["files"] == []
    sheet = body["sheets"][0]
    assert sheet["image_url"] == f"/api/sessions/{session['id']}/pages/1.png"
    assert {b["kind"] for b in sheet["blocks"]} >= {"table", "figure", "text"}
    image = client.get(sheet["image_url"] + "?w=360")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"
    assert "max-age" in image.headers["cache-control"]
    assert client.get(sheet["image_url"] + "?w=100").status_code == 422
    nope = client.get(f"/api/sessions/{session['id']}/pages/9.png")
    assert nope.status_code == 404 and nope.json()["code"] == "PAGE_NOT_FOUND"

    photo = {"file": ("풀이.jpg", handwriting_png(), "image/jpeg")}
    r = client.post(
        f"/api/assignments/{aid}/submissions", data={"student_name": "이도윤"}, files=photo
    )
    assert r.status_code == 201, r.text
    kinds = {q["anchor"]["region_kind"] for q in r.json()["questions"]}
    assert kinds == {"handwriting"}

    bad = client.post(
        f"/api/assignments/{aid}/submissions",
        data={"student_name": "a", "sample_id": "word-count"},
        files=files,
    )
    assert bad.json()["code"] == "INVALID_SOURCE"  # 둘 이상 보내면 안 된다


def test_class_map_counts_and_professor_override(client: TestClient) -> None:
    assignment = create(client)
    aid = assignment["id"]
    sessions = []
    for name in ("김하늘", "이도윤", "박지우"):
        r = client.post(
            f"/api/assignments/{aid}/submissions",
            data={"student_name": name},
            files={"file": ("r.pdf", report_pdf(), "application/pdf")},
        )
        sessions.append(r.json())
    finish(client, sessions[0])
    finish(client, sessions[1])
    first_q = sessions[0]["questions"][0]
    client.put(
        f"/api/sessions/{sessions[0]['id']}/questions/{first_q['id']}/judgment",
        json={"verdict": "not_explained"},
    )
    data = client.get(f"/api/assignments/{aid}/map").json()
    assert data["assignment_id"] == aid and [g["index"] for g in data["goals"]] == [0, 1]
    total = sum(g["asked"] for g in data["goals"])
    assert total == 6  # 학생 3명 × 질문 2개(기준 수), 모두 goal이 붙는다
    assert sum(g["counts"]["pending"] for g in data["goals"]) == 2  # 응시 중인 학생
    entry = next(
        e for g in data["goals"] for e in g["entries"] if e["question_id"] == first_q["id"]
    )
    assert entry["verdict"] == "not_explained" and entry["by_professor"] is True
    assert entry["page"] >= 1 and len(entry["box"]) == 4 and entry["region_kind"]
    students = {s["session_id"]: s for s in data["students"]}
    assert students[sessions[2]["id"]]["status"] == "in_progress"
    student = students[sessions[0]["id"]]
    assert student["sheets"][0]["thumb_url"].endswith("/pages/1.png?w=360")
    assert student["sheets"][0]["aspect"] == pytest.approx(1.414, abs=0.01)
    assert {m["tone"] for m in students[sessions[2]["id"]]["marks"]} == {"pending"}
    stats = client.get(f"/api/assignments/{aid}").json()["stats"]
    assert stats == {
        "students": 3,
        "completed": 2,
        "reviewed": 1,
        "needs_check": 0,
        "awaiting_review": 0,
    }
    rows = client.get(f"/api/sessions?assignment_id={aid}").json()
    assert len(rows) == 3 and {r["assignment_id"] for r in rows} == {aid}
    assert all(q["goal_index"] is not None for q in rows[0]["questions"])
    paper = rows[0]["paper"]
    assert paper["material"] == "pages" and paper["sheets"]
    assert all(m["page"] >= 0 and len(m["box"]) == 4 for m in paper["marks"])  # 0부터
    report = client.get(f"/api/sessions/{sessions[0]['id']}/report").json()
    assert report["assignment_id"] == aid
    assert report["items"][0]["goal"] == assignment["goals"][report["items"][0]["goal_index"]]
    assert len(client.get("/api/sessions").json()) == 3  # 필터 없이 전체


@pytest.mark.skipif(not NURSING_READY, reason="간호 시연 과제가 아직 없다")
def test_sample_submission_uses_the_demo_script(client: TestClient) -> None:
    samples = {s["id"]: s for s in client.get("/api/samples").json()}
    template = samples["nursing-care"]["assignment"]
    assignment = create(client, goals=template["goals"], sample_id="nursing-care")
    r = client.post(
        f"/api/assignments/{assignment['id']}/submissions",
        data={"student_name": "홍길동", "sample_id": "nursing-care", "scenario": "relayed"},
    )
    assert r.status_code == 201, r.text
    session = r.json()
    assert session["scenario"] == "relayed"
    assert [q["goal_index"] for q in session["questions"]] == [0, 1, 2]
    q1 = session["questions"][0]
    assert q1["anchor"]["page"] == 2 and q1["anchor"]["region_kind"] == "table"
    assert {c["page"] for c in q1["tap_task"]["choices"]} >= {1, 2}  # 다른 쪽의 정답도 보기에


@pytest.mark.skipif(not NURSING_READY, reason="시연 과제가 아직 없다")
def test_reseeding_replaces_demo_data_and_keeps_hand_made_work(client: TestClient) -> None:
    mine = create(client, title="교수가 직접 만든 과제")
    live = start(client, student_name="직접 응시한 학생")
    first = client.post("/api/demo/seed").json()
    second = client.post("/api/demo/seed", params={"reset": "true"}).json()
    assert second["created"] is True
    listed = client.get("/api/assignments").json()
    seeded = [a for a in listed if a["id"] != mine["id"]]
    assert len(seeded) == len(first["assignments"]) == len(second["assignments"])
    assert {a["id"] for a in seeded} == {a["id"] for a in second["assignments"]}
    assert not {a["id"] for a in first["assignments"]} & {a["id"] for a in seeded}
    assert len({(a["course"], a["title"]) for a in seeded}) == len(seeded)  # 같은 과제가 두 번 없다
    assert mine["id"] in {a["id"] for a in listed}
    sessions = {x["id"] for x in client.get("/api/sessions").json()}
    assert live["id"] in sessions
    assert not {x["id"] for x in first["sessions"]} & sessions
    assert {x["id"] for x in second["sessions"]} <= sessions
    assert client.get(f"/api/assignments/{first['assignments'][0]['id']}").status_code == 404


@pytest.mark.skipif(not NURSING_READY, reason="시연 과제가 아직 없다")
def test_seeding_again_keeps_the_same_ids_so_shared_links_stay_alive(client: TestClient) -> None:
    created = client.post("/api/demo/seed")
    assert created.status_code == 201 and created.json()["created"] is True
    first = created.json()
    nursing = next(a for a in first["assignments"] if a["sample_id"] == "nursing-care")
    # 수업 중: 학생 하나가 QR로 들어와 응시를 시작했다
    joined = client.post(
        f"/api/assignments/{nursing['id']}/submissions",
        data={"student_name": "수업 중 들어온 학생", "sample_id": "nursing-care"},
    ).json()
    again = client.post("/api/demo/seed")  # 누가 "시연 데이터 불러오기"를 또 눌렀다
    assert again.status_code == 200 and again.json()["created"] is False
    second = again.json()
    assert [a["id"] for a in second["assignments"]] == [a["id"] for a in first["assignments"]]
    kept = [x["id"] for x in second["sessions"]]
    assert joined["id"] in kept  # 들어온 학생의 응시도 살아 있다
    # 시드가 만든 학생들은 같은 id, 같은 순서(과제 순서 → 학생 순서)
    assert [i for i in kept if i != joined["id"]] == [x["id"] for x in first["sessions"]]
    assert client.get(f"/api/assignments/{nursing['id']}").status_code == 200
    assert client.get(f"/api/sessions/{joined['id']}").json()["status"] == "awaiting_review"
    listed = client.get("/api/assignments").json()
    assert len(listed) == len(first["assignments"])  # 과제가 두 벌이 되지 않는다


def test_profile_starts_empty_gets_demo_defaults_and_can_be_edited(client: TestClient) -> None:
    empty = client.get("/api/profile").json()
    assert empty == {"school": "", "department": "", "professor_name": "", "semester": ""}
    client.post("/api/demo/seed")
    demo = client.get("/api/profile").json()
    assert demo["school"] == "한빛대학교" and demo["professor_name"] == "김지원 교수"
    assert demo["semester"] == "2026학년도 2학기"
    body = {
        "school": " 새빛대학교 ",
        "department": "화학과",
        "professor_name": "이수안 교수",
        "semester": "2027학년도 1학기",
    }
    saved = client.put("/api/profile", json=body).json()
    assert saved["school"] == "새빛대학교"
    client.post("/api/demo/seed")  # 손으로 고친 프로필은 시드가 덮어쓰지 않는다
    assert client.get("/api/profile").json() == saved
    too_long = client.put("/api/profile", json=body | {"school": "가" * 61})
    assert too_long.status_code == 422


def test_demo_seed_builds_assignments_with_a_telling_class_map(client: TestClient) -> None:
    body = client.post("/api/demo/seed").json()
    by_sample = {a["sample_id"]: a for a in body["assignments"]}
    assert by_sample["word-count"]["stats"]["students"] == 4
    nursing = by_sample["nursing-care"]
    assert nursing["stats"]["students"] == 29 and nursing["stats"]["completed"] == 22
    assert nursing["stats"]["awaiting_review"] == 5  # 검수 대기(교수 승인 전)
    assert nursing["stats"]["reviewed"] >= 2 and 2 <= nursing["stats"]["needs_check"] <= 3
    for sample_id, size in (("chem-lab", 8), ("biz-case", 6), ("calc-handwriting", 6)):
        if sample_id in by_sample:
            assert by_sample[sample_id]["stats"]["students"] == size
    assert len(body["sessions"]) == sum(a["stats"]["students"] for a in body["assignments"])
    goals = client.get(f"/api/assignments/{nursing['id']}/map").json()["goals"]
    c0, c1 = goals[0]["counts"], goals[1]["counts"]
    assert c0["understood"] > (c0["partial"] + c0["not_explained"])  # goal 0: 대부분 이해함
    answered1 = c1["understood"] + c1["partial"] + c1["not_explained"]
    assert c1["partial"] + c1["not_explained"] > answered1 / 2  # goal 1: 절반 넘게 못 함
    assert {e["by_professor"] for g in goals for e in g["entries"]} == {True, False}
    assert any(g["counts"]["pending"] for g in goals)
    names = [s["student_name"] for s in body["sessions"]]
    assert "최도윤" in names and "박서윤" in names
    # 이름이 결론을 먼저 말하지 않는다(원칙 2, #17): 어떤 대본으로 답했는지는 신호로만 드러난다
    assert not any("시연" in name or "낭독" in name for name in names)
    # 잘 답한 학생은 깨끗하고, 낭독 시연 학생만 대면 확인 권장으로 나온다
    flagged = {s["student_name"] for s in body["sessions"] if s["needs_check"]}
    assert flagged and flagged <= RELAYED_STUDENTS
    for row in body["sessions"]:
        if row["status"] != "completed" or row["student_name"] in flagged:
            continue
        report = client.get(f"/api/sessions/{row['id']}/report").json()
        signals = [s["code"] for item in report["items"] for s in item["signals"]]
        assert signals == [], (row["student_name"], signals)
    relayed = next(
        s
        for s in body["sessions"]
        if s["student_name"] == "최도윤" and s["assignment_id"] == nursing["id"]
    )
    report = client.get(f"/api/sessions/{relayed['id']}/report").json()
    seen = {s["code"] for item in report["items"] for s in item["signals"]}
    assert {"written_style", "question_echo", "second_device", "tap_miss"} <= seen


def test_file_store_keeps_an_exam_and_its_answers_across_a_restart(tmp_path: Any) -> None:
    """서버를 다시 켜도(같은 폴더를 읽는 새 앱) 응시와 답이 남아 이어서 답할 수 있다."""
    options = {"store": "file", "data_dir": str(tmp_path)}
    with make_client(**options) as first:
        assignment = create(first)
        session = first.post(
            f"/api/assignments/{assignment['id']}/submissions",
            data={"student_name": "재시작 학생", "sample_id": "word-count"},
        ).json()
        q = session["questions"][0]
        r = answer(first, session["id"], q["id"], q["turns"][0]["id"], text="객담 때문이에요.")
        assert r.status_code == 200, r.text
        next_turn = r.json()["next_turn"]
        first.put("/api/profile", json={"school": "새빛대학교"})
    with make_client(**options) as second:  # 재시작
        again = second.get(f"/api/sessions/{session['id']}").json()
        assert again["student_name"] == "재시작 학생"
        turns = again["questions"][0]["turns"]
        assert turns[0]["transcript"] == "객담 때문이에요."
        assert second.get(f"/api/assignments/{assignment['id']}").status_code == 200
        assert second.get("/api/profile").json()["school"] == "새빛대학교"
        if next_turn:
            r = answer(
                second, session["id"], q["id"], next_turn["id"], text="그래서 산소가 떨어져요."
            )
            assert r.status_code == 200, r.text


def test_file_store_reseed_after_restart_still_replaces_demo_data(tmp_path: Any) -> None:
    options = {"store": "file", "data_dir": str(tmp_path)}
    with make_client(**options) as first:
        seeded = first.post("/api/demo/seed").json()
    with make_client(**options) as second:
        kept = second.post("/api/demo/seed")  # 다시 켠 뒤에도 그대로 둔다
        assert kept.status_code == 200
        assert [a["id"] for a in kept.json()["assignments"]] == [
            a["id"] for a in seeded["assignments"]
        ]
        assert [x["id"] for x in kept.json()["sessions"]] == [x["id"] for x in seeded["sessions"]]
        replaced = second.post("/api/demo/seed", params={"reset": "true"})
        assert replaced.status_code == 201
        listed = second.get("/api/assignments").json()
        assert len({(a["course"], a["title"]) for a in listed}) == len(listed)
        assert not {a["id"] for a in listed} & {a["id"] for a in seeded["assignments"]}


def test_restart_strips_the_legacy_tag_only_from_seeded_sessions(tmp_path: Any) -> None:
    """예전 시드가 이름에 붙인 "(시연-낭독)"은 서버를 켤 때 시드 응시에서만 떨어진다(#17).

    다시 채우지(`reset`) 않으므로 id·시나리오·답 처리 방식·신호·판정은 그대로고, 사람이 그 이름을 직접 적어
    같은 시드 과제에 낸 응시는 그 이름 그대로 남는다.
    """
    tagged = {"이서연", "최도윤", "오세린", "차윤서", "길태오"}  # 예전 시드가 꼬리표를 붙이던 이름
    legacy = tuple(
        replace(
            c,
            students=tuple(
                replace(s, name=s.name + LEGACY_RELAYED_TAG) if s.name in tagged else s
                for s in c.students
            ),
        )
        for c in DEFAULT_CLASSES
    )
    options = {"store": "file", "data_dir": str(tmp_path)}
    with make_client(**options) as first:
        container = first.app.state.container  # type: ignore[attr-defined]
        seeded = asyncio.run(container.seed_demo.execute(legacy)).sessions
        old = {s.id: s.student_name for s in seeded if s.student_name.endswith(LEGACY_RELAYED_TAG)}
        assert len(old) == 5
        code = next(a for a in seeded if a.student_name == "이서연" + LEGACY_RELAYED_TAG)
        human = first.post(
            f"/api/assignments/{code.assignment_id}/submissions",
            data={"student_name": "이서연 (시연-낭독)", "sample_id": "word-count"},
        ).json()
        assert human["scenario"] == "relayed"  # 이름으로 relayed를 고르는 API 규칙은 그대로다
        before = {sid: first.get(f"/api/sessions/{sid}/report").json() for sid in old}
        detail = {sid: first.get(f"/api/sessions/{sid}").json() for sid in old}
    with make_client(**options) as second:
        rows = {r["id"]: r for r in second.get("/api/sessions").json()}
        for sid, name in old.items():
            clean = name.removesuffix(LEGACY_RELAYED_TAG)
            assert rows[sid]["student_name"] == clean
            assert rows[sid]["needs_check"] is True and rows[sid]["answers"] == "scripted"
            after = second.get(f"/api/sessions/{sid}/report").json()
            assert after.pop("student_name") == clean
            before[sid].pop("student_name")
            assert after == before[sid]  # 신호·판정·근거는 그대로
            again = second.get(f"/api/sessions/{sid}").json()
            assert (again["scenario"], again["answers"]) == ("relayed", "scripted")
            assert (detail[sid]["scenario"], detail[sid]["answers"]) == ("relayed", "scripted")
        assert rows[human["id"]]["student_name"] == "이서연 (시연-낭독)"  # 사람이 낸 응시
        kept = second.post("/api/demo/seed")  # 다시 불러와도 그대로(id 같음), 이름도 깨끗하다
        assert kept.status_code == 200
        kept_names = {s["id"]: s["student_name"] for s in kept.json()["sessions"]}
        assert all(
            kept_names[sid] == name.removesuffix(LEGACY_RELAYED_TAG) for sid, name in old.items()
        )
        container = second.app.state.container  # type: ignore[attr-defined]
        assert container.seed_demo.strip_legacy_name_tags() == 0  # 다시 돌면 아무것도 안 한다


def test_student_requests_never_copy_the_whole_session_store(client: TestClient) -> None:
    """세션 응답마다 저장소 전체(모든 학생의 제출물)를 복사하던 길을 다시 타지 않는다."""
    assignment = create(client)
    session = client.post(
        f"/api/assignments/{assignment['id']}/submissions",
        data={"student_name": "김하늘", "sample_id": "word-count"},
    ).json()
    repository = client.app.state.container.start_session._repository  # type: ignore[attr-defined]

    def forbidden(*_: Any) -> None:
        raise AssertionError("학생 요청이 세션 목록을 통째로 읽었다")

    repository.list_all = forbidden
    repository.list_for_assignment = forbidden
    again = client.get(f"/api/sessions/{session['id']}")
    assert again.status_code == 200 and again.json()["questions"][0]["goal"]
    q = session["questions"][0]
    r = answer(client, session["id"], q["id"], q["turns"][0]["id"], text="정규화해서 세요.")
    assert r.status_code == 200, r.text
    assert client.get(f"/api/sessions/{session['id']}/submission").status_code == 200
    more = client.post(
        f"/api/assignments/{assignment['id']}/submissions",
        data={"student_name": "둘째 학생", "sample_id": "word-count"},
    )
    assert more.status_code == 201


def test_per_assignment_lists_only_copy_that_assignments_sessions(client: TestClient) -> None:
    first, second = create(client, title="하나"), create(client, title="둘")
    for a, name in ((first, "가"), (first, "나"), (second, "다")):
        client.post(
            f"/api/assignments/{a['id']}/submissions",
            data={"student_name": name, "sample_id": "word-count"},
        )
    repository = client.app.state.container.start_session._repository  # type: ignore[attr-defined]
    mine = repository.list_for_assignment(first["id"])
    assert sorted(s.student_name for s in mine) == ["가", "나"]
    mine[0].student_name = "바꿔도"  # 복사본이라 저장소는 그대로다
    assert "바꿔도" not in {s.student_name for s in repository.list_for_assignment(first["id"])}
    repository.list_all = lambda: (_ for _ in ()).throw(AssertionError("전체를 읽었다"))
    assert client.get(f"/api/assignments/{first['id']}").json()["stats"]["students"] == 2
    assert len(client.get("/api/sessions", params={"assignment_id": first["id"]}).json()) == 2
    assert client.get(f"/api/assignments/{first['id']}/map").status_code == 200
    assert client.get(f"/api/assignments/{first['id']}/review").status_code == 200


def test_false_positive_rate_of_the_check_recommendation_on_the_seeded_class(
    client: TestClient,
) -> None:
    """오탐률을 숫자로 본다(#3): 정직하게 답한 학생이 '대면 확인 권장'이 되는 비율은 0이어야 하고,
    낭독 시연 학생은 모두 잡혀야 한다. 기준값(본 답변 60%, 꼬리 답변의 얼버무림)을 바꿀 때의 근거다."""
    body = client.post("/api/demo/seed").json()
    sessions = [s for s in body["sessions"] if s["status"] == "completed"]
    # 지난 과제(같은 수업의 1·2차)에서는 그 주에 낭독 대본으로 돌린 학생만 낭독이다
    titles = {a["id"]: a["title"] for a in body["assignments"]}
    past = {r.title: set(r.relayed) for r in NURSING_PAST}

    def read_aloud(session: dict[str, Any]) -> bool:
        title = titles[session["assignment_id"]]
        names = past.get(title, RELAYED_STUDENTS)
        return session["student_name"] in names

    relayed = [s for s in sessions if read_aloud(s)]
    honest = [s for s in sessions if s not in relayed]
    assert len(honest) >= 30 and len(relayed) >= 5

    def codes(session: dict[str, Any]) -> list[str]:
        report = client.get(f"/api/sessions/{session['id']}/report").json()
        return [sig["code"] for item in report["items"] for sig in item["signals"]]

    false_positives = sum(1 for s in honest if s["needs_check"])
    with_follow_up_drop = sum(1 for s in honest if "followup_drop" in codes(s))
    assert false_positives / len(honest) == 0.0
    assert with_follow_up_drop / len(honest) == 0.0  # 꼬리 답이 구체적이면 붙지 않는다
    assert sum(1 for s in relayed if s["needs_check"]) / len(relayed) == 1.0
    assert all("followup_drop" in codes(s) for s in relayed)  # 낭독은 여전히 잡힌다


# ── 채점 핵심: 배점·채점 설정·판정 세부 조정 ─────────────────────────────


def test_assignment_carries_weights_and_grading(client: TestClient) -> None:
    created = create(client)
    assert [c["weight"] for c in created["criteria"]] == [50, 50]
    assert created["grading"] == {
        "partial_percent": 50,
        "cuts": {"A": 80, "B": 50},
        "max_score": 100,
    }
    weighted = create(
        client, criteria=[{"title": "가", "weight": 60}, {"title": "나", "weight": 30}]
    )
    assert [c["weight"] for c in weighted["criteria"]] == [60, 30]
    assert weighted["grading"]["max_score"] == 90
    mixed = client.post(
        "/api/assignments",
        json={"title": "t", "criteria": [{"title": "가", "weight": 60}, {"title": "나"}]},
    )
    assert mixed.status_code == 422 and mixed.json()["code"] == "INVALID_ASSIGNMENT"
    assert mixed.json()["message"] == "배점은 모든 기준에 적거나 모두 비워 주세요."
    zero = client.post(
        "/api/assignments", json={"title": "t", "criteria": [{"title": "가", "weight": 0}]}
    )
    assert zero.status_code == 422 and zero.json()["code"] == "INVALID_ASSIGNMENT"
    big = client.post(
        "/api/assignments", json={"title": "t", "criteria": [{"title": "가", "weight": 101}]}
    )
    assert big.status_code == 422 and big.json()["code"] == "INVALID_ASSIGNMENT"

    aid = weighted["id"]
    body = {"title": "고침", "criteria": [{"title": "가"}, {"title": "나"}, {"title": "다"}]}
    updated = client.put(f"/api/assignments/{aid}", json=body)
    assert updated.status_code == 200, updated.text
    assert [c["weight"] for c in updated.json()["criteria"]] == [34, 33, 33]

    draft = client.post(
        "/api/assignments/rubric-draft",
        json={"instructions": "간호진단의 우선순위를 정하고 그 근거를 제시하시오.", "mode": "demo"},
    )
    assert draft.status_code == 200, draft.text
    weights = [c["weight"] for c in draft.json()["criteria"]]
    assert sum(weights) == 100 and max(weights) - min(weights) <= 1


def test_update_grading(client: TestClient) -> None:
    aid = create(client)["id"]
    r = client.put(f"/api/assignments/{aid}/grading", json={"partial_percent": 60})
    assert r.status_code == 200, r.text
    assert r.json()["grading"] == {
        "partial_percent": 60,
        "cuts": {"A": 80, "B": 50},
        "max_score": 100,
    }
    r = client.put(f"/api/assignments/{aid}/grading", json={"cuts": {"A": 90}})
    assert r.json()["grading"]["cuts"] == {"A": 90, "B": 50}
    assert r.json()["grading"]["partial_percent"] == 60
    for bad in (
        {"partial_percent": 0},
        {"partial_percent": 100},
        {"cuts": {"A": 40, "B": 50}},
        {"cuts": {"B": 0}},
    ):
        r = client.put(f"/api/assignments/{aid}/grading", json=bad)
        assert r.status_code == 422 and r.json()["code"] == "INVALID_ASSIGNMENT", bad
    assert client.get(f"/api/assignments/{aid}").json()["grading"]["cuts"] == {"A": 90, "B": 50}
    # 과제를 고쳐도 채점 설정은 그대로
    client.put(f"/api/assignments/{aid}", json={"title": "고침", "criteria": [{"title": "가"}]})
    assert client.get(f"/api/assignments/{aid}").json()["grading"]["partial_percent"] == 60
    missing = client.put("/api/assignments/nope/grading", json={})
    assert missing.status_code == 404 and missing.json()["code"] == "ASSIGNMENT_NOT_FOUND"


def test_judgment_adjust_and_comment(client: TestClient) -> None:
    aid = create(client, criteria=[{"title": "가", "weight": 70}, {"title": "나", "weight": 30}])[
        "id"
    ]
    r = client.post(
        f"/api/assignments/{aid}/submissions",
        data={"student_name": "김하늘"},
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
    )
    session = r.json()
    finish(client, session)
    sid, qid = session["id"], session["questions"][0]["id"]
    url = f"/api/sessions/{sid}/questions/{qid}/judgment"

    r = client.put(
        url,
        json={"verdict": "partial", "adjust": 1, "comment": " 가래가 묽어지는 데까지는 좋았어요. "},
    )
    assert r.status_code == 200, r.text
    assert r.json() | {"reviewed_count": 1} == {
        "question_id": qid,
        "professor_verdict": "partial",
        "professor_verdict_label_ko": "부분 이해",
        "professor_adjust": 1,
        "professor_comment": "가래가 묽어지는 데까지는 좋았어요.",
        "reviewed_count": 1,
    }
    r = client.put(url, json={"verdict": "partial"})  # 예전 본문: 같은 판정이면 조정·한마디 그대로
    assert r.json()["professor_adjust"] == 1
    assert r.json()["professor_comment"] == "가래가 묽어지는 데까지는 좋았어요."

    report = client.get(f"/api/sessions/{sid}/report").json()
    item = next(i for i in report["items"] if i["question_id"] == qid)
    assert item["professor_adjust"] == 1
    assert item["professor_comment"] == "가래가 묽어지는 데까지는 좋았어요."
    assert [i["criterion"]["weight"] for i in report["items"]] == [70, 30]
    listed = next(
        x for x in client.get(f"/api/sessions?assignment_id={aid}").json() if x["id"] == sid
    )
    assert next(q for q in listed["questions"] if q["id"] == qid)["professor_adjust"] == 1

    # 배점을 고치면 리포트의 기준 배점도 따라 바뀐다
    client.put(
        f"/api/assignments/{aid}",
        json={"title": "t", "criteria": [{"title": "가"}, {"title": "나"}]},
    )
    report = client.get(f"/api/sessions/{sid}/report").json()
    assert [i["criterion"]["weight"] for i in report["items"]] == [50, 50]

    r = client.put(url, json={"verdict": "understood"})  # 판정이 바뀌면 조정은 0
    assert r.json()["professor_adjust"] == 0
    assert client.put(url, json={"verdict": "understood", "adjust": 2}).status_code == 422
    long = client.put(url, json={"verdict": "understood", "comment": "가" * 301})
    assert long.status_code == 422 and long.json()["code"] == "VALIDATION_ERROR"
    r = client.put(url, json={"verdict": None})
    assert (r.json()["professor_adjust"], r.json()["professor_comment"]) == (0, "")
