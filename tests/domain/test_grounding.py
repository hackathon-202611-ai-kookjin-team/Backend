"""결정적 근거 검사·지엽 판별(환각 방지의 마지막 방어선)."""

from __future__ import annotations

import pytest

from app.domain.grounding import (
    check_follow_up,
    check_question,
    check_summary,
    check_tap,
    contains,
    extract_claims,
    has_number,
)
from app.domain.question_quality import SelfRating, trivia_reasons, unmandated_trivia
from app.domain.submission import (
    CodeChunk,
    DocumentChunk,
    MaterialKind,
    SourceKind,
    SourceRef,
    Submission,
)
from tests.conftest import load_sample

DOC = Submission(
    title="낙상 위험 보고서",
    source=SourceRef(SourceKind.SAMPLE, "t"),
    material=MaterialKind.DOCUMENT,
    chunks=(
        DocumentChunk(
            1, 1, "병동 환자 9명을 대상으로 TUG를 측정했다. 13.5초 이상을 고위험군으로 보았다."
        ),
        DocumentChunk(1, 2, "고위험군에게는 침상 난간과 야간 순회를 적용했다."),
    ),
)
FIRST = DOC.resolve_document_anchor(1, 1)


def test_quotes_match_ignoring_spacing_case_and_quote_shapes() -> None:
    assert contains("환 자는  기침과 객담", "환자는 기침과 객담")
    assert contains("He said “Hello”", 'he said "hello"')
    assert not contains("13.5초", "")
    assert has_number("환자 9명", "9") and not has_number("환자 19명", "9")
    assert not has_number("113.5초", "13.5") and has_number("1,200원", "1200")


def test_claims_split_quotes_numbers_identifiers_and_line_refs() -> None:
    claims = extract_claims("count_words()가 12~18행에서 'TUG 13.5초'를 SpO2와 비교하나요? 2배")
    assert claims.quoted == ("TUG 13.5초",)
    assert "count_words" in claims.identifiers and "SpO2" in claims.identifiers
    assert claims.lines == (12, 18) and claims.numbers == ("2",)


def test_grounded_document_question_keeps_verified_evidence() -> None:
    result = check_question(
        DOC,
        FIRST,
        "표시한 문단에서 13.5초를 기준으로 삼은 근거는 무엇인가요?",
        ["13.5초 이상을 고위험군으로"],
    )
    assert result.ok and result.evidence == ("13.5초 이상을 고위험군으로",)


def test_invented_number_and_term_are_hard_failures() -> None:
    result = check_question(DOC, FIRST, "표시한 문단의 '12명' 중 20%가 고위험인 이유는?", ["9명"])
    assert any("12명" in p for p in result.hard) and any("20" in p for p in result.hard)


def test_quote_from_elsewhere_or_page_numbers_are_soft_failures() -> None:
    elsewhere = check_question(DOC, FIRST, "고위험군을 나눈 이유는요?", ["야간 순회를 적용했다"])
    assert not elsewhere.hard and elsewhere.soft and elsewhere.evidence == ()
    numbered = check_question(DOC, FIRST, "1쪽 첫째 문단에서 TUG를 쓴 이유는?", ["TUG를 측정했다"])
    assert any("쪽·문단 번호" in p for p in numbered.soft)


def test_code_identifiers_and_line_numbers_must_exist() -> None:
    code = load_sample("word-count")
    anchor = code.resolve_code_anchor("word_count.py", 22, 31)
    good = check_question(
        code,
        anchor,
        "count_words가 단어를 세기 전에 normalize를 먼저 거치게 한 이유는 무엇인가요?",
        ["word = normalize(raw)"],
    )
    assert good.ok, good.problems
    bad = check_question(
        code, anchor, "count_tokens()가 999행에서 캐시를 쓰는 이유는?", ["word = normalize(raw)"]
    )
    assert any("count_tokens" in p for p in bad.hard) and any("999행" in p for p in bad.hard)


REPO = Submission(
    title="단어 학습 봇",
    source=SourceRef(SourceKind.GITHUB, "https://github.com/example/word-bot"),
    material=MaterialKind.CODE,
    chunks=(
        CodeChunk(
            "handler/recall_learning.py",
            (
                "class RecallLearning:",
                "    def __init__(self, deck):",
                "        self.deck = deck",
                "",
                "    def run(self, user):",
                "        return self.deck.next_card(user)",
            ),
        ),
        CodeChunk(
            "handler/spelling_learning.py",
            (
                "class SpellingLearning:",
                "    def start(self, user):",
                "        return check_spelling(user.answer)",
            ),
        ),
    ),
)
RUN = REPO.resolve_code_anchor("handler/recall_learning.py", 5, 6)
START = REPO.resolve_code_anchor("handler/spelling_learning.py", 2, 3)


