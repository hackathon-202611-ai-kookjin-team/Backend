"""넘겨줘 시연 데이터(sample_data/handover_demo) 검사.

demo.json의 형식·참조, 질문 배분, 꼬리질문 인용, 문장 근거(숫자·부서명·사람), 후임자 대본,
그리고 질문이 짚는 문장이 PDF의 그 쪽에 실제로 있는지를 확인한다. 네트워크·LibreOffice 없이 돈다.
"""

from __future__ import annotations

import json
import re
import zipfile
from collections import Counter
from functools import cache
from itertools import pairwise
from typing import Any

import pytest
from pypdf import PdfReader

from app.domain.grounding import contains, extract_claims, has_number
from app.infrastructure.sources.samples import SAMPLE_DATA_DIR

DEMO_DIR = SAMPLE_DATA_DIR / "handover_demo"

KINDS = {"exception", "people", "schedule", "mistake", "practice"}
SECTIONS = {"procedure", "exceptions", "people", "schedule", "mistakes"}
# SPEC 6-2 표의 낱말 규칙(대본 대역이 꼬리질문을 내는 근거).
FOLLOW_UP_TRIGGERS = ("보통은", "대체로", "그때그때", "거기", "그분", "담당자한테", "조심해야 해요")
# 문장에 나오면 근거 답에도 있어야 하는 부서·직책·사람 이름(SPEC 6-3).
NAMED_TERMS = (
    "건축과",
    "건설과",
    "위생과",
    "교통행정과",
    "세무과",
    "건축지도팀",
    "식품위생팀",
    "주차관리팀",
    "도로관리팀",
    "세외수입팀",
    "건축안전센터",
    "국민신문고",
    "팀장",
    "과장",
    "주무관",
    "서지호",
    "한도윤",
)
LIVE_ANSWER = "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요."
DAY_COUNTS = {1: 4, 2: 4, 3: 4, 4: 3}

TOP_KEYS = {
    "version",
    "title",
    "owner_name",
    "departure_in_days",
    "questions_per_day",
    "documents",
    "tasks",
    "questions",
    "answers",
    "sentences",
    "live",
    "successor",
    "successor_forward_example",
}


@cache
def demo() -> dict[str, Any]:
    data: dict[str, Any] = json.loads((DEMO_DIR / "demo.json").read_text(encoding="utf-8"))
    return data


@cache
def pdf_pages(file: str) -> tuple[str, ...]:
    reader = PdfReader(DEMO_DIR / file)
    return tuple(page.extract_text() or "" for page in reader.pages)


def documents() -> dict[str, dict[str, Any]]:
    return {d["key"]: d for d in demo()["documents"]}


def questions() -> dict[str, dict[str, Any]]:
    return {q["key"]: q for q in demo()["questions"]}


def turns_by_question() -> dict[str, list[dict[str, Any]]]:
    turns = {a["question"]: a["turns"] for a in demo()["answers"]}
    turns.update({live["question"]: live["turns"] for live in demo()["live"]})
    return turns


def all_sentences() -> list[dict[str, Any]]:
    live = [s for item in demo()["live"] for s in item["sentences"]]
    return [*demo()["sentences"], *live]


def anchor_text(anchor: dict[str, Any]) -> str:
    pages = pdf_pages(documents()[anchor["document"]]["file"])
    return pages[anchor["page"] - 1]


def quoted(prompt: str) -> list[str]:
    return re.findall(r"'([^']+)'", prompt)


def basis_text(sentence: dict[str, Any]) -> str:
    turns = turns_by_question()
    return "\n".join(turns[b["question"]][b["turn"]]["transcript"] for b in sentence["basis"])


# ── 형식과 참조 ─────────────────────────────────────────────────────────


def test_top_level_and_item_keys() -> None:
    data = demo()
    assert set(data) == TOP_KEYS
    assert data["version"] == 1
    assert data["departure_in_days"] > max(DAY_COUNTS) + 3
    assert all(set(d) == {"key", "file", "name", "kind"} for d in data["documents"])
    assert {d["kind"] for d in data["documents"]} == {"duty_table", "manual"}
    assert all(set(t) == {"key", "name"} for t in data["tasks"])
    for q in data["questions"]:
        assert set(q) == {"key", "task", "kind", "day", "prompt", "anchor"}, q["key"]
        assert q["anchor"] is None or set(q["anchor"]) == {"document", "page", "excerpt"}
    for answer in [*data["answers"], *data["live"]]:
        assert set(answer["turns"][0]) == {"transcript"}
        assert all(set(t) == {"prompt", "quote", "transcript"} for t in answer["turns"][1:])
        assert len(answer["turns"]) <= 3, "꼬리질문은 질문당 최대 2회"
    assert all(set(a) == {"question", "turns"} for a in data["answers"])
    assert all(set(item) == {"question", "turns", "sentences"} for item in data["live"])
    for s in all_sentences():
        assert set(s) == {"key", "task", "section", "text", "basis"}, s["key"]
        assert s["basis"] and all(set(b) == {"question", "turn", "quote"} for b in s["basis"])
    assert all(set(x) == {"ask", "match", "answer", "sentences"} for x in data["successor"])
    assert isinstance(data["successor_forward_example"], str)


