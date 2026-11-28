"""학생에게 결과 보내기(#25): 공개 설정과 학생용 결과.

학생에게 나가는 것은 교수가 판단한 것뿐이다. 공개 전·판단 전에는 판정이 한 글자도 나가지 않고,
공개된 결과에도 AI 제안·요약·확인 신호·대면 확인 권장·다른 학생 정보가 없다.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_assignments import create
from tests.api.test_flow import answer, make_client
from tests.infrastructure.pages_fixture import report_pdf

VERDICT_KEYS = {"verdict", "verdict_label_ko", "professor_verdict", "items", "score"}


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
    return r.json()


def finish(
    client: TestClient, session: dict[str, Any], text: str, audio: bytes | None = None
) -> None:
    for q in session["questions"]:
        turn = q["turns"][0]["id"]
        while turn:
            if audio is not None:
                r = answer(client, session["id"], q["id"], turn, audio=audio)
            else:
                r = answer(client, session["id"], q["id"], turn, text=text)
            assert r.status_code == 200, r.text
            turn = (r.json()["next_turn"] or {}).get("id")
    assert client.post(f"/api/sessions/{session['id']}/complete").status_code == 200


def judge_all(client: TestClient, sid: str, verdict: str, comment: str = "") -> None:
    report = client.get(f"/api/sessions/{sid}/report").json()
    for item in report["items"]:
        body: dict[str, Any] = {"verdict": verdict}
        if comment:
            body["comment"] = comment
        r = client.put(f"/api/sessions/{sid}/questions/{item['question_id']}/judgment", json=body)
        assert r.status_code == 200, r.text


def put_results(client: TestClient, aid: str, **body: Any) -> dict[str, Any]:
    r = client.put(f"/api/assignments/{aid}/results", json=body)
    assert r.status_code == 200, r.text
    return r.json()["results"]


def result(client: TestClient, sid: str) -> dict[str, Any]:
    r = client.get(f"/api/sessions/{sid}/result")
    assert r.status_code == 200, r.text
    return r.json()


def test_nothing_leaks_before_release_or_before_judgment(client: TestClient) -> None:
    aid = create(client)["id"]
    a = submit(client, aid, "김하늘")
    assert result(client, a["id"]) == {"status": "not_released"}  # 응시 중
    finish(client, a, "음, 객담 때문에 산소가 떨어져서요.")
    assert result(client, a["id"]) == {"status": "not_released"}  # 공개 전

    settings = put_results(client, aid, released=True)
    assert settings["released"] is True and settings["released_at"] is not None
    assert settings["ready"] == 0
    assert settings["show"] == {
        "comment": True,
        "answers": True,
        "review_points": True,
        "score": False,
    }
    waiting = result(client, a["id"])
    assert waiting == {"status": "waiting"}  # 판단 전: 판정이 한 글자도 나가지 않는다
    assert not VERDICT_KEYS & set(waiting)

    # 한 질문만 판단해도 아직 waiting
    report = client.get(f"/api/sessions/{a['id']}/report").json()
    first = report["items"][0]["question_id"]
    client.put(f"/api/sessions/{a['id']}/questions/{first}/judgment", json={"verdict": "partial"})
    assert result(client, a["id"]) == {"status": "waiting"}

    # 과제 없이 연 응시는 언제나 not_released
    alone = client.post(
        "/api/sessions",
        json={"student_name": "홍길동", "source": {"kind": "sample", "sample_id": "word-count"}},
    ).json()
    assert result(client, alone["id"]) == {"status": "not_released"}
    assert client.get("/api/sessions/nope/result").json()["code"] == "SESSION_NOT_FOUND"


def test_ready_result_carries_only_the_professors_judgment(client: TestClient) -> None:
    aid = create(client)["id"]
    a, b = submit(client, aid, "김하늘"), submit(client, aid, "박바다")
    finish(client, a, "음, 객담 때문에 산소가 떨어져서요.")
    finish(client, b, "잘 모르겠어요. 그냥 그렇게 배웠어요.")
    put_results(client, aid, released=True)
    judge_all(client, a["id"], "partial", comment="가래 이야기까지는 좋았어요.")

    listed = next(x for x in client.get("/api/assignments").json() if x["id"] == aid)
    assert listed["results"]["ready"] == 1  # 목록에도 같은 값
    assert client.get(f"/api/assignments/{aid}").json()["results"]["ready"] == 1

    body = result(client, a["id"])
    assert body["status"] == "ready"
    assert set(body) == {
        "status",
        "student_name",
        "professor_name",
        "assignment",
        "released_at",
        "items",
        "score",
    }
    assert body["student_name"] == "김하늘" and body["professor_name"] == ""
    assert body["assignment"] == {"course": "성인간호학실습", "title": "폐렴 환자 간호과정 보고서"}
    assert body["score"] is None  # 점수는 기본으로 숨긴다
    report = client.get(f"/api/sessions/{a['id']}/report").json()
    assert [i["order"] for i in body["items"]] == [1, 2]
    for item, source in zip(body["items"], report["items"], strict=True):
        assert set(item) == {
            "order",
            "criterion_title",
            "verdict",
            "verdict_label_ko",
            "comment",
            "question",
            "answers",
            "review_points",
        }
        assert (item["verdict"], item["verdict_label_ko"]) == ("partial", "부분 이해")
        assert item["comment"] == "가래 이야기까지는 좋았어요."
        assert item["question"] == source["question"]
        assert item["criterion_title"] == source["criterion"]["title"]
        assert item["review_points"] == source["concepts_missing"]
        counted = [
            (t["id"], next(x for x in t["attempts"] if x["is_counted"])["transcript"])
            for t in source["turns"]
        ]
        assert [(x["turn_id"], x["transcript"]) for x in item["answers"]] == counted
        assert item["answers"][0]["kind"] == "main"
        assert {x["kind"] for x in item["answers"][1:]} <= {"follow_up"}
        assert all(x["audio_url"] is None for x in item["answers"])  # 타이핑 답

    # 허용 목록: AI 요약·근거·신호·대면 확인·다른 학생은 없다
    text = json.dumps(body, ensure_ascii=False)
    for item in report["items"]:
        assert item["summary"] not in text
        for signal in item["signals"]:
            assert signal["label_ko"] not in text
    assert "대면 확인" not in text
    assert "박바다" not in text
    assert "summary" not in text and "evidence" not in text and "signal" not in text

    # 이해함이면 다시 볼 내용은 비어 있다
    judge_all(client, a["id"], "understood")
    assert all(i["review_points"] == [] for i in result(client, a["id"])["items"])


def test_show_switches_and_score_rank_among_all_finished_students(client: TestClient) -> None:
    aid = create(client)["id"]
    a, b = submit(client, aid, "김하늘"), submit(client, aid, "박바다")
    finish(client, a, "음, 객담 때문에 산소가 떨어져서요.")
    finish(client, b, "음, 객담 때문에 산소가 떨어져서요.")
    judge_all(client, a["id"], "understood")
    settings = put_results(
        client,
        aid,
        released=True,
        show={"comment": False, "answers": False, "review_points": False, "score": True},
    )
    assert settings["show"] == {
        "comment": False,
        "answers": False,
        "review_points": False,
        "score": True,
    }
    body = result(client, a["id"])
    for item in body["items"]:
        assert (item["comment"], item["answers"], item["review_points"]) == (None, None, None)
    # b는 판단 전이지만 응시가 끝났으므로 등수의 모수에 든다
    assert body["score"]["max"] == 100 and body["score"]["value"] == 100.0
    assert (body["score"]["rank"], body["score"]["total"]) == (1, 2)

    # 뺀 값은 그대로, 다시 공개해도 처음 공개 시각을 지킨다
    again = put_results(client, aid, show={"score": False})
    assert again["released_at"] == settings["released_at"]
    assert again["show"]["comment"] is False and again["show"]["score"] is False
    assert result(client, a["id"])["score"] is None


def test_closing_release_goes_back_to_not_released_at_once(client: TestClient) -> None:
    aid = create(client)["id"]
    a = submit(client, aid, "김하늘")
    finish(client, a, "음, 객담 때문에 산소가 떨어져서요.")
    judge_all(client, a["id"], "partial")
    put_results(client, aid, released=True)
    assert result(client, a["id"])["status"] == "ready"
    closed = put_results(client, aid, released=False)
    assert closed["released"] is False and closed["released_at"] is None
    assert result(client, a["id"]) == {"status": "not_released"}
    # 과제를 고쳐도 공개 설정은 그대로
    put_results(client, aid, released=True)
    client.put(
        f"/api/assignments/{aid}",
        json={"title": "고친 제목", "criteria": [{"title": "가"}, {"title": "나"}]},
    )
    assert client.get(f"/api/assignments/{aid}").json()["results"]["released"] is True


def test_student_hears_only_their_own_counted_recording_after_release(
    client: TestClient,
) -> None:
    aid = create(client)["id"]
    a = submit(client, aid, "김하늘")
    finish(client, a, "", audio=b"\x1aE\xdf\xa3take")
    report = client.get(f"/api/sessions/{a['id']}/report").json()
    turn = report["items"][0]["turns"][0]["id"]
    url = f"/api/sessions/{a['id']}/result/audio/{turn}"

    def not_available() -> None:
        r = client.get(url)
        assert r.status_code == 404 and r.json()["code"] == "RESULT_NOT_AVAILABLE"

    not_available()  # 공개 전
    put_results(client, aid, released=True)
    not_available()  # 판단 전
    judge_all(client, a["id"], "partial")
    body = result(client, a["id"])
    first = body["items"][0]["answers"][0]
    assert first["audio_url"] == url  # 교수용 녹음 주소는 주지 않는다
    assert "/questions/" not in json.dumps(body)
    heard = client.get(url)
    assert heard.status_code == 200 and heard.content == b"\x1aE\xdf\xa3take"
    put_results(client, aid, show={"answers": False})
    not_available()  # 답 보이기를 끔
    put_results(client, aid, show={"answers": True})
    missing = client.get(f"/api/sessions/{a['id']}/result/audio/nope")
    assert missing.status_code == 404 and missing.json()["code"] == "RESULT_NOT_AVAILABLE"


def test_session_token_guards_the_student_result() -> None:
    with make_client(professor_token="prof-secret", require_session_token=True) as client:
        prof = {"Authorization": "Bearer prof-secret"}
        aid = create_with(client, prof)
        r = client.post(
            f"/api/assignments/{aid}/submissions",
            data={"student_name": "김하늘"},
            files={"file": ("r.pdf", report_pdf(), "application/pdf")},
        )
        session = r.json()
        sid, token = session["id"], session["session_token"]
        assert client.get(f"/api/sessions/{sid}/result").status_code == 401
        wrong = client.get(f"/api/sessions/{sid}/result", headers={"X-Session-Token": "x"})
        assert wrong.status_code == 403
        mine = client.get(f"/api/sessions/{sid}/result", headers={"X-Session-Token": token})
        assert mine.json() == {"status": "not_released"}
        assert client.put(f"/api/assignments/{aid}/results", json={}).status_code == 401


def create_with(client: TestClient, headers: dict[str, str]) -> str:
    r = client.post(
        "/api/assignments",
        json={
            "course": "성인간호학실습",
            "title": "t",
            "instructions": "i",
            "goals": ["가", "나"],
            "mode": "demo",
        },
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_seeded_class_result_has_no_ai_signals_or_classmates(client: TestClient) -> None:
    body = client.post("/api/demo/seed").json()
    nursing = next(a for a in body["assignments"] if a["sample_id"] == "nursing-care")
    rows = [s for s in body["sessions"] if s["assignment_id"] == nursing["id"]]
    flagged = next(s for s in rows if s["status"] == "completed" and s["needs_check"])
    judge_all(client, flagged["id"], "not_explained", comment="다음에는 그래프를 짚어 말해 봐요.")
    put_results(client, nursing["id"], released=True, show={"score": True})

    out = result(client, flagged["id"])
    assert out["status"] == "ready"
    text = json.dumps(out, ensure_ascii=False)
    report = client.get(f"/api/sessions/{flagged['id']}/report").json()
    assert report["integrity"]["needs_check"] is True
    for item in report["items"]:
        assert item["summary"] not in text
        for signal in item["signals"]:
            assert signal["label_ko"] not in text and signal["detail_ko"] not in text
    for reason in report["integrity"]["reasons"]:
        assert reason not in text
    assert "대면 확인" not in text
    others = {s["student_name"] for s in rows} - {flagged["student_name"]}
    assert not [name for name in others if name in text]
    completed = [s for s in rows if s["status"] == "completed"]
    assert out["score"]["total"] == len(completed)
    assert out["professor_name"]  # 시드가 교수 프로필을 채운다
