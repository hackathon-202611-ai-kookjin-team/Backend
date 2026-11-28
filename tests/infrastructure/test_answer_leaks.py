"""답을 미리 말하는 질문·꼬리질문을 막는 결정적 검사와, 검증 단계의 `gives_away`.

실제 응시에서 빠져나간 것들:
- 질문: "…화면 단어가 영어인지 한글인지 가려 입력할 답을 정하는 방식과, 그 판단의 한계는 무엇인가요?"
  (그 분기가 무엇을 가르는지 — 학생이 설명해야 할 것 — 를 질문이 말해 줌)
- 꼬리질문: "…14행과 25행의 반복에서 같은 i로 채우는 건 짝짓기와 어떻게 이어지나요?" (관찰을 말해 줌)
- 꼬리질문: "…28행에서 뽑은 cash_d는 …" (그 문장은 27행에서 시작한다)
네트워크 없이 스텁 클라이언트로만 검증한다.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.application.ports import (
    EvaluationContext,
    FollowUpContext,
    QuestionBrief,
    TurnRecord,
)
from app.domain.answer import TurnKind
from app.domain.grounding import (
    anchor_source_text,
    question_gives_away,
    stated_observations,
    submission_text,
)
from app.domain.question import Concept, Question, QuestionDraft
from app.domain.question_quality import LEAK_FLAG
from app.domain.rubric import Blueprint, Criterion
from app.domain.submission import CodeChunk, MaterialKind, SourceKind, SourceRef, Submission
from app.infrastructure.ai.claude_evaluator import ClaudeAnswerEvaluator
from app.infrastructure.ai.claude_follow_up import ClaudeFollowUpPolicy, hint_problems
from app.infrastructure.ai.claude_questions import ClaudeQuestionGenerator
from app.infrastructure.ai.claude_verifier import ClaudeQuestionVerifier
from app.infrastructure.ai.fake import FakeAnswerEvaluator, FakeFollowUpPolicy
from app.infrastructure.ai.heuristic_questions import code_tap_task
from app.infrastructure.ai.prompts import follow_up as follow_up_prompts
from app.infrastructure.ai.prompts import questions as question_prompts
from app.infrastructure.ai.prompts import verification as verification_prompts
from tests.conftest import seeded_generator
from tests.infrastructure.test_ai_adapters import StubClaude

# 단어 퀴즈 자동 풀이: 단어표를 모으는 함수와, 화면 단어를 보고 답을 정하는 함수.
WORDS = """\
def collect(driver, count):
    english = [0 for _ in range(count)]
    korean = [0 for _ in range(count)]
    for i in range(1, count):
        english[i] = driver.find_element(
            "xpath",
            f"//div[{i}]/div[1]",
        ).text
    driver.click_tab()
    for i in range(1, count):
        korean[i] = driver.find_element(
            "xpath",
            f"//div[{i}]/div[2]",
        ).text
    return english, korean
"""
SPELL = """\
def answer_for(driver, i, english, korean):
    shown = driver.find_element(
        "xpath",
        f"//div[{i}]/span",
    ).text
    try:
        if shown.upper() != shown.lower():
            return korean[english.index(shown)]
        return english[korean.index(shown)]
    except ValueError:
        print("모르는 단어 감지됨")
        return "모름"