def test_keys_are_unique_and_references_exist() -> None:
    data = demo()
    for items in (data["documents"], data["tasks"], data["questions"], all_sentences()):
        keys = [item["key"] for item in items]
        assert len(keys) == len(set(keys)), keys
    for doc in data["documents"]:
        assert (DEMO_DIR / doc["file"]).is_file(), doc["file"]
    task_keys = {t["key"] for t in data["tasks"]}
    qs = questions()
    for q in data["questions"]:
        assert q["task"] in task_keys
        assert q["kind"] in KINDS
        if q["anchor"]:
            assert q["anchor"]["document"] in documents()
    answered = [a["question"] for a in data["answers"]]
    live = [item["question"] for item in data["live"]]
    assert len(set(answered + live)) == len(answered) + len(live)
    assert all(key in qs for key in answered + live)
    turns = turns_by_question()
    for s in all_sentences():
        assert s["task"] in task_keys
        assert s["section"] in SECTIONS
        for b in s["basis"]:
            assert b["question"] in turns, s["key"]
            assert 0 <= b["turn"] < len(turns[b["question"]]), s["key"]
            assert qs[b["question"]]["task"] == s["task"], s["key"]
    for item in data["live"]:
        assert all(b["question"] == item["question"] for s in item["sentences"] for b in s["basis"])
    sentence_keys = {s["key"] for s in all_sentences()}
    for x in data["successor"]:
        assert x["sentences"] and set(x["sentences"]) <= sentence_keys, x["ask"]


# ── 질문 배분 ───────────────────────────────────────────────────────────


def test_each_task_has_one_question_of_every_kind() -> None:
    data = demo()
    assert len(data["tasks"]) == 3
    assert len(data["questions"]) == 15
    for task in data["tasks"]:
        kinds = [q["kind"] for q in data["questions"] if q["task"] == task["key"]]
        assert sorted(kinds) == sorted(KINDS), task["key"]


def test_day_distribution_and_live_question() -> None:
    data = demo()
    days = [q["day"] for q in data["questions"]]
    assert Counter(days) == DAY_COUNTS
    assert days == sorted(days), "질문 배열은 날짜 순서"
    assert max(DAY_COUNTS.values()) <= data["questions_per_day"]
    answered = {a["question"] for a in data["answers"]}
    assert answered == {q["key"] for q in data["questions"] if q["day"] <= 2}

    first_day3 = next(q for q in data["questions"] if q["day"] == 3)
    live = data["live"][0]
    assert live["question"] == first_day3["key"]
    assert first_day3["task"] == data["tasks"][0]["key"]
    assert first_day3["kind"] == "exception"
    assert live["turns"][0]["transcript"] == LIVE_ANSWER
    assert live["turns"][1]["quote"] == "보통은"


# ── 문서와 앵커 ─────────────────────────────────────────────────────────


def test_documents_render_expected_pages() -> None:
    docs = documents()
    assert len(pdf_pages(docs["duty"]["file"])) == 1
    assert 2 <= len(pdf_pages(docs["manual"]["file"])) <= 3
    duty_text = pdf_pages(docs["duty"]["file"])[0]
    for task in demo()["tasks"]:
        assert contains(duty_text, task["name"]), task["name"]


def test_duty_table_docx_has_same_tasks() -> None:
    with zipfile.ZipFile(DEMO_DIR / "업무분장표.docx") as docx:
        xml = docx.read("word/document.xml").decode("utf-8")
    text = re.sub(r"<[^>]+>", "", xml)
    for task in demo()["tasks"]:
        assert contains(text, task["name"]), task["name"]


def test_anchor_excerpts_are_on_their_page() -> None:
    for q in demo()["questions"]:
        anchor = q["anchor"]
        if anchor is None:
            continue
        pages = pdf_pages(documents()[anchor["document"]]["file"])
        assert 1 <= anchor["page"] <= len(pages), q["key"]
        assert contains(anchor_text(anchor), anchor["excerpt"]), q["key"]


