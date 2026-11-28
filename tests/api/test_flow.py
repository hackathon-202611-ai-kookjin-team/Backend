"""fake 모드 전체 흐름 E2E: 샘플 → 질문 3개 → 턴 답변(모호한 답 → 꼬리질문 2개) → 재녹음 한도
→ 탭 → 완료 → 리포트(근거·신호·타임라인·녹음) → 교수 판정·대면 확인."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.infrastructure.pdf_fixture import build_pdf

PROBLEM = "application/problem+json"


def make_client(**overrides: Any) -> TestClient:
    options: dict[str, Any] = {"usage_ledger_path": "", "store": "memory", **overrides}
    settings = Settings(
        ai_mode="fake",
        anthropic_api_key=None,
        openai_api_key=None,
        log_level="WARNING",
        **options,
    )
    return TestClient(create_app(settings))


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def start(client: TestClient, **extra: Any) -> dict[str, Any]:
    body = {
        "student_name": "홍길동",
        "source": {"kind": "sample", "sample_id": "word-count"},
    } | extra
    response = client.post("/api/sessions", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def answer(
    client: TestClient,
    session_id: str,
    qid: str,
    turn_id: str,
    *,
    text: str | None = None,
    audio: bytes | None = None,
    duration: float = 20,
    telemetry: dict[str, Any] | None = None,
) -> Any:
    data: dict[str, Any] = {"duration_sec": str(duration)}
    if text is not None:
        data["transcript"] = text
    for key, value in (telemetry or {}).items():
        data[key] = json.dumps(value) if isinstance(value, list) else str(value)
    files = {"audio": ("answer.webm", audio, "audio/webm;codecs=opus")} if audio else None
    return client.post(
        f"/api/sessions/{session_id}/questions/{qid}/turns/{turn_id}/answer", data=data, files=files
    )


CONCRETE = "음, 딕셔너리는 해시라서요, 키로 바로 찾을 수 있어요. 리스트면 하나씩 봐야 하거든요."
TELEMETRY = {
    "shown_at_ms": 1_700_000_000_000,
    "record_started_ms": 1_700_000_000_040,
    "speech_onset_ms": 1_700_000_001_800,
    "speech_segments": [
        [1_700_000_001_800, 1_700_000_004_000],
        [1_700_000_005_000, 1_700_000_009_000],
    ],
    "visibility_events": [],
}


def test_meta_endpoints(client: TestClient) -> None:
    health = client.get("/api/health").json()
    assert health["status"] == "ok"
    assert health["ai"]["question_generator"] == "fake"
    assert health["typed_answers_allowed"] == {"live": True, "demo": True}
    samples = client.get("/api/samples").json()
    ids = [s["id"] for s in samples]
    assert "word-count" in ids and "sleep-report" not in ids
    assert {s["kind"] for s in samples} <= {"code", "pages"}
    majors = {s["id"]: s["major"] for s in samples}
    assert majors["word-count"] == "컴퓨터공학"
    if "nursing-care" in majors:
        assert majors["nursing-care"] == "간호학"


def test_full_student_and_professor_flow(client: TestClient) -> None:
    session = start(client)
    sid = session["id"]
    assert session["status"] == "in_progress"
    assert session["rules"]["main_time_limit_sec"] == 90
    assert session["rules"]["follow_up_time_limit_sec"] == 60
    assert len(session["questions"]) == 3
    raw = json.dumps(session, ensure_ascii=False)
    assert '"correct"' not in raw and '"signals"' not in raw  # 학생 응답에 정답·신호 없음
    q1, q2, q3 = session["questions"]
    for q in session["questions"]:
        assert q["anchor"]["kind"] == "code"
        assert q["anchor"]["snippet_lines"]
        assert q["tap_task"]["choices"] and not q["tap_task"]["done"]
        assert len(q["topic"]) <= 15
        assert q["current_turn_id"] == q["turns"][0]["id"]

    # Q1: 구체적인 본 답변 → 필수 꼬리질문 1개(학생 말 인용) → 구체적인 꼬리 답 → 끝
    r = answer(client, sid, q1["id"], q1["turns"][0]["id"], text=CONCRETE, telemetry=TELEMETRY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["attempt"] == 1 and body["rerecords_left"] == 1
    follow = body["next_turn"]
    assert follow["kind"] == "follow_up" and follow["time_limit_sec"] == 60
    assert "'" in follow["prompt"]  # 학생 말을 인용한 꼬리질문
    assert not body["question_done"]
    r = answer(client, sid, q1["id"], follow["id"], text=CONCRETE)
    if r.json()["next_turn"]:  # 질문 개념과 안 맞는 답이면 꼬리질문 2가 붙을 수 있다
        r = answer(client, sid, q1["id"], r.json()["next_turn"]["id"], text=CONCRETE)
    assert r.json()["question_done"] and r.json()["next_question_id"] == q2["id"]

    # 다음 질문은 앞 질문을 끝낸 뒤에만
    early = answer(client, sid, q3["id"], q3["turns"][0]["id"], text=CONCRETE)
    assert early.status_code == 409 and early.json()["code"] == "QUESTION_OUT_OF_ORDER"

    # Q2: 모호한 답 → 꼬리 1 → 또 모호 → 꼬리 2 → 끝(최대 2개)
    r = answer(client, sid, q2["id"], q2["turns"][0]["id"], text="그냥 빨라서요")
    f1 = r.json()["next_turn"]
    r = answer(client, sid, q2["id"], f1["id"], text="음 그냥요 잘 모르겠어요")
    f2 = r.json()["next_turn"]
    # 모르겠다는 답에는 캐묻지 않고 범위를 좁혀 다시 권한다
    assert f2 is not None and f2["prompt"].startswith("괜찮아요")
    r = answer(client, sid, q2["id"], f2["id"], text="아마 그냥 빨라서요")
    assert r.json()["next_turn"] is None and r.json()["question_done"]

    # Q3: 음성 답변 + 재녹음 1회 → 두 번째 재녹음은 거절
    main_id = q3["turns"][0]["id"]
    r = answer(client, sid, q3["id"], main_id, audio=b"\x1aE\xdf\xa3fake-webm", telemetry=TELEMETRY)
    assert r.status_code == 200, r.text
    assert r.json()["transcript"]  # fake 음성 인식 결과
    r = answer(client, sid, q3["id"], main_id, audio=b"\x1aE\xdf\xa3retake")
    assert r.json()["attempt"] == 2 and r.json()["rerecords_left"] == 0
    follow3 = r.json()["next_turn"]
    again = answer(client, sid, q3["id"], main_id, audio=b"\x1aE\xdf\xa3third")
    assert again.status_code == 409
    assert again.headers["content-type"].startswith(PROBLEM)
    problem = again.json()
    assert problem["code"] == "RERECORD_LIMIT_EXCEEDED"
    assert problem["message"] == "다시 녹음은 질문마다 한 번만 할 수 있어요."
    too_long = answer(client, sid, q3["id"], follow3["id"], text=CONCRETE, duration=70)
    assert too_long.status_code == 422 and too_long.json()["code"] == "ANSWER_TOO_LONG"
    r = answer(client, sid, q3["id"], follow3["id"], text=CONCRETE, duration=12)
    if r.json()["next_turn"]:
        answer(client, sid, q3["id"], r.json()["next_turn"]["id"], text=CONCRETE)

    # 탭 과제(질문당 1번)
    choices = [c["id"] for c in q1["tap_task"]["choices"]]
    tap = client.post(
        f"/api/sessions/{sid}/questions/{q1['id']}/tap",
        json={"selected": choices[0], "elapsed_ms": 3_100},
    )
    assert tap.status_code == 200 and tap.json() == {"question_id": q1["id"], "recorded": True}
    dup = client.post(
        f"/api/sessions/{sid}/questions/{q1['id']}/tap",
        json={"selected": [choices[0]], "elapsed_ms": 10},
    )
    assert dup.json()["code"] == "TAP_ALREADY_RECORDED"

    # 새로고침 복구용 상태
    state = client.get(f"/api/sessions/{sid}").json()
    assert state["can_complete"] and state["progress"] == {"done": 3, "total": 3}
    assert state["questions"][0]["tap_task"]["done"]
    assert "signals" not in json.dumps(state)

    # 리포트는 완료 전에는 없음 → 완료(학생 응답엔 리포트 본문 없음) → 교수용 리포트
    assert client.get(f"/api/sessions/{sid}/report").json()["code"] == "REPORT_NOT_READY"
    done = client.post(f"/api/sessions/{sid}/complete")
    assert done.json() == {"session_id": sid, "status": "completed", "report_ready": True}
    report = client.get(f"/api/sessions/{sid}/report").json()
    assert report["disclaimer"] == "AI는 근거만 제시합니다. 최종 판단은 교수님이 합니다."
    assert sum(report["overall"].values()) == 3
    assert isinstance(report["integrity"]["needs_check"], bool)
    item1, item2, item3 = report["items"]
    assert item1["verdict"] in {"understood", "partial", "not_explained"}
    assert item1["verdict_label_ko"] in {"이해함", "부분 이해", "설명 못함"}
    assert item1["professor_verdict"] is None
    assert item1["concepts_unasked"] == []  # 묻지 않은 것(참고)은 빠진 것과 따로 나간다
    assert item1["tap"]["done"] and item1["tap"]["correct"]
    assert item1["answer_audio_url"] is None  # 타이핑 답변은 녹음이 없다
    timeline = item1["turns"][0]["attempts"][0]["timeline"]
    assert timeline["shown_at_ms"] == 0 and timeline["speech_onset_ms"] == 1_800
    assert timeline["speech_segments"][0] == [1_800, 4_000]
    assert len(item2["turns"]) == 3
    main3 = item3["turns"][0]
    assert [a["number"] for a in main3["attempts"]] == [1, 2]
    assert main3["attempts"][1]["label"] == "질문을 이미 본 뒤 다시 녹음"
    assert main3["attempts"][1]["is_counted"] and not main3["attempts"][0]["is_counted"]
    assert "rerecorded" in {s["code"] for s in item3["signals"]}
    audio_url = item3["answer_audio_url"]
    assert audio_url.endswith("?attempt=2")
    audio = client.get(audio_url)
    assert audio.status_code == 200 and audio.content == b"\x1aE\xdf\xa3retake"
    assert audio.headers["content-type"].startswith("audio/webm")
    first_take = client.get(main3["attempts"][0]["audio_url"])
    assert first_take.content == b"\x1aE\xdf\xa3fake-webm"

    # 교수 판정(AI 판정은 그대로) · 목록 · 대면 확인
    judged = client.put(
        f"/api/sessions/{sid}/questions/{q1['id']}/judgment", json={"verdict": "partial"}
    )
    assert judged.json()["professor_verdict"] == "partial" and judged.json()["reviewed_count"] == 1
    rows = client.get("/api/sessions").json()
    row = next(r for r in rows if r["id"] == sid)
    assert row["reviewed_count"] == 1
    assert row["verdict_counts"] == report["overall"]
    assert row["needs_check"] == report["integrity"]["needs_check"]
    assert [q["anchor_label"] for q in row["questions"]] == [
        i["anchor"]["label"] for i in report["items"]
    ]
    assert row["questions"][0]["professor_verdict"] == "partial"
    assert row["questions"][0]["ai_verdict"] == item1["verdict"]
    assert (
        client.get(f"/api/sessions/{sid}/report").json()["items"][0]["verdict"] == item1["verdict"]
    )
    cleared = client.put(
        f"/api/sessions/{sid}/questions/{q1['id']}/judgment", json={"verdict": None}
    )
    assert cleared.json()["reviewed_count"] == 0
    check = client.post(
        f"/api/sessions/{sid}/check", json={"status": "scheduled", "note": "금요일 3시"}
    )
    assert check.json()["status"] == "scheduled"
    assert client.get("/api/sessions").json()[0]["face_check_status"] == "scheduled"

    # 완료된 세션은 더 답할 수 없다
    late = answer(client, sid, q1["id"], q1["turns"][0]["id"], text=CONCRETE)
    assert late.json()["code"] == "SESSION_COMPLETED"


def test_demo_seed_shows_honest_vs_relayed_contrast(client: TestClient) -> None:
    rows = client.post("/api/demo/seed").json()["sessions"]
    honest, relayed = rows[0], rows[1]  # 코드 과제가 먼저: 김민준, 이서연(낭독 대본)
    # 이름에는 꼬리표가 없다(#17) — 낭독 대본이라는 것은 신호로만 드러난다
    assert (honest["student_name"], relayed["student_name"]) == ("김민준", "이서연")
    assert honest["needs_check"] is False
    assert relayed["needs_check"] is True
    report = client.get(f"/api/sessions/{relayed['id']}/report").json()
    assert report["integrity"]["label"] == "대면 확인 권장"
    codes = {s["code"] for item in report["items"] for s in item["signals"]}
    assert {"slow_onset", "written_style", "followup_drop", "fluent_after_silence"} <= codes
    text = json.dumps(report, ensure_ascii=False)
    assert "부정행위" not in text


def test_relayed_scenario_via_name_marker_in_demo_mode(client: TestClient) -> None:
    session = start(client, student_name="박지훈 (시연-낭독)", mode="demo")
    assert session["scenario"] == "relayed"
    assert session["typed_answers_allowed"] is True


def test_pdf_upload_starts_a_pages_session(client: TestClient) -> None:
    pdf = build_pdf(
        [
            [
                "Sleep and grades of 120 students were compared over one semester.",
                "",
                "Students who slept seven hours scored 3.8 because memory consolidates during sleep.",
            ],
            ["However the causal direction may be reversed, so an experiment is needed."],
        ]
    )
    response = client.post(
        "/api/sessions",
        data={"student_name": "김하늘", "mode": "demo"},
        files={"file": ("report.pdf", pdf, "application/pdf")},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["submission"]["source_kind"] == "pdf"
    assert body["submission"]["material"] == "pages"
    assert {q["anchor"]["kind"] for q in body["questions"]} == {"region"}
    sheets = client.get(f"/api/sessions/{body['id']}/submission").json()["sheets"]
    assert [s["page"] for s in sheets] == [1, 2]


def test_typed_answers_blocked_when_fallback_disabled() -> None:
    with make_client(typed_fallback=False) as c:
        session = start(c)
        q = session["questions"][0]
        assert session["typed_answers_allowed"] is False
        r = answer(c, session["id"], q["id"], q["turns"][0]["id"], text="붙여넣은 답")
        assert r.status_code == 403
        assert r.json()["code"] == "TYPED_ANSWER_NOT_ALLOWED"


def test_errors_are_problem_details(client: TestClient) -> None:
    missing = client.get("/api/sessions/nope")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith(PROBLEM)
    assert missing.json()["code"] == "SESSION_NOT_FOUND"
    assert missing.json()["message"] == "확인 세션을 찾을 수 없어요."
    invalid = client.post("/api/sessions", json={"student_name": "a", "source": {"kind": "notion"}})
    assert invalid.status_code == 422 and invalid.json()["code"] == "VALIDATION_ERROR"
    unknown = client.post(
        "/api/sessions", json={"student_name": "a", "source": {"kind": "sample", "sample_id": "x"}}
    )
    assert unknown.status_code == 404 and unknown.json()["code"] == "SOURCE_NOT_FOUND"
    session = start(client)
    q = session["questions"][0]
    bad = answer(
        c := client,
        session["id"],
        q["id"],
        q["turns"][0]["id"],
        text=CONCRETE,
        telemetry={"speech_segments": [[5, 1]]},
    )
    assert bad.status_code == 422 and bad.json()["code"] == "INVALID_TELEMETRY"
    both = c.post(
        f"/api/sessions/{session['id']}/questions/{q['id']}/turns/{q['turns'][0]['id']}/answer",
        data={"duration_sec": "10"},
    )
    assert both.json()["code"] == "INVALID_ANSWER_INPUT"


def test_submission_body_matches_question_anchors(client: TestClient) -> None:
    """질문이 짚은 곳은 본문 안에 실제로 있어야 한다(종이 위에 표시할 수 있어야 한다)."""
    doc = start(client, source={"kind": "sample", "sample_id": "sleep-report"})
    body = client.get(f"/api/sessions/{doc['id']}/submission").json()
    assert body["material"] == "document" and body["files"] == []
    assert [p["page"] for p in body["pages"]] == [1, 2]
    for q in doc["questions"]:
        page = next(p for p in body["pages"] if p["page"] == q["anchor"]["page"])
        para = next(x for x in page["paragraphs"] if x["paragraph"] == q["anchor"]["paragraph"])
        assert para["text"].startswith(q["anchor"]["excerpt"].rstrip("…"))

    code = start(client)
    body = client.get(f"/api/sessions/{code['id']}/submission").json()
    assert body["material"] == "code" and body["pages"] == []
    assert [f["path"] for f in body["files"]] == ["word_count.py"]
    for q in code["questions"]:
        file = next(f for f in body["files"] if f["path"] == q["anchor"]["path"])
        line = file["lines"][q["anchor"]["highlight_line"] - file["first_line"]]
        shown = next(
            x for x in q["anchor"]["snippet_lines"] if x["number"] == q["anchor"]["highlight_line"]
        )
        assert line == shown["text"]


def test_session_list_carries_paper_outline_without_text(client: TestClient) -> None:
    """목록에는 종이 윤곽(길이와 짚은 자리)만 있고 본문 글자는 없다."""
    doc = start(client, source={"kind": "sample", "sample_id": "sleep-report"})
    code = start(client)
    rows = {row["id"]: row for row in client.get("/api/sessions").json()}
    paper = rows[doc["id"]]["paper"]
    assert paper["material"] == "document" and [len(p) for p in paper["pages"]] == [3, 3]
    assert {m["question_id"] for m in paper["marks"]} == {q["id"] for q in doc["questions"]}
    for mark in paper["marks"]:
        anchor = next(q["anchor"] for q in doc["questions"] if q["id"] == mark["question_id"])
        assert (mark["page"], mark["start"]) == (anchor["page"] - 1, anchor["paragraph"] - 1)
    paper = rows[code["id"]]["paper"]
    assert paper["material"] == "code" and len(paper["pages"]) == len(paper["indents"]) == 1
    for mark in paper["marks"]:
        anchor = next(q["anchor"] for q in code["questions"] if q["id"] == mark["question_id"])
        assert mark["start"] == anchor["line_start"] - 1
    assert "수면" not in json.dumps(rows[doc["id"]]["paper"], ensure_ascii=False)


def test_real_exam_mode_never_opens_typing_just_because_a_key_is_missing() -> None:
    """실제 시험(AI_MODE=live)은 음성 인식 키가 없어도 타이핑이 열리지 않는다(#4)."""
    live = {"usage_ledger_path": "", "store": "memory", "log_level": "WARNING"}
    settings = Settings(ai_mode="live", anthropic_api_key=None, openai_api_key=None, **live)  # type: ignore[arg-type]
    with TestClient(create_app(settings)) as c:
        health = c.get("/api/health").json()
        assert health["typed_answers_allowed"] == {"live": False, "demo": True}
        assert any("음성 인식 미설정" in w for w in health["warnings"])
        session = start(c)  # live 세션
        assert session["typed_answers_allowed"] is False
        q = session["questions"][0]
        typed = answer(c, session["id"], q["id"], q["turns"][0]["id"], text="붙여 넣은 답")
        assert typed.status_code == 403 and typed.json()["code"] == "TYPED_ANSWER_NOT_ALLOWED"
        # 서버 음성 인식이 없으니 브라우저 받아쓰기가 글자다: 없으면 지어내지 않고 다시 녹음하게 한다
        url = (
            f"/api/sessions/{session['id']}/questions/{q['id']}/turns/{q['turns'][0]['id']}/answer"
        )
        files = {"audio": ("a.webm", b"\x1aE\xdf\xa3webm", "audio/webm")}
        silent = c.post(url, data={"duration_sec": "10"}, files=files)
        assert silent.status_code == 422 and silent.json()["code"] == "EMPTY_ANSWER"
        heard = c.post(
            url,
            data={"duration_sec": "10", "device_transcript": "단어를 정규화해서 세요."},
            files=files,
        )
        assert heard.status_code == 200 and heard.json()["transcript"].startswith("단어를 정규화")
    opened = Settings(
        ai_mode="live",
        anthropic_api_key=None,
        openai_api_key=None,
        typed_fallback=True,
        **live,  # type: ignore[arg-type]
    )
    with TestClient(create_app(opened)) as c:
        health = c.get("/api/health").json()
        assert health["typed_answers_allowed"]["live"] is True  # 명시했을 때만 열린다
        assert any("타이핑 답변 허용" in w for w in health["warnings"])


def test_answer_with_the_same_client_attempt_id_is_replayed_not_rerecorded(
    client: TestClient,
) -> None:
    session = start(client, mode="demo")
    q = session["questions"][0]
    url = f"/api/sessions/{session['id']}/questions/{q['id']}/turns/{q['turns'][0]['id']}/answer"
    body = {
        "duration_sec": "20",
        "transcript": "단어를 정규화해서 세요.",
        "client_attempt_id": "rec-1",
    }
    first = client.post(url, data=body)
    again = client.post(url, data=body)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert again.json()["attempt"] == 1 and again.json()["rerecords_left"] == 1
    new = client.post(url, data=body | {"client_attempt_id": "rec-2"})
    assert new.json()["attempt"] == 2 and new.json()["rerecords_left"] == 0
