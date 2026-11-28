"""넘겨줘 근거 검사: 인수인계서 문장·꼬리질문·후임자 답에 근거 밖 사실이 없는지(SPEC 6-2·6-3·6-7)."""

from __future__ import annotations

import json
from functools import cache
from itertools import pairwise
from typing import Any

import pytest

from app.domain.grounding import (
    extract_date_terms,
    extract_organizations,
    extract_titled_names,
    extract_titles,
    handover_follow_up_problems,
    handover_sentence_problems,
    successor_answer_problems,
)
from app.infrastructure.sources.samples import SAMPLE_DATA_DIR

ANSWER = "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요."
PEOPLE = "건축지도팀 서지호 팀장님이요. 팀장님이 안 되는 날은 같은 팀 시설 주무관이랑 나가요."


# ── 뽑기 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("위생과 식품위생팀 주무관과 협의한다.", ["위생과 식품위생팀"]),
        ("주차장을 막은 건은 교통행정과 주차관리팀에 묻는다.", ["교통행정과 주차관리팀"]),
        ("보통 건축과로 보내지만 도로를 점용하면 건설과로 넘긴다.", ["건축과", "건설과"]),
        ("세무과 세외수입팀과 협의하고 세무과에서 확인한다.", ["세무과 세외수입팀", "세무과"]),
        ("구조가 의심되면 건축안전센터에 연락한다.", ["건축안전센터"]),
        ("경찰청과 구청에 알리고 보건소, 감사실, 사업소에도 보낸다.", None),
        ("도로 점용 민원은 교통과로, 안전 문제는 안전과로 넘긴다.", ["교통과", "안전과"]),
    ],
)
def test_organizations_are_extracted(text: str, expected: list[str] | None) -> None:
    found = extract_organizations(text)
    if expected is None:
        assert found == ["경찰청", "구청", "보건소", "감사실", "사업소"]
    else:
        assert found == expected


@pytest.mark.parametrize(
    "text",
    [
        "보통은 결과가 좋고 효과도 크다.",
        "관계 부서와 협의한 결과를 회신한다.",
        "처리결과와 점검결과를 정리한다.",
        "감경 신청서를 받아 협조를 요청한다.",
        "장소와 주소를 확인하고 취소한다.",
        "숙박업소는 결국 사실 확인이 먼저다.",
        "처리하실 때 보내실 분께 알린다.",
        "인수인계 단계에서 통계를 맞춘다.",
        "회의실에서 같은 팀 다른팀 사람이랑 본다.",
        "이행강제금 부과는 기한을 초과하면 한다.",
        "팀장과 주무관과 같이 나간다.",
    ],
)
def test_common_words_are_not_organizations(text: str) -> None:
    assert extract_organizations(text) == []


def test_titles_and_titled_names() -> None:
    text = "주로 건축지도팀 서지호 팀장과 나가고, 안 되면 같은 팀 시설 주무관과 나간다."
    assert extract_titles(text) == ["팀장", "주무관"]
    assert extract_titled_names(text) == ["서지호"]
    assert extract_titles("건축과장님께 올리고 현장소장에게도 알린다.") == ["과장", "소장"]
    # 낱말 끝에 우연히 걸린 것·다른 뜻으로 쓴 것은 직책이 아니다
    assert extract_titles("주차장을 막은 건은 과장해서 말하지 않는다.") == []
    # 직함 앞이라도 이름이 아닌 말(어미·조직·흔한 말)은 사람으로 보지 않는다
    assert extract_titled_names("정리해 팀장에게 올리고 담당 주무관과 건축과 과장께 묻는다.") == []


def test_date_terms() -> None:
    assert extract_date_terms("매달 첫째 주 월요일에 정리하고 하루 이틀 비워 둔다.") == [
        "월요일",
        "첫째 주",
        "하루",
        "이틀",
    ]
    assert extract_date_terms("상반기에 한 달씩, 두 달까지, 세 번이나") == [
        "상반기",
        "한 달",
        "두 달",
        "세 번",
    ]
    assert extract_date_terms("한 주무관에게 한 번 더, 두 번째 줄") == []


# ── 인수인계서 문장 ─────────────────────────────────────────────────────