"""
SUBMISSION = Submission(
    title="단어 퀴즈 자동 풀이",
    source=SourceRef(SourceKind.SAMPLE, "leak-fixture"),
    material=MaterialKind.CODE,
    chunks=(
        CodeChunk("words.py", tuple(WORDS.splitlines())),
        CodeChunk("spell.py", tuple(SPELL.splitlines())),
    ),
)
SPELL_ANCHOR = SUBMISSION.resolve_code_anchor("spell.py", 1, 12, 7)
SPELL_TEXT = anchor_source_text(SUBMISSION, SPELL_ANCHOR)
WHOLE = submission_text(SUBMISSION)

LEAKING_QUESTION = (
    "answer_for에서 화면 단어가 영어인지 한글인지 가려 답을 정하는 방식과, "
    "그 판단의 한계는 무엇인가요?"
)
CLEAN_QUESTION = "answer_for가 화면 단어를 보고 답을 정하는 방식과, 그 판단의 한계는 무엇인가요?"
BRANCH_CONCEPTS = (
    Concept("upper와 lower 비교로 알파벳 여부를 가리는 판별", ("upper", "lower", "대소문자")),
    Concept("판별이나 조회가 실패하는 경우", ("ValueError", "숫자", "기호", "모름")),
)


# ── (a) 질문이 답을 미리 말하는가 ───────────────────────────────────────────


def test_question_that_states_what_the_branch_tells_apart_is_caught() -> None:
    cues = BRANCH_CONCEPTS[0].keywords
    problems = question_gives_away(LEAKING_QUESTION, cues, SPELL_TEXT, whole=WHOLE)
    assert len(problems) == 1 and "영어인지 한글인지 가려" in problems[0]
    assert question_gives_away(CLEAN_QUESTION, cues, SPELL_TEXT, whole=WHOLE) == []
    # 가르는 두 가지가 짚은 곳에 그대로 적혀 있으면(주석) 화면에 보이는 것을 가리킨 것이다
    commented = SPELL_TEXT + "\n# 영어인지 한글인지 가린다"
    assert question_gives_away(LEAKING_QUESTION, cues, commented, whole=WHOLE) == []
    # 제출물의 다른 곳에 있는 낱말로는 안 된다(그 자리에 보이지 않는다)
    elsewhere = WHOLE + "\n# 영어 단어와 한글 뜻"
    assert question_gives_away(LEAKING_QUESTION, cues, SPELL_TEXT, whole=elsewhere) != []
    # 교수가 그렇게 묻게 했으면(기준·ask·고정 질문) 교수의 말이다
    ask = "영어인지 한글인지 가리는 조건을 설명하게 한다"
    assert question_gives_away(LEAKING_QUESTION, cues, SPELL_TEXT, allowed=(ask,)) == []
    for other in (
        "영어인지 아닌지 구분해 처리하는 이유는요?",
        "글자인지 숫자인지에 따라 나눠 넣는 까닭은요?",
    ):
        assert question_gives_away(other, (), SPELL_TEXT) != [], other
    # 묻는 것 자체가 "A인지 B인지"이면 답을 말한 것이 아니다
    assert question_gives_away("이 조건은 무엇을 보고 갈래를 나누나요?", (), SPELL_TEXT) == []
    assert question_gives_away("결과가 높게 나올지 낮게 나올지 말해 주세요.", (), SPELL_TEXT) == []


def test_question_that_uses_a_cue_word_of_its_core_concept_is_caught() -> None:
    graph = "매장 수 320→510→780 / 점포당 월매출 4,120→3,980→3,640"
    cues = ("매장 수 늘었는데", "점포당 매출 줄어", "반대로 움직", "역상관")
    stated = "이 그래프에서 매장 수와 점포당 월매출이 반대로 움직인 것을 어떤 문제로 읽으셨나요?"
    problems = question_gives_away(stated, cues, graph, whole=graph)
    assert problems and "'반대로 움직'" in problems[0]
    open_ended = "이 그래프에서 어떤 변화를 읽었고, 그것을 어떤 문제로 보셨나요?"
    assert question_gives_away(open_ended, cues, graph, whole=graph) == []
    # 학생이 쓴 말(제출물에 그대로 있는 낱말)을 가리키는 것은 괜찮다
    written = graph + "\n두 지표가 반대로 움직였다."
    assert question_gives_away(stated, cues, graph, whole=written) == []
    # 짧은 낱말은 그 자리를 가리키는 말로도 흔하다("소문자 변환을 빼면 …")
    lower = "normalize에서 소문자 변환을 빼면 빈도 결과가 어떻게 달라지나요?"
    assert question_gives_away(lower, ("소문자", "lower", "같은 단어로"), "x.lower()") == []
    # 핵심 개념(첫째)의 단서만 본다 — 호출하는 쪽이 첫째 개념의 단서를 넘긴다


def candidate(prompt: str, *, start: int = 1, end: int = 12, goal: int = -1) -> dict[str, Any]:
    return {
        "prompt": prompt, "topic": "답 정하기", "intent": "분기 이해",
        "path": "spell.py", "line_start": start, "line_end": end, "highlight_line": 7,
        "concepts": [
            {"label": c.label, "keywords": list(c.keywords), "asked_by": "답을 정하는 방식"}
            for c in BRANCH_CONCEPTS[:1]
        ],
        "follow_up_hint": "", "interjections": [],
        "tap_task": {"prompt": "화면 단어의 종류를 가리는 줄을 눌러 보세요", "correct_line": 7,
                     "choice_lines": [7, 9], "target_quote": ""},
        "lens": "과정", "goal_index": goal, "review_flags": [],
        "evidence": ["if shown.upper() != shown.lower():"],
        "importance": 5, "authorship": 5, "trivia": False, "weight_reason": "핵심 분기",
    }  # fmt: skip


LEAKY = candidate(LEAKING_QUESTION)
CLEAN = candidate(CLEAN_QUESTION, start=6, end=12)


def generator(stub: StubClaude, **kw: Any) -> ClaudeQuestionGenerator:
    return ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator(), **kw)  # type: ignore[arg-type]


async def test_generator_prefers_the_candidate_that_does_not_give_the_answer_away() -> None:
    stub = StubClaude({"questions": [LEAKY, CLEAN]})
    drafts = await generator(stub).generate(SUBMISSION, 1)
    assert drafts[0].prompt == CLEAN_QUESTION and drafts[0].flags == ()
    assert len(stub.calls) == 1


async def test_a_leaking_question_is_sent_back_and_flagged_if_it_survives() -> None:
    stub = StubClaude({"questions": [LEAKY]}, {"questions": [CLEAN]})
    drafts = await generator(stub).generate(SUBMISSION, 1)
    assert len(stub.calls) == 2
    retry = stub.calls[1]["user"]
    assert "질문이 그 자리가 무엇을 가르는지 먼저 말했습니다" in retry
    assert "학생이 스스로 말해야 할 것을 질문이 먼저" in retry
    assert drafts[0].prompt == CLEAN_QUESTION and drafts[0].flags == ()
    # 다시 만들어도 같은 문장뿐이면 버리지는 않되 교수에게 표시한다
    stubborn = StubClaude({"questions": [LEAKY]}, {"questions": [LEAKY]})
    kept = await generator(stubborn).generate(SUBMISSION, 1)
    assert kept[0].prompt == LEAKING_QUESTION and kept[0].flags == (LEAK_FLAG,)


async def test_the_professors_own_wording_is_not_a_leak() -> None:
    criterion = Criterion.of(
        0,
        "영어인지 한글인지 가리는 조건을 설명할 수 있다",
        blueprint=Blueprint.of(ask="영어인지 한글인지 가리는 조건이 어떻게 동작하는지 묻는다"),
    )
    brief = QuestionBrief.for_criteria("단어 퀴즈를 자동으로 푸는 프로그램", (criterion,))
    stub = StubClaude({"questions": [candidate(LEAKING_QUESTION, goal=0)]})
    drafts = await generator(stub).generate(SUBMISSION, 1, brief)
    assert drafts[0].prompt == LEAKING_QUESTION and LEAK_FLAG not in drafts[0].flags


def review(index: int = 0, **over: Any) -> dict[str, Any]:
    base = {
        "index": index, "grounded": True, "important": True, "trivia": False, "aligned": True,
        "tap_related": True, "gives_away": False, "note": "",
    }  # fmt: skip
    return {"reviews": [base | over]}


# 결정적 검사로는 알 수 없는 꼴: 그 조건이 무엇을 하는지를 풀어 말한다
SEMANTIC_LEAK = candidate(
    "answer_for에서 대문자와 소문자를 맞대어 보는 조건으로 답을 정하는 방식은요?"
)


async def test_verifier_flags_a_question_that_gives_the_answer_away_and_it_is_swapped() -> None:
    stub = StubClaude(
        {"questions": [SEMANTIC_LEAK, CLEAN]},
        review(gives_away=True, note="조건이 하는 일을 말해 줌"),
        review(),
    )
    verified = generator(stub, verifier=ClaudeQuestionVerifier(stub, model="m"))  # type: ignore[arg-type]
    drafts = await verified.generate(SUBMISSION, 1)
    assert len(stub.calls) == 3  # 생성 1 + 검증 1 + 대안 검증 1
    assert drafts[0].prompt == CLEAN_QUESTION and drafts[0].flags == ()
    # 검증 단계는 기대하는 답을 보고 판단한다
    assert "[기대하는 답] upper와 lower 비교로 알파벳 여부를 가리는 판별" in stub.calls[1]["user"]
    # 대안이 없으면 표시를 단 채 둔다(조용히 내보내지 않는다)
    alone = StubClaude({"questions": [SEMANTIC_LEAK]}, review(gives_away=True))
    kept = await generator(alone, verifier=ClaudeQuestionVerifier(alone, model="m")).generate(  # type: ignore[arg-type]
        SUBMISSION, 1
    )
    assert kept[0].flags == (LEAK_FLAG,)


async def test_verifier_never_calls_the_professors_fixed_question_a_leak() -> None:
    fixed = Criterion.of(
        0, "분기 설명", blueprint=Blueprint.of(ask="분기를 묻는다", fixed_question=LEAKING_QUESTION)
    )
    question = Question(
        id="q1", order=1, prompt=LEAKING_QUESTION, topic="t", intent="i", anchor=SPELL_ANCHOR,
        concepts=BRANCH_CONCEPTS, goal_index=0,
        tap_task=code_tap_task(SUBMISSION.code_chunks[1], 1, 12, "조건이 있는 줄을 눌러 보세요"),
    )  # fmt: skip
    draft = _as_draft(question)
    stub = StubClaude(review(gives_away=True))
    verdicts = await ClaudeQuestionVerifier(stub, model="m").assess(SUBMISSION, [draft], (fixed,))  # type: ignore[arg-type]
    assert verdicts == [()]
    assert "gives_away=false" in stub.calls[0]["user"]


def _as_draft(question: Question) -> QuestionDraft:
    return QuestionDraft(
        prompt=question.prompt,
        topic=question.topic,
        intent=question.intent,
        anchor=question.anchor,
        concepts=question.concepts,
        tap_task=question.tap_task,
        goal_index=question.goal_index,
    )


def test_prompts_tell_the_model_not_to_say_what_the_code_does() -> None:
    assert "무엇을 하는지**가 곧 답입니다" in question_prompts.SYSTEM
    assert "A인지 B인지 가려" in question_prompts.SYSTEM
    assert "gives_away" in verification_prompts.SYSTEM
    assert "gives_away" in verification_prompts.SCHEMA["properties"]["reviews"]["items"]["required"]
    assert "무엇이 일어나는지**를 당신이 풀어 쓴 뒤 묻지 마세요" in follow_up_prompts.SYSTEM
    assert "시작하는 줄" in follow_up_prompts.SYSTEM and "시작하는 줄" in question_prompts.SYSTEM
    # 예시가 실제 제출물의 문장을 베끼지 않는다(모델이 예시의 낱말을 옮겨 쓰지 않게)
    for text in (question_prompts.SYSTEM, follow_up_prompts.SYSTEM):
        assert "영어인지 한글인지" not in text and "cash_d" not in text


# ── (b) 꼬리질문이 관찰을 먼저 말하는가 ─────────────────────────────────────

WORDS_ANCHOR = SUBMISSION.resolve_code_anchor("words.py", 1, 15, 4)
COLLECT = Question(
    id="q1",
    order=1,
    prompt="collect가 단어표에서 영어와 한글 뜻을 어떻게 모으고, 그 목록을 뒤에서 어떻게 쓰나요?",
    topic="단어표 수집",
    intent="두 목록의 관계를 이해하는지",
    anchor=WORDS_ANCHOR,
    concepts=(
        Concept("같은 순서의 목록으로 모으는 방식", ("같은 인덱스", "순서대로", "리스트")),
        Concept("같은 위치로 짝을 찾는 쓰임", ("index", "짝 찾기", "매칭")),
    ),
    tap_task=code_tap_task(SUBMISSION.code_chunks[0], 1, 15, "목록을 돌려주는 줄을 눌러 보세요"),
)
MAIN_ANSWER = "단어들 수집한 다음에 영단어랑 한글 뜻 매칭시켜가지고 문제 푸는 방식이야."
FIRST_FOLLOW_UP = "방금 '매칭시켜가지고'라고 하셨는데, 4–14행에서 두 목록은 어떻게 채워지나요?"
FIRST_ANSWER = (
    "english가 영단어 매칭시킨 리스트고 korean이 한국어 리스트인 것 같은데, 이걸로 짝짓는 거야."
)
STATED = (
    "방금 '영단어 매칭시킨 리스트'라고 하셨는데, 4행과 10행의 반복에서 같은 i로 채우는 건 "
    "짝짓기와 어떻게 이어지나요?"
)
POINTING = (
    "방금 '영단어 매칭시킨 리스트'라고 하셨는데, 4행과 10행의 두 반복은 서로 어떤 관계인가요?"
)


def follow_up_context(*, final: bool = True) -> FollowUpContext:
    return FollowUpContext(
        submission=SUBMISSION,
        question=COLLECT,
        turns=(
            TurnRecord(TurnKind.MAIN, COLLECT.prompt, MAIN_ANSWER),
            TurnRecord(TurnKind.FOLLOW_UP, FIRST_FOLLOW_UP, FIRST_ANSWER),
        ),
        required=False,
        follow_up_number=2,
        is_final=final,
    )


def test_a_follow_up_that_describes_what_happens_there_is_caught() -> None:
    context = follow_up_context()
    known = (COLLECT.prompt, MAIN_ANSWER, FIRST_FOLLOW_UP, FIRST_ANSWER)
    # 학생의 "…인 것 같은데"는 "같은"이라고 말한 것이 아니다(낱말째로 본다)
    assert stated_observations(STATED, known) == ["같은"]
    problems = hint_problems(context, STATED)
    assert len(problems) == 1 and "그 자리에서 일어나는 일을 먼저 말했습니다('같은')" in problems[0]
    assert hint_problems(context, POINTING) == []
    # 학생이 먼저 그렇게 말했으면 이어 물어도 된다
    said = (*known, "둘 다 같은 번호로 넣어요")
    assert stated_observations(STATED, said) == []
    # 학생이 한 일을 가리키는 구절, 관찰을 담지 않은 구절, 따옴표 속(학생의 말)은 해당 없다
    for fine in (
        "방금 '짝짓는 거야'라고 말씀하신 건 어느 줄에서 일어나나요?",
        "방금 '리스트'라고 하셨는데, 10행에서 채우는 건 무엇인가요?",
        "방금 '같은 순서로 넣는 건 아니고'라고 하셨는데, 4행의 반복은 무엇을 채우나요?",
        "방금 '리스트'라고 하셨는데, 이 함수가 돌려주는 값은 어떤가요?",
    ):
        assert stated_observations(fine, known) == [], fine
    for stated in (
        "방금 '줄었다'고 하셨는데, 두 선이 반대로 움직이는 건 무엇 때문인가요?",
        "방금 '넣어요'라고 하셨는데, 영어를 먼저 채우는 것은 왜 필요한가요?",
    ):
        assert stated_observations(stated, known) != [], stated


def reply(prompt: str, quoted: str = "영단어 매칭시킨 리스트") -> dict[str, Any]:
    return {
        "need_follow_up": True,
        "quoted_phrase": quoted,
        "prompt": prompt,
        "reason": "수집 방식",
    }


async def test_a_stated_observation_is_sent_back_once_and_then_replaced() -> None:
    stub = StubClaude(reply(STATED), reply(POINTING))
    policy = ClaudeFollowUpPolicy(stub, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    draft = await policy.decide(follow_up_context())
    assert draft is not None and draft.prompt == POINTING and len(stub.calls) == 2
    assert "그 자리에서 일어나는 일을 먼저 말했습니다" in stub.calls[1]["user"]
    # 고쳐도 같은 문장이면 쓰지 않는다: 규칙 기반으로 하나 만들고, 그것도 관찰을 말하지 않는다
    stubborn = StubClaude(reply(STATED), reply(STATED))
    policy = ClaudeFollowUpPolicy(stubborn, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    fallback = await policy.decide(follow_up_context())
    assert fallback is not None and "같은 i" not in fallback.prompt
    assert hint_problems(follow_up_context(), fallback.prompt) == []


# ── (c) 여러 줄 문장의 줄 번호 ─────────────────────────────────────────────


async def test_follow_up_citing_a_continuation_line_is_rewritten_to_the_statement_start() -> None:
    cited = (
        "방금 '영단어 매칭시킨 리스트'라고 하셨는데, 그때 6행에서 채우는 english는 어디에 쓰이나요?"
    )
    stub = StubClaude(reply(cited))
    policy = ClaudeFollowUpPolicy(stub, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    draft = await policy.decide(follow_up_context())
    assert draft is not None and len(stub.calls) == 1
    assert "5행에서 채우는 english" in draft.prompt and "6행" not in draft.prompt


async def test_follow_up_naming_something_that_is_not_on_the_cited_line_is_rejected() -> None:
    wrong = "방금 '영단어 매칭시킨 리스트'라고 하셨는데, 9행의 korean은 어디에 쓰이나요?"
    right = "방금 '영단어 매칭시킨 리스트'라고 하셨는데, 11행의 korean은 어디에 쓰이나요?"
    stub = StubClaude(reply(wrong), reply(right))
    policy = ClaudeFollowUpPolicy(stub, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    draft = await policy.decide(follow_up_context())
    assert draft is not None and draft.prompt == right
    assert "9행에 있다고 한 korean이(가) 그 줄에 없습니다" in stub.calls[1]["user"]


async def test_generated_sentences_cite_the_first_line_of_a_statement() -> None:
    item = candidate(
        "answer_for에서 3행에 적은 경로로 읽은 shown으로 답을 정하는 방식은 무엇인가요?"
    )
    item["tap_task"] = {
        "prompt": "4행처럼 화면 단어를 읽어 shown에 담는 줄을 눌러 보세요",
        "correct_line": 2, "choice_lines": [2, 7], "target_quote": "shown = driver.find_element(",
    }  # fmt: skip
    item["follow_up_hint"] = "5행에서 읽은 값은 그다음 어디로 가나요?"
    stub = StubClaude({"questions": [item]})
    drafts = await generator(stub).generate(SUBMISSION, 1)
    draft = drafts[0]
    assert "2행에 적은 경로" in draft.prompt
    assert draft.tap_task.prompt.startswith("2행처럼") and draft.tap_task.correct == {"2"}
    assert draft.follow_up_hint == "2행에서 읽은 값은 그다음 어디로 가나요?"
    assert draft.flags == ()  # 탭 과제가 말한 shown은 그 문장(2–5행)에 있다


async def test_evaluation_summary_cites_the_statement_start_and_checks_the_named_line() -> None:
    question = replace(COLLECT, anchor=WORDS_ANCHOR)
    context = EvaluationContext(
        submission=SUBMISSION,
        question=question,
        turns=(TurnRecord(TurnKind.MAIN, question.prompt, MAIN_ANSWER),),
    )

    def answer(summary: str) -> dict[str, Any]:
        return {
            "verdict": "partial", "summary": summary, "evidence_quotes": [],
            "concepts_explained": [], "concepts_missing": [], "concepts_unasked": [],
            "main_coverage": 0.4, "follow_up_coverage": -1,
        }  # fmt: skip

    evaluator = ClaudeAnswerEvaluator(
        StubClaude(answer("7행에서 채우는 english의 쓰임은 설명하지 못함")),  # type: ignore[arg-type]
        model="m",
        fallback=FakeAnswerEvaluator(),
    )
    result = await evaluator.evaluate(context)
    assert result.summary == "5행에서 채우는 english의 쓰임은 설명하지 못함" and result.flags == ()
    wrong = ClaudeAnswerEvaluator(
        StubClaude(answer("9행의 korean 채우기는 설명하지 못함")),  # type: ignore[arg-type]
        model="m",
        fallback=FakeAnswerEvaluator(),
    )
    flagged = await wrong.evaluate(context)
    assert (
        "9행" not in flagged.summary and flagged.flags
    )  # 그 줄에 없는 이름을 말한 요약은 쓰지 않는다