@pytest.mark.parametrize(
    "prompt",
    [
        "RecallLearning.run이 덱에서 다음 카드를 고르게 한 이유는 무엇인가요?",  # 클래스.메서드
        "RecallLearning.run()을 호출하면 어떤 순서로 카드가 나오나요?",  # 호출 표기
        "recall_learning.run에서 사용자를 넘기는 이유는 무엇인가요?",  # 모듈(파일 이름).함수
        "handler.recall_learning.RecallLearning이 덱을 받는 이유는 무엇인가요?",  # 세 마디
        "self.deck.next_card를 고른 이유는 무엇인가요?",  # 글자 그대로 있는 이름은 예전처럼
    ],
)
def test_a_dotted_name_is_grounded_when_its_parts_share_a_file(prompt: str) -> None:
    """`class RecallLearning:` 아래의 `def run`은 코드에 "RecallLearning.run"이라고 적혀 있지 않다."""
    result = check_question(REPO, RUN, prompt, ["return self.deck.next_card(user)"])
    assert result.ok, result.problems


@pytest.mark.parametrize(
    ("prompt", "missing"),
    [
        ("RecallLearning.execute가 카드를 고르는 기준은 무엇인가요?", "RecallLearning.execute"),
        (
            "RecallLearning.runner를 따로 둔 이유는 무엇인가요?",
            "RecallLearning.runner",
        ),  # 부분 일치
        ("CardLearning.run이 덱을 읽는 방식은 무엇인가요?", "CardLearning.run"),  # 없는 클래스
        ("RecallLearning.deck.shuffle을 부르는 이유는 무엇인가요?", "RecallLearning.deck.shuffle"),
        ("recall_learning.py를 handler에 둔 이유와 utils.py의 역할은?", "utils.py"),  # 없는 파일
    ],
)
def test_a_dotted_name_with_a_missing_part_is_still_rejected(prompt: str, missing: str) -> None:
    result = check_question(REPO, RUN, prompt, ["return self.deck.next_card(user)"])
    assert [p for p in result.hard if missing in p], result.problems


def test_parts_from_different_files_do_not_make_a_name() -> None:
    """`SpellingLearning`과 `run`은 둘 다 제출물에 있지만 같은 파일에 없다 — 없는 메서드다."""
    prompt = "SpellingLearning.run이 맞춤법을 확인하는 순서는 무엇인가요?"
    for anchor in (RUN, START):  # 어느 파일을 짚든 같다
        result = check_question(REPO, anchor, prompt, [])
        assert any("SpellingLearning.run" in p for p in result.hard), result.problems
    ok = check_question(REPO, START, "SpellingLearning.start가 답을 확인하는 순서는?", [])
    assert not ok.hard, ok.problems
    # 꼬리질문도 같은 검사를 쓴다(학생의 답이 범위에 더해질 뿐이다)
    assert not check_follow_up(REPO, RUN, "RecallLearning.run에서 덱을 어떻게 쓰나요?", "덱이요")
    follow_up = check_follow_up(REPO, RUN, "SpellingLearning.run은 왜 만들었나요?", "덱이요")
    assert any("SpellingLearning.run" in p for p in follow_up)


def test_a_dotted_name_in_prose_needs_its_parts_in_one_passage() -> None:
    """파일 단위가 없는 글 제출물: 부분이 모두 있는 범위(짚은 문단 또는 전체)가 있어야 한다."""
    doc = Submission(
        title="실험 보고서",
        source=SourceRef(SourceKind.SAMPLE, "t"),
        material=MaterialKind.DOCUMENT,
        chunks=(DocumentChunk(1, 1, "분석에는 pandas의 read_csv로 읽은 자료를 썼다."),),
    )
    anchor = doc.resolve_document_anchor(1, 1)
    quote = ["pandas의 read_csv로 읽은 자료"]
    assert not check_question(doc, anchor, "pandas.read_csv를 쓴 이유는?", quote).hard
    assert check_question(doc, anchor, "pandas.read_excel을 쓴 이유는?", quote).hard


def test_tap_target_must_contain_what_the_prompt_names() -> None:
    target = "가스교환 장애 | SpO2 89% | 2"
    assert check_tap(target, "SpO2를 적은 칸을 눌러 보세요", "SpO2 89%") == []
    assert check_tap(target, "TUG 값을 적은 칸을 눌러 보세요")
    assert check_tap(target, "산소포화도 칸을 눌러 보세요", "산소포화도 94%")


def test_follow_up_quotes_must_be_the_students_own_words() -> None:
    answer = "고위험군 기준은 연구에서 가져왔어요"
    ok = check_follow_up(
        DOC, FIRST, "방금 말한 '연구'는 13.5초와 어떻게 이어지나요?", answer, "연구"
    )
    assert ok == []
    invented = check_follow_up(DOC, FIRST, "'메타분석'이라고 하셨는데요?", answer, "메타분석")
    assert any("하지 않은 말" in p for p in invented)
    fact = check_follow_up(DOC, FIRST, "방금 말한 '연구'의 표본 30명은요?", answer, "연구")
    assert any("30" in p for p in fact)


