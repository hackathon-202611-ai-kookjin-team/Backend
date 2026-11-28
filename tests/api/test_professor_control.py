"""교수가 출제를 통제한다: 루브릭 기준·출제 틀, 미리 보기, 검수 후 응시, 질문 손보기, 꼬리질문 이유, 시드."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_assignments import answer, finish
from tests.api.test_flow import make_client
from tests.infrastructure.pages_fixture import blank_pdf, report_pdf, short_pdf

LEVELS = {
    "understood": "사정 자료 두 개 이상을 진단과 연결해 말한다",
    "partial": "근거 자료를 하나만 댄다",
    "not_explained": "교과서 원칙만 말한다",
}


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


@pytest.fixture(params=["", "test-professor-token"], ids=["no-token", "with-token"])
def review_client(request: pytest.FixtureRequest) -> Iterator[TestClient]:
    token = request.param
    with make_client(professor_token=token) as c:
        if token:
            c.headers["Authorization"] = f"Bearer {token}"
        yield c


def criteria_body(*, fixed: str | None = None) -> list[dict[str, Any]]:
    return [
        {
            "title": "진단의 우선순위를 설명할 수 있다",
            "levels": LEVELS,
            "blueprint": {
                "ask": "1순위 진단을 짚어 근거를 묻는다",
                "lens": "근거",
                "focus": "table",
                "avoid": "약물 용량 계산은 묻지 않는다",
                "fixed_question": fixed,
            },
        },
        {"title": "평가 결과로 계획을 고칠 수 있다", "blueprint": {"focus": "figure"}},
    ]


def create(client: TestClient, **extra: Any) -> dict[str, Any]:
    body = {
        "course": "성인간호학실습",
        "title": "폐렴 환자 간호과정 보고서",
        "instructions": "간호진단의 우선순위를 정하고 그 근거를 제시하시오.",
        "criteria": criteria_body(),
        "mode": "demo",
    } | extra
    r = client.post("/api/assignments", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def upload(client: TestClient, aid: str, name: str) -> dict[str, Any]:
    r = client.post(
        f"/api/assignments/{aid}/submissions",
        data={"student_name": name},
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_create_with_criteria_and_question_count_follows_criteria(client: TestClient) -> None:
    a = create(
        client, criteria=criteria_body(fixed="표시한 표에서 1순위 진단의 근거를 말해 주세요.")
    )
    assert a["review_mode"] == "auto" and [c["index"] for c in a["criteria"]] == [0, 1]
    assert a["goals"] == [c["title"] for c in a["criteria"]]
    assert a["criteria"][0]["levels"] == LEVELS
    assert a["criteria"][1]["levels"]["understood"] == ""  # 비워도 된다
    session = upload(client, a["id"], "홍길동")
    qs = session["questions"]
    assert len(qs) == 2 and session["progress"]["total"] == 2
    first, second = qs
    assert first["prompt"] == "표시한 표에서 1순위 진단의 근거를 말해 주세요."  # 고정 질문 그대로
    assert first["anchor"]["region_kind"] == "table" and first["lens"] == "근거"
    assert first["goal_index"] == 0 and first["review"] == {"flags": [], "approved": True}
    assert second["anchor"]["region_kind"] == "figure" and second["goal_index"] == 1


def test_assignment_without_criteria_keeps_old_goals_shape(client: TestClient) -> None:
    r = client.post(
        "/api/assignments",
        json={"title": "t", "goals": ["하나를 설명할 수 있다"], "mode": "demo"},
    )
    assert r.status_code == 201
    assert r.json()["criteria"][0]["blueprint"] == {
        "ask": "",
        "lens": None,
        "focus": "any",
        "avoid": "",
        "fixed_question": None,
    }
    bad = client.post("/api/assignments", json={"title": "t", "criteria": [{"title": ""}]})
    assert bad.status_code == 422


def test_rubric_draft_demo_rules(client: TestClient) -> None:
    r = client.post(
        "/api/assignments/rubric-draft",
        json={
            "instructions": "간호진단의 우선순위를 정한 근거를 설명하고, 중재의 기대 결과를 제시하시오.",
            "mode": "demo",
        },
    )
    assert r.status_code == 200
    drafted = r.json()["criteria"]
    assert 1 <= len(drafted) <= 4
    assert all(c["levels"]["understood"] and c["blueprint"]["ask"] for c in drafted)
    pasted = client.post(
        "/api/assignments/rubric-draft",
        json={
            "instructions": "",
            "rubric_text": "기준 | 상 | 중 | 하\n표의 수치를 해석할 수 있다 | 둘 이상 | 하나 | 없음",
            "mode": "demo",
        },
    ).json()["criteria"]
    assert pasted[0]["title"] == "표의 수치를 해석할 수 있다"
    assert pasted[0]["levels"] == {
        "understood": "둘 이상",
        "partial": "하나",
        "not_explained": "없음",
    }
    assert pasted[0]["blueprint"]["focus"] == "table"
    empty = client.post("/api/assignments/rubric-draft", json={"instructions": " ", "mode": "demo"})
    assert empty.status_code == 422


def test_review_mode_lifecycle(client: TestClient) -> None:
    a = create(client, review_mode="review")
    aid = a["id"]
    s1, s2 = upload(client, aid, "학생1"), upload(client, aid, "학생2")
    assert s1["status"] == "awaiting_review" and s1["questions"] == []  # 학생에게 미리 보이지 않음
    assert s1["progress"] == {"done": 0, "total": 2} and s1["current_question_id"] is None
    assert client.get(f"/api/assignments/{aid}").json()["stats"]["awaiting_review"] == 2

    review = client.get(f"/api/assignments/{aid}/review").json()
    assert review["waiting"] == 2 and [g["criterion"] for g in review["groups"]] == [0, 1]
    group = review["groups"][0]
    assert group["ask"] == "1순위 진단을 짚어 근거를 묻는다" and len(group["items"]) == 2
    item = group["items"][0]
    assert item["approved"] is False and item["anchor"]["kind"] == "region"

    # 검수 중에는 답할 수 없다
    qid = item["question_id"]
    sid = item["session_id"]
    blocked = answer(client, sid, qid, f"{qid}-t1", text="음")
    assert blocked.status_code == 409 and blocked.json()["code"] == "AWAITING_REVIEW"
    tap = client.post(
        f"/api/sessions/{sid}/questions/{qid}/tap", json={"selected": "1-1", "elapsed_ms": 1000}
    )
    assert tap.status_code == 409 and tap.json()["code"] == "AWAITING_REVIEW"

    # 교수가 문장을 고치면 검수 표시를 다시 계산한다(avoid 위반 → 맨 앞)
    patched = client.patch(
        f"/api/sessions/{s2['id']}/questions/{review['groups'][0]['items'][1]['question_id']}",
        json={"prompt": "항생제 용량을 체중으로 계산해 보세요."},
    )
    assert patched.status_code == 200 and patched.json()["review"]["flags"]
    review = client.get(f"/api/assignments/{aid}/review").json()
    assert review["groups"][0]["items"][0]["session_id"] == s2["id"]  # 플래그 먼저

    # 일부만 승인
    r = client.post(f"/api/assignments/{aid}/review/approve", json={"session_ids": [s1["id"]]})
    assert r.json() == {"opened": 1}
    opened = client.get(f"/api/sessions/{s1['id']}").json()
    assert opened["status"] == "in_progress" and len(opened["questions"]) == 2
    assert opened["questions"][0]["review"]["approved"] is True
    assert client.get(f"/api/sessions/{s2['id']}").json()["status"] == "awaiting_review"
    assert client.get(f"/api/assignments/{aid}/review").json()["waiting"] == 1
    # 나머지 전부
    assert client.post(f"/api/assignments/{aid}/review/approve").json() == {"opened": 1}
    assert client.get(f"/api/assignments/{aid}/review").json()["waiting"] == 0
    finish(client, opened)


def preview_of(client: TestClient, aid: str) -> dict[str, Any]:
    r = client.post(
        f"/api/assignments/{aid}/preview",
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_a_student_cannot_edit_or_regenerate_their_own_questions(client: TestClient) -> None:
    """바로 응시(auto) 세션은 만들어지는 순간 학생의 것이다 — 첫 답 전이라도 질문을 바꿀 수 없다."""
    a = create(client)  # review_mode: auto
    session = upload(client, a["id"], "학생")
    sid, q = session["id"], session["questions"][0]
    patched = client.patch(
        f"/api/sessions/{sid}/questions/{q['id']}", json={"prompt": "본인 이름을 말해 주세요."}
    )
    assert patched.status_code == 409 and patched.json()["code"] == "QUESTION_LOCKED"
    regenerated = client.post(
        f"/api/sessions/{sid}/questions/{q['id']}/regenerate",
        json={"instruction": "가장 쉬운 곳으로"},
    )
    assert regenerated.status_code == 409 and regenerated.json()["code"] == "QUESTION_LOCKED"
    again = client.get(f"/api/sessions/{sid}").json()["questions"][0]
    assert again["prompt"] == q["prompt"] and again["anchor"] == q["anchor"]  # 그대로다
    loose = client.post(
        "/api/sessions",
        json={"student_name": "과제 없이", "mode": "demo",
              "source": {"kind": "sample", "sample_id": "word-count"}},
    ).json()  # fmt: skip
    lq = loose["questions"][0]["id"]
    assert (
        client.patch(
            f"/api/sessions/{loose['id']}/questions/{lq}", json={"prompt": "쉬운 질문"}
        ).status_code
        == 409
    )


def test_regenerate_and_patch_preview_before_first_answer(review_client: TestClient) -> None:
    client = review_client
    a = create(client)
    session = client.post(
        f"/api/assignments/{a['id']}/preview", data={"sample_id": "nursing-care"}
    ).json()
    sid = session["id"]
    first, second = session["questions"]
    r = client.post(
        f"/api/sessions/{sid}/questions/{second['id']}/regenerate",
        json={"instruction": "그래프 말고 표를 짚어 줘"},
    )
    assert r.status_code == 200, r.text
    regenerated = r.json()
    assert regenerated["id"] == second["id"] and regenerated["goal_index"] == 1
    assert regenerated["anchor"]["region_kind"] == "table"  # 지시를 따른다
    assert any("표" in f for f in regenerated["review"]["flags"])  # 틀(그림)과 다르다고 표시
    no_body = client.post(f"/api/sessions/{sid}/questions/{first['id']}/regenerate")
    assert no_body.status_code == 200 and no_body.json()["goal_index"] == 0
    patched = client.patch(
        f"/api/sessions/{sid}/questions/{first['id']}", json={"prompt": "  고친   질문이에요 "}
    )
    assert patched.json()["prompt"] == "고친 질문이에요"
    assert patched.json()["turns"][0]["prompt"] == "고친 질문이에요"

    detail = client.get(f"/api/sessions/{sid}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["preview"] is True
    preview_questions = {q["id"]: q for q in detail.json()["questions"]}
    assert preview_questions[first["id"]]["edits"] == patched.json()["edits"]
    assert preview_questions[second["id"]]["edits"][0]["original_prompt"] == second["prompt"]
    assert preview_questions[second["id"]]["review"] == regenerated["review"]

    assert answer(client, sid, first["id"], f"{first['id']}-t1", text="음, 객담").status_code == 200
    locked = client.post(f"/api/sessions/{sid}/questions/{second['id']}/regenerate", json={})
    assert locked.status_code == 409 and locked.json()["code"] == "QUESTION_LOCKED"
    locked = client.patch(f"/api/sessions/{sid}/questions/{second['id']}", json={"prompt": "x"})
    assert locked.status_code == 409 and locked.json()["code"] == "QUESTION_LOCKED"


def test_uploaded_preview_can_be_edited_until_the_first_answer(client: TestClient) -> None:
    a = create(client)
    session = preview_of(client, a["id"])  # 견본 파일로 만든 미리 보기도 같다
    sid, first = session["id"], session["questions"][0]
    patched = client.patch(f"/api/sessions/{sid}/questions/{first['id']}", json={"prompt": "고침"})
    assert patched.status_code == 200 and patched.json()["edits"][0]["kind"] == "prompt"
    assert answer(client, sid, first["id"], f"{first['id']}-t1", text="음, 객담").status_code == 200
    locked = client.patch(f"/api/sessions/{sid}/questions/{first['id']}", json={"prompt": "x"})
    assert locked.status_code == 409 and locked.json()["code"] == "QUESTION_LOCKED"


def test_a_question_the_professor_edited_is_marked_in_the_report(client: TestClient) -> None:
    a = create(client, review_mode="review")
    waiting = upload(client, a["id"], "검수 받는 학생")
    queue = client.get(f"/api/assignments/{a['id']}/review").json()
    qid = queue["groups"][0]["items"][0]["question_id"]
    edited = client.patch(
        f"/api/sessions/{waiting['id']}/questions/{qid}",
        json={"prompt": "표시한 표에서 1순위를 정한 근거를 말해 주세요."},
    )
    assert edited.status_code == 200  # 검수 대기 중에는 교수가 고칠 수 있다
    client.post(f"/api/assignments/{a['id']}/review/approve")
    opened = client.get(f"/api/sessions/{waiting['id']}").json()
    late = client.patch(
        f"/api/sessions/{waiting['id']}/questions/{qid}", json={"prompt": "늦은 수정"}
    )
    assert late.status_code == 409  # 승인해 응시가 열린 뒤에는 누구도 바꿀 수 없다
    finish(client, opened)
    items = client.get(f"/api/sessions/{waiting['id']}/report").json()["items"]
    touched = next(i for i in items if i["question_id"] == qid)
    assert [e["kind"] for e in touched["edits"]] == ["prompt"] and touched["edits"][0]["edited_at"]
    assert all(i["edits"] == [] for i in items if i["question_id"] != qid)


def test_preview_session_is_excluded_from_lists_map_and_stats(client: TestClient) -> None:
    a = create(client, review_mode="review")
    aid = a["id"]
    r = client.post(
        f"/api/assignments/{aid}/preview",
        files={"file": ("sample.pdf", report_pdf(), "application/pdf")},
    )
    assert r.status_code == 201, r.text
    preview = r.json()
    assert preview["preview"] is True and preview["student_name"] == "미리 보기"
    assert preview["status"] == "in_progress" and len(preview["questions"]) == 2  # 검수 대기 없이
    assert client.get(f"/api/sessions/{preview['id']}/submission").json()["material"] == "pages"
    assert client.get("/api/sessions", params={"assignment_id": aid}).json() == []
    assert client.get("/api/sessions").json() == []
    assert client.get(f"/api/assignments/{aid}/map").json()["students"] == []
    assert client.get(f"/api/assignments/{aid}").json()["stats"]["students"] == 0
    assert client.get(f"/api/assignments/{aid}/review").json()["waiting"] == 0
    both = client.post(
        f"/api/assignments/{aid}/preview",
        data={"sample_id": "nursing-care"},
        files={"file": ("s.pdf", report_pdf(), "application/pdf")},
    )
    assert both.status_code == 422


def test_update_assignment_applies_to_new_sessions_only(client: TestClient) -> None:
    a = create(client)
    old = upload(client, a["id"], "먼저 낸 학생")
    body = {
        "course": "성인간호학",
        "title": "고친 과제",
        "instructions": "새 안내문",
        "criteria": [{"title": "새 기준 하나", "levels": LEVELS}],
        "exam_mode": "voice_only",
        "review_mode": "review",
    }
    r = client.put(f"/api/assignments/{a['id']}", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["goals"] == ["새 기준 하나"] and r.json()["review_mode"] == "review"
    kept = client.get(f"/api/sessions/{old['id']}").json()
    assert kept["questions"][0]["goal"] == "진단의 우선순위를 설명할 수 있다"  # 사본 유지
    new = upload(client, a["id"], "나중 학생")
    assert new["status"] == "awaiting_review" and new["progress"]["total"] == 1
    assert client.put("/api/assignments/nope", json=body).status_code == 404


def test_follow_up_reason_and_criterion_in_report(client: TestClient) -> None:
    a = create(client)
    session = upload(client, a["id"], "학생")
    finish(client, session)
    report = client.get(f"/api/sessions/{session['id']}/report").json()
    item = report["items"][0]
    assert item["criterion"] == {
        "index": 0,
        "title": a["criteria"][0]["title"],
        "levels": LEVELS,
        "weight": a["criteria"][0]["weight"],
    }
    assert item["turns"][0]["reason"] is None
    assert item["turns"][1]["kind"] == "follow_up" and item["turns"][1]["reason"]


def test_seed_shape(client: TestClient) -> None:
    data = client.post("/api/demo/seed").json()
    by_sample = {a["sample_id"]: a for a in data["assignments"]}
    nursing = by_sample["nursing-care"]
    assert nursing["review_mode"] == "review" and len(nursing["criteria"]) == 3
    for criterion in nursing["criteria"]:
        assert all(criterion["levels"].values()) and criterion["blueprint"]["ask"]
        assert criterion["blueprint"]["focus"] != "any" and criterion["blueprint"]["lens"]
    assert 4 <= nursing["stats"]["awaiting_review"] <= 6
    assert nursing["stats"]["completed"] >= 20
    review = client.get(f"/api/assignments/{nursing['id']}/review").json()
    flagged = {i["session_id"] for g in review["groups"] for i in g["items"] if i["flags"]}
    assert 1 <= len(flagged) <= 2
    for other in ("chem-lab", "biz-case", "calc-handwriting", "word-count"):
        assignment = by_sample[other]
        assert assignment["review_mode"] == "auto"
        assert all(
            c["levels"]["understood"] and c["blueprint"]["ask"] for c in assignment["criteria"]
        )
        assert assignment["stats"]["awaiting_review"] == 0
    # 시연 대본 질문은 출제 틀과 맞는다(검수 표시 없음)
    completed = next(
        s
        for s in data["sessions"]
        if s["assignment_id"] == by_sample["chem-lab"]["id"] and s["status"] == "completed"
    )
    report = client.get(f"/api/sessions/{completed['id']}/report").json()
    assert report["items"] and all(item["review_flags"] == [] for item in report["items"])


THREE_CRITERIA = [
    {"title": "우선순위의 근거를 설명할 수 있다", "blueprint": {"focus": "table"}},
    {"title": "중재의 기전을 설명할 수 있다", "blueprint": {"focus": "text"}},
    {"title": "평가와 한계를 설명할 수 있다"},
]


@pytest.mark.parametrize("paragraphs", [1, 2])
def test_short_submission_still_gets_one_question_per_criterion(
    client: TestClient, paragraphs: int
) -> None:
    a = create(client, criteria=THREE_CRITERIA)
    r = client.post(
        f"/api/assignments/{a['id']}/submissions",
        data={"student_name": "짧은 제출"},
        files={"file": ("short.pdf", short_pdf(paragraphs), "application/pdf")},
    )
    assert r.status_code == 201, r.text
    questions = r.json()["questions"]
    assert [q["goal_index"] for q in questions] == [0, 1, 2]
    assert len({q["prompt"] for q in questions}) == 3
    assert len({(q["anchor"]["page"], q["anchor"]["block"]) for q in questions}) == paragraphs


def test_blank_submission_is_a_readable_422_not_a_502(client: TestClient) -> None:
    a = create(client, criteria=THREE_CRITERIA)
    r = client.post(
        f"/api/assignments/{a['id']}/submissions",
        data={"student_name": "빈 파일"},
        files={"file": ("blank.pdf", blank_pdf(), "application/pdf")},
    )
    assert r.status_code == 422 and r.json()["code"] == "EMPTY_SOURCE"
    assert "다시 올려 주세요" in r.json()["message"]


def test_reevaluate_endpoint_returns_the_report_and_needs_completion(client: TestClient) -> None:
    a = create(client)
    session = upload(client, a["id"], "다시 평가")
    early = client.post(f"/api/sessions/{session['id']}/reevaluate")
    assert early.status_code == 409 and early.json()["code"] == "REPORT_NOT_READY"
    finish(client, session)
    before = client.get(f"/api/sessions/{session['id']}/report").json()
    qid = before["items"][0]["question_id"]
    client.put(
        f"/api/sessions/{session['id']}/questions/{qid}/judgment", json={"verdict": "partial"}
    )
    for body in (None, {"question_id": qid}, {"only_rule_based": True}):
        r = client.post(f"/api/sessions/{session['id']}/reevaluate", json=body)
        assert r.status_code == 200, r.text
        after = r.json()
        assert [i["verdict"] for i in after["items"]] == [i["verdict"] for i in before["items"]]
        assert after["items"][0]["professor_verdict"] == "partial"  # 교수 판정은 그대로
        assert "규칙 기반 평가" not in after["items"][0]["summary_flags"]  # demo는 원래 규칙·대본
    missing = client.post(f"/api/sessions/{session['id']}/reevaluate", json={"question_id": "x"})
    assert missing.status_code == 404


def test_intent_is_not_sent_to_students_but_stays_for_the_professor(client: TestClient) -> None:
    a = create(client)
    session = upload(client, a["id"], "답을 미리 보면 안 되는 학생")
    assert all(q["intent"] is None for q in session["questions"])
    again = client.get(f"/api/sessions/{session['id']}").json()
    assert all(q["intent"] is None for q in again["questions"])
    preview = client.post(
        f"/api/assignments/{a['id']}/preview",
        files={"file": ("r.pdf", report_pdf(), "application/pdf")},
    ).json()
    assert all(q["intent"] for q in preview["questions"])  # 교수의 미리 보기에는 그대로
    finish(client, session)
    report = client.get(f"/api/sessions/{session['id']}/report").json()
    assert all(item["intent"] for item in report["items"])  # 리포트에도 그대로


def test_public_questions_cannot_be_edited_before_first_answer(client: TestClient) -> None:
    assignment = create(client)
    session = upload(client, assignment["id"], "학생")
    sid, qid = session["id"], session["questions"][0]["id"]
    for response in (
        client.patch(f"/api/sessions/{sid}/questions/{qid}", json={"prompt": "바꾼 질문"}),
        client.post(f"/api/sessions/{sid}/questions/{qid}/regenerate", json={}),
    ):
        assert response.status_code == 409
        assert response.json()["code"] == "QUESTION_LOCKED"

    assignment = create(client, review_mode="review")
    session = upload(client, assignment["id"], "학생")
    sid = session["id"]
    review = client.get(f"/api/assignments/{assignment['id']}/review").json()
    qid = review["groups"][0]["items"][0]["question_id"]
    assert (
        client.patch(
            f"/api/sessions/{sid}/questions/{qid}", json={"prompt": "검수 질문"}
        ).status_code
        == 200
    )
    assert (
        client.post(f"/api/sessions/{sid}/questions/{qid}/regenerate", json={}).status_code == 200
    )
    client.post(f"/api/assignments/{assignment['id']}/review/approve")
    assert (
        client.patch(
            f"/api/sessions/{sid}/questions/{qid}", json={"prompt": "다시 바꿈"}
        ).status_code
        == 409
    )


def test_question_edit_history_is_only_visible_to_professor(review_client: TestClient) -> None:
    client = review_client
    assignment = create(client, review_mode="review")
    session = upload(client, assignment["id"], "학생")
    assert session["status"] == "awaiting_review" and session["questions"] == []
    sid = session["id"]
    queue = client.get(f"/api/assignments/{assignment['id']}/review").json()
    item = queue["groups"][0]["items"][0]
    qid, original = item["question_id"], item["prompt"]
    assert item["edits"] == []
    first = client.patch(
        f"/api/sessions/{sid}/questions/{qid}", json={"prompt": "고친 질문"}
    ).json()
    assert first["edits"][0]["kind"] == "prompt"
    assert first["edits"][0]["original_prompt"] == original
    assert first["edits"][0]["edited_at"]
    second = client.post(f"/api/sessions/{sid}/questions/{qid}/regenerate", json={}).json()
    assert [edit["kind"] for edit in second["edits"]] == ["prompt", "regenerate"]
    assert second["edits"][1]["original_prompt"] == "고친 질문"
    third = client.patch(
        f"/api/sessions/{sid}/questions/{qid}",
        json={"prompt": "항생제 용량을 체중으로 계산해 보세요."},
    ).json()
    assert len(third["edits"]) == 3
    assert third["edits"][2]["original_prompt"] == second["prompt"]
    assert third["review"]["flags"] == ["틀에서 벗어남: '용량 계산'을(를) 물음"]
    queue = client.get(f"/api/assignments/{assignment['id']}/review").json()
    reviewed = next(i for g in queue["groups"] for i in g["items"] if i["question_id"] == qid)
    assert reviewed["edits"] == third["edits"]
    assert reviewed["flags"] == third["review"]["flags"]

    approved = client.post(f"/api/assignments/{assignment['id']}/review/approve")
    assert approved.json() == {"opened": 1}
    authorization = client.headers.pop("Authorization", None)
    response = client.get(f"/api/sessions/{sid}")
    assert response.status_code == 200, response.text
    opened = response.json()
    assert opened["preview"] is False
    question = next(q for q in opened["questions"] if q["id"] == qid)
    assert question["edits"] == []
    assert question["review"] == {"flags": [], "approved": True}
    assert original not in response.text
    finish(client, opened)

    if authorization is not None:
        client.headers["Authorization"] = authorization
    response = client.get(f"/api/sessions/{sid}/report")
    assert response.status_code == 200, response.text
    reported = next(i for i in response.json()["items"] if i["question_id"] == qid)
    assert reported["edits"] == third["edits"]
    assert reported["review_flags"] == third["review"]["flags"]
