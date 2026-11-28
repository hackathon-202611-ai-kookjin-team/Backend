"""성적표(JSON·CSV) · 과제 한눈에 · 기준별 답 · 여러 답 판단 API(§5-3)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_assignments import NURSING_READY, create
from tests.api.test_flow import answer, make_client
from tests.infrastructure.pages_fixture import report_pdf

VERDICT_RANK = {"not_explained": 0, "partial": 1, "understood": 2}
REASON_ORDER = ["signals", "rule_based", "between_levels"]


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def submit(client: TestClient, aid: str, name: str) -> dict[str, Any]:
    r = client.post(
        f"/api/assignments/{aid}/submissions",
        data={"student_name": name},
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
    )
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


def finish(client: TestClient, session: dict[str, Any], *, audio_first: bool = False) -> None:
    for i, q in enumerate(session["questions"]):
        turn = q["turns"][0]["id"]
        while turn:
            if audio_first and i == 0 and turn == q["turns"][0]["id"]:
                r = answer(client, session["id"], q["id"], turn, audio=b"\x1aE\xdf\xa3first")
                assert r.status_code == 200, r.text
                r = answer(client, session["id"], q["id"], turn, audio=b"\x1aE\xdf\xa3again")
            else:
                r = answer(
                    client, session["id"], q["id"], turn, text="객담 때문에 산소가 떨어져서요."
                )
            assert r.status_code == 200, r.text
            turn = (r.json()["next_turn"] or {}).get("id")
    assert client.post(f"/api/sessions/{session['id']}/complete").status_code == 200


def seeded_nursing(client: TestClient) -> str:
    body = client.post("/api/demo/seed").json()
    # 시드는 같은 수업의 지난 과제 두 개를 앞에 둔다(오래된 순). 지금 과제는 마지막 간호 과제다.
    nursing = [a for a in body["assignments"] if a["sample_id"] == "nursing-care"]
    return str(nursing[-1]["id"])


@pytest.mark.skipif(not NURSING_READY, reason="간호 시연 과제가 아직 없다")
def test_overview_draws_the_whole_assignment_screen_in_one_call(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = seeded_nursing(client)
    container = client.app.state.container  # type: ignore[attr-defined]
    reads: list[str] = []
    original = container.get_report.execute

    def no_reports(session_id: str) -> Any:
        reads.append(session_id)
        return original(session_id)

    monkeypatch.setattr(container.get_report, "execute", no_reports)
    r = client.get(f"/api/assignments/{aid}/overview")
    assert r.status_code == 200, r.text
    assert reads == []  # 학생 수만큼 리포트를 부르지 않는다
    data = r.json()
    assert set(data) == {"assignment_id", "counts", "grading", "attention", "criteria", "students"}
    counts = data["counts"]
    assert counts["students"] == 29 and counts["completed"] == 22
    assert counts["in_progress"] + counts["awaiting_review"] + counts["completed"] == 29
    grading = data["grading"]
    assert set(grading) == {"max_score", "partial_percent", "cuts", "summary"}
    assert grading["summary"]["count"] == 22
    assert sum(grading["summary"]["grades"].values()) == 22

    done = [s for s in data["students"] if s["status"] == "completed"]
    rest = data["students"][len(done) :]
    assert len(done) == 22 and all(s["status"] != "completed" for s in rest)
    assert [s["rank"] for s in done] == sorted(s["rank"] for s in done)
    for s in rest:
        assert s["score"] is None and s["rank"] is None and s["said"] is None and s["answers"] == []

    answers = [(s, a) for s in done for a in s["answers"]]
    looked = [(s, a) for s, a in answers if a["look"] is not None]
    attention = data["attention"]
    assert attention["answers"] == len(answers) == 66
    assert attention["look"] == len(looked) > 0
    codes = [x["code"] for x in attention["reasons"]]
    assert codes == [c for c in REASON_ORDER if c in codes] and all(
        x["count"] > 0 for x in attention["reasons"]
    )
    assert sum(x["count"] for x in attention["reasons"]) == attention["look"]
    assert attention["first"] == {
        "session_id": looked[0][0]["session_id"],
        "question_id": looked[0][1]["question_id"],
    }
    assert all(a["look"] is None for _, a in answers if a["by_professor"])

    for s in done:
        said = s["said"]
        weakest = min(
            s["answers"],
            key=lambda a: (
                VERDICT_RANK[a["verdict"]],
                -data["criteria"][a["criterion"]]["weight"],
                a["criterion"],
            ),
        )
        assert (said["criterion"], said["question_id"]) == (
            weakest["criterion"],
            weakest["question_id"],
        )
        assert said["summary"]

    assert [c["index"] for c in data["criteria"]] == [0, 1, 2]  # 0부터
    c1 = data["criteria"][1]
    assert c1["asked"] == sum(c1["counts"].values()) == 22
    assert c1["stuck"] and len(c1["stuck"]) <= 3
    assert c1["stuck"][0]["concept"] == "수분을 늘리기 전 확인"
    assert all(x["count"] >= 2 and x["count"] == len(x["session_ids"]) for x in c1["stuck"])
    assert [x["count"] for x in c1["stuck"]] == sorted(
        (x["count"] for x in c1["stuck"]), reverse=True
    )
    assert sum(c["follow_up_drop"] for c in data["criteria"]) > 0  # 낭독 학생의 꼬리질문


@pytest.mark.skipif(not NURSING_READY, reason="간호 시연 과제가 아직 없다")
def test_bulk_judgment_clears_look_and_shows_up_in_overview_and_grades(
    client: TestClient,
) -> None:
    aid = seeded_nursing(client)
    before = client.get(f"/api/assignments/{aid}/overview").json()
    student, target = next(
        (s, a)
        for s in before["students"]
        for a in s["answers"]
        if a["look"] is not None and a["verdict"] == "partial"
    )
    item = {
        "session_id": student["session_id"],
        "question_id": target["question_id"],
        "verdict": "understood",
        "adjust": 0,
    }
    r = client.put(f"/api/assignments/{aid}/judgments", json={"items": [item]})
    assert r.status_code == 200, r.text
    assert r.json() == {"updated": 1, "skipped": []}

    after = client.get(f"/api/assignments/{aid}/overview").json()
    assert after["attention"]["look"] == before["attention"]["look"] - 1
    row = next(s for s in after["students"] if s["session_id"] == student["session_id"])
    judged = next(a for a in row["answers"] if a["question_id"] == target["question_id"])
    assert judged["look"] is None and judged["by_professor"] is True
    assert judged["verdict"] == "understood" and judged["ai_verdict"] == "partial"
    grades = client.get(f"/api/assignments/{aid}/grades").json()
    graded = next(s for s in grades["students"] if s["session_id"] == student["session_id"])
    assert graded["score"] > student["score"]
    answered = next(a for a in graded["answers"] if a["question_id"] == target["question_id"])
    assert answered["by_professor"] is True and answered["points"] == answered["weight"]


def test_grades_csv_and_criterion_answers_on_a_fresh_assignment(client: TestClient) -> None:
    aid = create(
        client,
        title="폐렴/간호 과정",
        criteria=[{"title": "우선순위", "weight": 60}, {"title": "기전", "weight": 40}],
    )["id"]
    empty = client.get(f"/api/assignments/{aid}/grades").json()
    assert empty["students"] == [] and empty["summary"] == {
        "count": 0,
        "mean": None,
        "median": None,
        "grades": {"A": 0, "B": 0, "C": 0},
        "final": 0,
    }
    first, second, waiting = (submit(client, aid, n) for n in ("김하늘", "이도윤", "박지우"))
    finish(client, first, audio_first=True)
    finish(client, second)

    grades = client.get(f"/api/assignments/{aid}/grades").json()
    assert grades["max_score"] == 100 and grades["cuts"] == {"A": 80, "B": 50}
    assert grades["criteria"] == [
        {"index": 0, "title": "우선순위", "weight": 60},
        {"index": 1, "title": "기전", "weight": 40},
    ]
    assert grades["summary"]["count"] == 2
    assert {s["student_name"] for s in grades["students"]} == {"김하늘", "이도윤"}
    for s in grades["students"]:
        assert s["final"] is False and sum(a["points"] for a in s["answers"]) == s["score"]
    ranks = [s["rank"] for s in grades["students"]]
    scores = [s["score"] for s in grades["students"]]
    assert ranks == ([1, 1] if scores[0] == scores[1] else [1, 2])

    csv = client.get(f"/api/assignments/{aid}/grades.csv")
    assert csv.status_code == 200
    assert csv.headers["content-type"] == "text/csv; charset=utf-8"
    assert csv.content.startswith(b"\xef\xbb\xbf")  # 엑셀이 UTF-8로 읽는다
    disposition = csv.headers["content-disposition"]
    assert disposition.startswith(f'attachment; filename="grades-{aid}.csv"')
    assert "filename*=UTF-8''" in disposition and "/" not in disposition.split("''")[1]
    lines = csv.content.decode("utf-8-sig").splitlines()
    assert lines[0] == "순위,이름,기준 1(60점),기준 2(40점),점수,등급,판단"
    assert len(lines) == 3 and all(line.endswith(",AI 제안 포함") for line in lines[1:])
    assert "확인" not in csv.content.decode("utf-8-sig").replace("AI 제안 포함", "")

    overview = client.get(f"/api/assignments/{aid}/overview").json()
    assert [s["student_name"] for s in overview["students"]][-1] == "박지우"
    assert overview["students"][-1]["status"] == "in_progress"

    data = client.get(f"/api/assignments/{aid}/criteria/0/answers").json()
    assert data["criterion"]["index"] == 0 and data["criterion"]["weight"] == 60
    assert set(data["criterion"]) == {"index", "title", "weight", "levels", "ask", "fixed_question"}
    assert data["total"] == len(data["answers"]) == 2 == sum(data["counts"].values())
    names = {a["student_name"]: a for a in data["answers"]}
    assert set(names) == {"김하늘", "이도윤"}  # 응시 중인 학생은 빠진다
    spoken = names["김하늘"]
    assert spoken["audio_url"] == (
        f"/api/sessions/{first['id']}/questions/{spoken['question_id']}"
        f"/turns/{spoken['question_id']}-t1/audio?attempt=2"  # 평가에 쓰인 시도(다시 녹음)
    )
    assert client.get(spoken["audio_url"]).status_code == 200
    assert names["이도윤"]["audio_url"] is None  # 타이핑 답변
    assert spoken["comment"] == "" and spoken["duration_sec"] == 20.0
    order = [(VERDICT_RANK[a["verdict"]], a["adjust"]) for a in data["answers"]]
    assert order == sorted(order, key=lambda x: (-x[0], -x[1]))

    for bad in ("2", "-1"):
        r = client.get(f"/api/assignments/{aid}/criteria/{bad}/answers")
        assert r.status_code == 404 and r.json()["code"] == "CRITERION_NOT_FOUND"
    missing = client.get("/api/assignments/nope/overview")
    assert missing.status_code == 404 and missing.json()["code"] == "ASSIGNMENT_NOT_FOUND"

    # 묶음 판단: 건너뛴 이유를 돌려주고 나머지는 저장한다
    other = create(client)["id"]
    stranger = submit(client, other, "남")
    qid = first["questions"][0]["id"]
    items = [
        {"session_id": first["id"], "question_id": qid, "verdict": "partial", "adjust": 1},
        {"session_id": first["id"], "question_id": "nope", "verdict": "partial"},
        {
            "session_id": waiting["id"],
            "question_id": waiting["questions"][0]["id"],
            "verdict": None,
        },
        {"session_id": stranger["id"], "question_id": "x", "verdict": "understood"},
        {"session_id": "ghost", "question_id": "x", "verdict": "understood"},
    ]
    r = client.put(f"/api/assignments/{aid}/judgments", json={"items": items})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "updated": 1,
        "skipped": [
            {"session_id": first["id"], "question_id": "nope", "reason": "QUESTION_NOT_FOUND"},
            {
                "session_id": waiting["id"],
                "question_id": waiting["questions"][0]["id"],
                "reason": "REPORT_NOT_READY",
            },
            {"session_id": stranger["id"], "question_id": "x", "reason": "NOT_IN_ASSIGNMENT"},
            {"session_id": "ghost", "question_id": "x", "reason": "SESSION_NOT_FOUND"},
        ],
    }
    report = client.get(f"/api/sessions/{first['id']}/report").json()["items"][0]
    assert report["professor_verdict"] == "partial" and report["professor_adjust"] == 1
    too_many = client.put(f"/api/assignments/{aid}/judgments", json={"items": [items[0]] * 201})
    assert too_many.status_code == 422 and too_many.json()["code"] == "VALIDATION_ERROR"
    bad_adjust = client.put(
        f"/api/assignments/{aid}/judgments", json={"items": [{**items[0], "adjust": 2}]}
    )
    assert bad_adjust.status_code == 422


def test_grades_csv_accepts_the_professor_token_in_the_address() -> None:
    with make_client(professor_token="prof-secret") as client:
        headers = {"Authorization": "Bearer prof-secret"}
        aid = client.post(
            "/api/assignments", json={"title": "t", "goals": ["가"]}, headers=headers
        ).json()["id"]
        url = f"/api/assignments/{aid}/grades.csv"
        assert client.get(url).status_code == 401
        assert client.get(url, params={"professor_token": "nope"}).status_code == 401
        assert client.get(url, params={"professor_token": "prof-secret"}).status_code == 200
        assert client.get(url, headers=headers).status_code == 200
        assert client.get(f"/api/assignments/{aid}/overview").status_code == 401
