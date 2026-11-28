"""여러 줄에 걸친 문장의 줄 번호: 첫 줄로 고쳐 적고, 그 줄에 있다고 한 이름은 문장 전체에서 찾는다."""

from __future__ import annotations

from app.domain.code_lines import (
    cited_text,
    normalize_line_citations,
    statement_span,
    statement_text,
)
from app.domain.grounding import (
    check_follow_up,
    check_tap,
    cited_name_problems,
    tap_target_text,
)
from app.domain.submission import CodeChunk, MaterialKind, SourceKind, SourceRef, Submission
from app.domain.tap import TapChoice, TapChoiceKind, TapTask

QUIZ = """\
def run(driver, count, words):
    english, korean = words
    for i in range(count):  # 단어 수만큼
        # 화면에서 단어를 읽는다
        shown = driver.find_element(
            "xpath",
            f"//div[{i + 1}]/span",
        ).text
        for choice in driver.find_elements(
            "tag", "div"
        ):
            if choice.text in korean:
                choice.click()
                break
        else:
            print("모르는 단어")
"""
CHUNK = CodeChunk("quiz.py", tuple(QUIZ.splitlines()))
SUBMISSION = Submission(
    title="단어 퀴즈",
    source=SourceRef(SourceKind.SAMPLE, "code-lines"),
    material=MaterialKind.CODE,
    chunks=(CHUNK, CodeChunk("quiz.js", ("const shown = find(", "  'xpath',", ");"))),
)
ANCHOR = SUBMISSION.resolve_code_anchor("quiz.py", 3, 16, 5)


def test_statement_span_covers_a_multi_line_call_and_only_the_header_of_a_block() -> None:
    assert [statement_span(CHUNK, n) for n in (5, 6, 7, 8)] == [(5, 8)] * 4
    # 묶음 문장(for)은 머리줄만 한 문장이다: 9–11행. 본문(12행~)은 각자의 문장
    assert [statement_span(CHUNK, n) for n in (9, 10, 11)] == [(9, 11)] * 3
    assert statement_span(CHUNK, 12) == (12, 12)
    # 머리줄 바로 아래의 주석은 머리줄의 일부가 아니다
    assert statement_span(CHUNK, 3) == (3, 3) and statement_span(CHUNK, 4) == (4, 4)
    assert statement_text(CHUNK, 6).splitlines()[0].strip() == "shown = driver.find_element("
    assert statement_text(CHUNK, 6).splitlines()[-1].strip() == ").text"


def test_unknown_languages_and_broken_files_are_left_alone() -> None:
    js = SUBMISSION.code_chunks[1]
    assert statement_span(js, 2) is None  # 파이썬이 아니면 모른다
    broken = CodeChunk("broken.py", ("def f(:", "    return 1"))
    assert statement_span(broken, 2) is None
    part = CodeChunk("part.py", ("    f(", "        1,", "    )"), first_line=40)  # 파일의 조각
    assert statement_span(part, 41) is None
    assert statement_span(CHUNK, 99) is None  # 없는 줄
    # 모르면 줄 번호를 그대로 둔다
    assert (
        normalize_line_citations("2행의 값은?", SUBMISSION.code_chunks, "quiz.js") == "2행의 값은?"
    )
    # 그 줄의 이름을 찾을 때는 앞뒤 두 줄을 함께 본다(이어 쓴 줄일 수 있다)
    assert "shown" in cited_text(js, 2)


def test_line_citations_move_to_the_first_line_of_the_statement() -> None:
    def fix(text: str) -> str:
        return normalize_line_citations(text, SUBMISSION.code_chunks, "quiz.py")

    assert fix("그때 6행에서 뽑은 shown은 어떤 역할을 하나요?") == (
        "그때 5행에서 뽑은 shown은 어떤 역할을 하나요?"
    )
    assert fix("10번째 줄의 반복은요?") == "9번째 줄의 반복은요?"
    assert fix("7–12행에서 무엇을 하나요?") == "5–12행에서 무엇을 하나요?"  # 범위는 시작 줄만
    assert fix("5행과 12행은요?") == "5행과 12행은요?"  # 이미 첫 줄·한 줄짜리
    # 학생의 말을 그대로 옮긴 따옴표 속은 건드리지 않는다
    assert fix("방금 '6행에서 읽어요'라고 하셨는데, 6행은 무엇을 하나요?") == (
        "방금 '6행에서 읽어요'라고 하셨는데, 5행은 무엇을 하나요?"
    )
    assert fix("3행렬 곱은요?") == "3행렬 곱은요?"  # "행렬"은 줄 번호가 아니다


def test_a_name_cited_on_a_line_must_be_in_that_statement() -> None:
    def problems(text: str) -> list[str]:
        return cited_name_problems(text, SUBMISSION, ANCHOR, "꼬리질문")

    assert problems("5행에서 뽑은 shown은 어떤 역할을 하나요?") == []
    # 이어 쓴 줄을 가리켜도 같은 문장 안의 이름이면 맞다(문장 전체를 본다)
    assert problems("6행에서 뽑은 shown은 어떤 역할을 하나요?") == []
    assert problems("9행의 find_elements·choice 반복은 무엇을 도나요?") == []
    assert problems("9–14행에서 korean과 choice는 어떻게 쓰이나요?") == []
    wrong = problems("12행에서 뽑은 shown은 어떤 역할을 하나요?")
    assert wrong == ["꼬리질문이(가) 12행에 있다고 한 shown이(가) 그 줄에 없습니다"]
    assert problems("5행의 korean은 무엇인가요?") != []
    # 줄 번호에 붙여 말한 것이 아니면 보지 않는다
    assert problems("12행 조건에서 실패하면 print로 가나요?") == []
    assert problems("방금 '12행의 shown'이라고 하셨는데요") == []  # 학생의 말
    assert problems("12행의 if 조건은요?") == []


def test_follow_up_check_rejects_a_name_on_the_wrong_line() -> None:
    answer = "화면에서 읽은 걸 목록에서 찾아요"
    bad = "방금 '목록에서 찾아요'라고 하셨는데, 12행에서 뽑은 shown은 어디에 쓰이나요?"
    good = "방금 '목록에서 찾아요'라고 하셨는데, 5행에서 뽑은 shown은 어디에 쓰이나요?"
    assert check_follow_up(SUBMISSION, ANCHOR, bad, answer, "목록에서 찾아요") == [
        "꼬리질문이(가) 12행에 있다고 한 shown이(가) 그 줄에 없습니다"
    ]
    assert check_follow_up(SUBMISSION, ANCHOR, good, answer, "목록에서 찾아요") == []


def test_tap_target_is_the_whole_statement() -> None:
    task = TapTask(
        prompt="xpath로 화면 단어를 읽는 줄을 눌러 보세요",
        time_limit_sec=20,
        choice_kind=TapChoiceKind.LINE,
        choices=tuple(TapChoice(id=str(n), label=f"{n}행", text=CHUNK.line(n)) for n in (3, 5, 9)),
        correct=frozenset({"5"}),
    )
    target = tap_target_text(SUBMISSION, ANCHOR, task)
    assert "xpath" in target and target.splitlines()[0].strip().startswith("shown =")
    assert check_tap(target, task.prompt) == []  # 첫 줄에 없는 이름도 그 문장의 것이다
    assert check_tap(CHUNK.line(5), task.prompt) != []