def test_grounded_sentence_passes() -> None:
    assert handover_sentence_problems("위반건축물 민원은 보통 건축과로 보낸다.", [ANSWER]) == []
    assert handover_sentence_problems("현장조사는 건축지도팀 서지호 팀장과 나간다.", [PEOPLE]) == []


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("민원은 3일 안에 건설과로 넘긴다.", "숫자 '3'"),
        ("민원은 매주 월요일에 건설과로 넘긴다.", "날짜·기간 '월요일'"),
        ("도로 점용 민원은 두 달 안에 건설과로 넘긴다.", "날짜·기간 '두 달'"),
        ("도로 점용 민원은 하반기에 건설과로 넘긴다.", "날짜·기간 '하반기'"),
        ("도로 점용 민원은 교통과로 넘긴다.", "부서 '교통과'"),
        ("도로 점용 민원은 건설과 도로관리팀으로 넘긴다.", "부서 '건설과 도로관리팀'"),
        ("도로 점용 민원은 건설과 과장에게 넘긴다.", "직책 '과장'"),
        ("도로 점용 민원은 '도로 점용 허가'를 본다.", "'도로 점용 허가'"),
        ("도로 점용 여부는 GIS로 확인한다.", "용어 'GIS'"),
    ],
)
def test_ungrounded_fact_in_sentence_is_a_problem(text: str, word: str) -> None:
    problems = handover_sentence_problems(text, [ANSWER])
    assert any(word in p for p in problems), problems


def test_person_with_title_must_be_in_basis() -> None:
    problems = handover_sentence_problems("현장조사는 건축지도팀 김민수 팀장과 나간다.", [PEOPLE])
    assert problems == ["문장의 사람 '김민수'이(가) 근거 답·문서에 없습니다"]


def test_org_pairing_must_be_in_basis() -> None:
    # 두 부서가 근거에 따로 있어도, 이어 붙인 묶음("세무과 도로관리팀")은 없는 관계다
    basis = ["세무과로 보내요. 애매하면 도로관리팀에 물어봐요."]
    assert handover_sentence_problems("세무과 도로관리팀에 묻는다.", basis) == [
        "문장의 부서 '세무과 도로관리팀'이(가) 근거 답·문서에 없습니다"
    ]
    assert handover_sentence_problems("세무과로 보내고 도로관리팀에 묻는다.", basis) == []


def test_spacing_and_particles_do_not_matter() -> None:
    assert handover_sentence_problems("도로를점용한경우는 건설과에 넘긴다.", [ANSWER]) == []
    assert handover_sentence_problems("민원은 보통 건축과에, 점용은 건설과가 본다.", [ANSWER]) == []
    basis = ["위생과식품위생팀 주무관이요."]
    assert handover_sentence_problems("위생과 식품위생팀 주무관과 협의한다.", basis) == []


def test_conjunction_gwa_is_not_a_missing_department() -> None:
    # "계약일과 위반 표기일" — 조사 "과"가 붙은 말. 앞말이 근거에 있으면 통과한다
    basis = ["매매 계약일이랑 위반 표기일을 비교해 봐요."]
    assert handover_sentence_problems("매매 계약일과 위반 표기일을 비교한다.", basis) == []
    assert handover_sentence_problems("매매 계약일과의 차이, 계약일과도 비교한다.", basis) == []
    assert handover_sentence_problems("건물대장과 위반 표기일을 비교한다.", basis) != []


def test_document_text_counts_as_basis() -> None:
    page = "접수 후 3일 이내 소관 부서로 이관한다."
    text = "민원은 3일 이내에 건설과로 넘긴다."
    assert handover_sentence_problems(text, [ANSWER]) != []
    assert handover_sentence_problems(text, [ANSWER], [page]) == []


# ── 꼬리질문 ────────────────────────────────────────────────────────────


def test_grounded_follow_up_passes() -> None:
    prompt = "'보통은'이라고 하셨는데, 건축과로 보내지 않은 때는 어떤 경우였나요?"
    assert handover_follow_up_problems(prompt, "보통은", ANSWER) == []


def test_follow_up_quote_must_be_in_last_answer() -> None:
    prompt = "'대체로'라고 하셨는데, 그렇지 않았던 때는 언제였나요?"
    problems = handover_follow_up_problems(prompt, "대체로", ANSWER)
    assert "전임자가 하지 않은 말 '대체로'을(를) 인용했습니다" in problems
    assert handover_follow_up_problems("어느 부서인가요?", "", ANSWER) == [
        "꼬리질문이 방금 한 말을 인용하지 않았습니다"
    ]