def test_question_prompts_quote_and_number_only_the_document() -> None:
    for q in demo()["questions"]:
        assert q["anchor"] is not None, q["key"]
        page = anchor_text(q["anchor"])
        for phrase in quoted(q["prompt"]):
            assert contains(page, phrase), (q["key"], phrase)
        for number in extract_claims(q["prompt"]).numbers:
            assert has_number(page, number), (q["key"], number)
        assert "왜 그렇게" not in q["prompt"], "탓하는 말투 금지"


# ── 답과 꼬리질문 ───────────────────────────────────────────────────────


def test_follow_ups_quote_the_previous_turn() -> None:
    with_follow_up = 0
    for answer in [*demo()["answers"], *demo()["live"]]:
        turns = answer["turns"]
        with_follow_up += len(turns) > 1
        for prev, turn in pairwise(turns):
            assert turn["quote"] in prev["transcript"], answer["question"]
            assert turn["quote"] in FOLLOW_UP_TRIGGERS, turn["quote"]
            assert f"'{turn['quote']}'" in turn["prompt"], answer["question"]
            assert "왜 그렇게" not in turn["prompt"]
    pre_answered = sum(len(a["turns"]) > 1 for a in demo()["answers"])
    assert pre_answered >= 3
    assert with_follow_up == pre_answered + len(demo()["live"])


def test_no_personal_contact_data() -> None:
    raw = (DEMO_DIR / "demo.json").read_text(encoding="utf-8")
    assert not re.search(r"\d{2,3}-\d{3,4}-\d{4}", raw), "전화번호"
    assert not re.search(r"[\w.+-]+@[\w-]+\.\w+", raw), "이메일"
    assert not re.search(r"\d{6}-\d{7}", raw), "주민등록번호"


# ── 인수인계서 문장 ─────────────────────────────────────────────────────


def test_sentence_basis_quotes_and_claims_are_grounded() -> None:
    turns = turns_by_question()
    for s in all_sentences():
        for b in s["basis"]:
            assert b["quote"] in turns[b["question"]][b["turn"]]["transcript"], s["key"]
        source = basis_text(s)
        claims = extract_claims(s["text"])
        for number in claims.numbers:
            assert has_number(source, number), (s["key"], number)
        for phrase in claims.quoted:
            assert contains(source, phrase), (s["key"], phrase)
        for term in NAMED_TERMS:
            if term in s["text"]:
                assert term in source, (s["key"], term)


def test_sections_spread_and_gaps_remain() -> None:
    data = demo()
    assert {s["section"] for s in all_sentences()} == SECTIONS
    live_tasks = {s["task"] for item in data["live"] for s in item["sentences"]}
    for task in data["tasks"]:
        filled = {s["section"] for s in all_sentences() if s["task"] == task["key"]}
        assert filled, task["key"]
        assert filled != SECTIONS, f"{task['key']}: 빈 칸 경고가 보일 칸이 남아야 한다"
    # 시연 질문의 예외 칸은 미리 채워 두지 않는다(그 자리에서 답해야 채워진다).
    for task in live_tasks:
        pre = {s["section"] for s in data["sentences"] if s["task"] == task}
        assert "exceptions" not in pre


# ── 후임자 대본 ─────────────────────────────────────────────────────────


def test_successor_script() -> None:
    data = demo()
    by_key = {s["key"]: s for s in all_sentences()}
    live_keys = {s["key"] for item in data["live"] for s in item["sentences"]}
    assert len(data["successor"]) >= 2
    for x in data["successor"]:
        assert x["match"] and all(word in x["ask"] for word in x["match"]), x["ask"]
        source = "\n".join(by_key[key]["text"] for key in x["sentences"])
        for number in extract_claims(x["answer"]).numbers:
            assert has_number(source, number), (x["ask"], number)
        for term in NAMED_TERMS:
            if term in x["answer"]:
                assert term in source, (x["ask"], term)
    assert any(set(x["sentences"]) & live_keys for x in data["successor"])
    assert any(not set(x["sentences"]) & live_keys for x in data["successor"])

    forward = data["successor_forward_example"]
    assert forward.strip()
    assert not any(all(word in forward for word in x["match"]) for x in data["successor"])


@pytest.mark.parametrize("name", ["처리지침.html", "업무분장표.html"])
def test_source_html_is_kept(name: str) -> None:
    assert (DEMO_DIR / "source" / name).is_file()