def test_summary_may_not_deny_what_the_submission_says() -> None:
    transcript = "아홉 명 중에서 고위험군을 골랐습니다"
    # 이전에 실제로 나온 오류: 제출물에 있는 '9명'을 "원문에 없다"고 단정
    wrong = check_summary("학생이 말한 '9명'은 원문에 없는 내용임", transcript, DOC)
    assert any("없다고 썼습니다" in p for p in wrong)
    invented = check_summary("표본 25명을 정확히 설명함", transcript, DOC)
    assert any("25" in p for p in invented)
    assert (
        check_summary("고위험군 기준(13.5초)은 설명, 중재 근거는 설명 못함", transcript, DOC) == []
    )


def test_trivia_patterns_and_self_rating() -> None:
    assert trivia_reasons("42번째 줄에서 리스트 대신 딕셔너리를 쓴 이유는 무엇인가요?")
    assert trivia_reasons("변수 이름을 왜 cnt로 했나요?")
    assert not trivia_reasons("count_words가 정규화를 먼저 하는 이유와 그 대가는 무엇인가요?")
    assert SelfRating(importance=2, authorship=5).weak and not SelfRating(4, 4).weak


@pytest.mark.parametrize(
    "prompt",
    [
        # 질문 생성 프롬프트가 스스로 든 "나쁜 질문"들
        "42번째 줄에서 리스트 대신 딕셔너리를 쓴 이유는?",
        "변수 이름을 왜 cnt로 했나요?",
        "18번째 줄의 strip(string.punctuation)은 어떤 입력을 처리하나요?",
        "표의 단위를 왜 이렇게 썼나요?",
        "Counter 대신 dict를 쓴 이유는 무엇인가요?",
        # 실측에서 나온 같은 유형의 변형
        "count_words에서 개수를 셀 때 리스트 같은 구조 대신 딕셔너리를 고른 이유는 무엇인가요?",
        "count_words에서 개수를 셀 때 리스트 같은 다른 방법 대신 딕셔너리를 고른 이유는 무엇인가요?",
        "배열이 아니라 해시맵으로 저장한 까닭은 무엇인가요?",
        "이 표에서 기호를 어떻게 표기했나요?",
    ],
)
def test_the_prompts_own_bad_examples_are_caught(prompt: str) -> None:
    assert trivia_reasons(prompt), prompt


@pytest.mark.parametrize(
    "prompt",
    [
        # 설계·판단의 이유를 묻는 질문은 걸리지 않는다(실측 질문에서 고름)
        "표 3에서 비효과적 기도청결을 가스교환장애보다 앞에 둔 근거가 된 사정 자료는 무엇인가요?",
        "1,800원 인상 대신 사이즈업 +500원을 고른 이유와, 이 제안이 실패할 수 있는 경우는 무엇인가요?",
        "일반 기침 대신 허핑을 고른 이유를 이 대상자의 기침 양상과 연결해 설명해 주세요.",
        "당량점 부피 26.25 mL에서 산도 6.31 %까지 어떤 단계를 거쳐 계산했는지 차례로 설명해 주세요.",
        "측정한 부피의 단위를 어떻게 환산해 농도를 구했는지 설명해 주세요.",
        "top_n에서 sorted와 슬라이싱으로 상위 N개가 골라지는 과정을 순서대로 설명해 주세요.",
        "normalize에서 문장 부호 제거나 소문자 변환을 빼면 빈도 결과가 어떻게 달라지나요?",
        "count_words가 단어를 세기 전에 normalize를 거치게 한 이유는 무엇인가요?",
        "이 함수가 실패한 항목을 따로 모으도록 만든 이유와, 그 설계의 대가는 무엇인가요?",
        "이 dataset 대신 설문 자료를 쓴 이유와 그 한계는 무엇인가요?",
        "결론을 왜 이렇게 썼는지, 근거가 된 결과와 함께 설명해 주세요.",
        "요청이 들어와 응답이 나갈 때까지 이 모듈이 맡는 역할과, 검증을 이 단계에 둔 이유는 무엇인가요?",
        "세지 않기로 한 단어 집합에 무엇을 넣을지 어떻게 정했나요?",
    ],
)
def test_design_rationale_questions_are_not_caught(prompt: str) -> None:
    assert trivia_reasons(prompt) == (), prompt


def test_a_type_the_professor_asked_for_is_not_held_against_the_question() -> None:
    prompt = "count_words에서 리스트 대신 딕셔너리를 고른 이유는 무엇인가요?"
    mandate = "개수를 세는 줄을 짚어, 리스트 대신 딕셔너리를 고른 이유를 묻는다"
    assert unmandated_trivia(prompt) == ("맥락 없는 자료구조 선택",)
    assert unmandated_trivia(prompt, mandate) == ()
    # 시키지 않은 다른 유형은 여전히 걸린다
    assert unmandated_trivia("변수 이름을 왜 cnt로 했나요?", mandate) == ("이름 짓기",)