def test_follow_up_facts_must_be_in_answer_or_context() -> None:
    prompt = "'보통은'이라고 하셨는데, 도로관리팀에는 3일 안에 보내시나요?"
    problems = handover_follow_up_problems(prompt, "보통은", ANSWER)
    assert any("부서 '도로관리팀'" in p for p in problems)
    assert any("숫자 '3'" in p for p in problems)
    context = ["접수 후 3일 이내 소관 부서로 이관한다.", "애매하면 도로관리팀에 물어봐요."]
    assert handover_follow_up_problems(prompt, "보통은", ANSWER, context) == []


def test_follow_up_has_no_page_or_line_number() -> None:
    context = ["3쪽"]
    for prompt in (
        "'보통은'이라고 하셨는데, 3쪽에 적힌 것과 다른 때는요?",
        "'보통은'이라고 하셨는데, 3번째 줄과 다른 때는요?",
    ):
        problems = handover_follow_up_problems(prompt, "보통은", ANSWER, context)
        assert "꼬리질문에 쪽·줄 번호가 들어 있습니다(화면이 위치를 보여 줍니다)" in problems


def test_follow_up_does_not_give_the_answer() -> None:
    leading = "'보통은'이라고 하셨는데, 도로를 점용했기 때문이죠?"
    assert any("답을 미리" in p for p in handover_follow_up_problems(leading, "보통은", ANSWER))
    stated = "'보통은'이라고 하셨는데, 두 부서에 먼저 보내는 건 어떻게 정하세요?"
    assert any("답을 미리" in p for p in handover_follow_up_problems(stated, "보통은", ANSWER))


# ── 후임자 답 ───────────────────────────────────────────────────────────


def test_successor_answer_must_come_from_sentences() -> None:
    sentences = ["도로를 점용한 위반건축물 민원은 건설과로 이관한다."]
    assert successor_answer_problems("도로를 점용한 민원은 건설과로 이관합니다.", sentences) == []
    assert successor_answer_problems("건설과 도로관리팀으로 3일 안에 보내세요.", sentences) == [
        "답의 숫자 '3'이(가) 근거 문장에 없습니다",
        "답의 부서 '건설과 도로관리팀'이(가) 근거 문장에 없습니다",
    ]
    assert successor_answer_problems("건설과 김민수 주무관에게 물어보세요.", sentences) == [
        "답의 직책 '주무관'이(가) 근거 문장에 없습니다",
        "답의 사람 '김민수'이(가) 근거 문장에 없습니다",
    ]


# ── 실제 시연 데이터: 거짓 문제 0 ───────────────────────────────────────


@cache
def demo() -> dict[str, Any]:
    path = SAMPLE_DATA_DIR / "handover_demo" / "demo.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def demo_turns() -> dict[str, list[dict[str, Any]]]:
    turns = {a["question"]: a["turns"] for a in demo()["answers"]}
    turns.update({live["question"]: live["turns"] for live in demo()["live"]})
    return turns


def demo_sentences() -> list[dict[str, Any]]:
    return [*demo()["sentences"], *(s for live in demo()["live"] for s in live["sentences"])]


def test_demo_sentences_pass_with_their_basis() -> None:
    turns = demo_turns()
    for s in demo_sentences():
        basis = [turns[b["question"]][b["turn"]]["transcript"] for b in s["basis"]]
        assert handover_sentence_problems(s["text"], basis) == [], s["key"]


def test_demo_successor_answers_pass_with_their_sentences() -> None:
    by_key = {s["key"]: s["text"] for s in demo_sentences()}
    for x in demo()["successor"]:
        texts = [by_key[key] for key in x["sentences"]]
        assert successor_answer_problems(x["answer"], texts) == [], x["ask"]


def test_demo_follow_ups_pass() -> None:
    questions = {q["key"]: q for q in demo()["questions"]}
    for key, turns in demo_turns().items():
        context = [questions[key]["anchor"]["excerpt"]]
        for prev, turn in pairwise(turns):
            problems = handover_follow_up_problems(
                turn["prompt"], turn["quote"], prev["transcript"], context
            )
            assert problems == [], (key, turn["prompt"])
