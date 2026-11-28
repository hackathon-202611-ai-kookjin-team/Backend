"""손으로 답하기(탭 과제)는 그 질문이 묻는 것을 짚게 한다.

실제 응시에서 나온 문제: "답을 정하는 분기가 어떻게 동작하나요?"라는 질문의 탭 과제가 "반복을 몇 번째
카드부터 시작하는지 정한 줄을 짚어 주세요"였다 — 질문이 짚은 범위 밖의, 질문과 상관없는 줄.
프롬프트가 "질문한 곳과 관련 있지만 그 자체는 아닌 곳"을 고르라고 시키고 있었고, 규칙 기반 경로도
일부러 **다른** 문단·상자를 정답으로 골랐다.
"""

from __future__ import annotations

import random
from typing import Any

import pytest

from app.domain.grounding import GROUNDING_FLAG, check_tap, tap_scope_problems, tap_target_text
from app.domain.question import QuestionDraft
from app.domain.question_quality import TAP_UNRELATED
from app.domain.submission import (
    CodeAnchor,
    DocumentAnchor,
    RegionAnchor,
    Submission,
    has_position_number,
)
from app.infrastructure.ai.claude_questions import (
    SAFE_CODE_TAP_PROMPT,
    SAFE_TAP_PROMPT,
    ClaudeQuestionGenerator,
    code_tap_lines,
)
from app.infrastructure.ai.claude_verifier import ClaudeQuestionVerifier
from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator
from app.infrastructure.ai.prompts import questions as prompts
from app.infrastructure.ai.prompts import verification
from tests.conftest import load_sample, seeded_generator
from tests.infrastructure.scope_fixture import BRANCH_PROMPT, SUBMISSION
from tests.infrastructure.test_ai_adapters import StubClaude
from tests.infrastructure.test_heuristic_quality import PAGE_SAMPLES

NURSING = load_sample("nursing-care")
QUIZ = next(c for c in SUBMISSION.code_chunks if c.path == "quiz.py")
BRANCH_LINE = 3  # if shown.upper() != shown.lower():
RELATED = "화면 단어를 보고 어느 쪽 목록에서 찾을지 가르는 줄을 눌러 보세요"


def branch_item(
    *, tap_line: int = BRANCH_LINE, tap_prompt: str = RELATED, start: int = 2, end: int = 11
) -> dict[str, Any]:
    return {
        "prompt": BRANCH_PROMPT, "topic": "답 결정 분기", "intent": "분기 이해",
        "path": "quiz.py", "line_start": start, "line_end": end, "highlight_line": BRANCH_LINE,
        "concepts": [{"label": "분기", "keywords": ["대소문자"],
                      "asked_by": "답을 정하는 분기가 어떻게 동작"}],
        "follow_up_hint": "", "interjections": [],
        "tap_task": {"prompt": tap_prompt, "correct_line": tap_line,
                     "choice_lines": [1, tap_line, 9], "target_quote": ""},
        "lens": "바꿔 보기", "goal_index": -1, "review_flags": [],
        "evidence": ["if shown.upper() != shown.lower():"],
        "importance": 5, "authorship": 4, "trivia": False, "weight_reason": "핵심 분기",
    }  # fmt: skip


def generator(stub: StubClaude, **kw: Any) -> ClaudeQuestionGenerator:
    return ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator(), **kw)  # type: ignore[arg-type]


async def one(item: dict[str, Any]) -> QuestionDraft:
    stub = StubClaude({"questions": [item]}, {"questions": [item]})
    return (await generator(stub).generate(SUBMISSION, 1))[0]


# ── live 경로: 결정적 검사 ───────────────────────────────────────────────


async def test_a_tap_on_the_line_the_question_is_about_is_kept() -> None:
    draft = await one(branch_item())
    task = draft.tap_task
    assert task.prompt == RELATED and task.correct == frozenset({str(BRANCH_LINE)})
    assert draft.flags == ()
    # 보기는 정답 줄의 이웃까지 — 서너 줄에서 소거로 맞히지 못하게
    assert [c.id for c in task.choices] == ["1", "2", "3", "4", "5", "6", "7", "9"]


async def test_a_tap_outside_the_questioned_range_is_replaced_not_flagged() -> None:
    # 질문은 2–8행(분기)을 짚었는데 탭은 그 밖의 줄(10행: 안내 출력)을 짚게 한다
    unrelated = branch_item(tap_line=10, tap_prompt="안내를 출력하는 줄을 눌러 보세요", end=8)
    draft = await one(unrelated)
    task = draft.tap_task
    assert task.prompt == SAFE_CODE_TAP_PROMPT
    assert task.correct == frozenset({str(BRANCH_LINE)})  # 질문이 강조해 보여 준 핵심 줄
    assert GROUNDING_FLAG not in draft.flags  # 탭 과제의 문제는 질문의 흠이 아니다
    assert draft.prompt == BRANCH_PROMPT


async def test_a_tap_that_reads_out_the_answer_line_is_replaced() -> None:
    read_out = branch_item(tap_prompt="'if shown.upper() != shown.lower():' 줄을 눌러 보세요")
    draft = await one(read_out)
    assert draft.tap_task.prompt == SAFE_CODE_TAP_PROMPT and draft.flags == ()


def test_scope_check_names_the_range_and_ignores_short_lines() -> None:
    anchor = SUBMISSION.resolve_code_anchor("quiz.py", 2, 8, BRANCH_LINE)
    assert isinstance(anchor, CodeAnchor)
    line = QUIZ.line(BRANCH_LINE)
    assert tap_scope_problems(anchor, BRANCH_LINE, line, RELATED) == []
    (outside,) = tap_scope_problems(anchor, 10, QUIZ.line(10), "안내를 출력하는 줄을 눌러 보세요")
    assert "10행" in outside and "2–8행" in outside
    (read,) = tap_scope_problems(anchor, BRANCH_LINE, line, f"{line.strip()} 를 눌러 보세요")
    assert "그대로 읽어 줍니다" in read
    # 짧은 줄("try:")은 과제 문장에 우연히 들어갈 수 있어 보지 않는다
    assert tap_scope_problems(anchor, 2, QUIZ.line(2), "try: 로 시작하는 곳") == []


def test_code_choices_are_the_neighbours_of_the_answer_line() -> None:
    assert code_tap_lines(QUIZ, BRANCH_LINE, ()) == [1, 2, 3, 4, 5, 6, 7]
    assert code_tap_lines(QUIZ, BRANCH_LINE, (11, 99)) == [1, 2, 3, 4, 5, 6, 7, 11]
    many = code_tap_lines(load_sample("word-count").code_chunks[0], 30, range(1, 64))
    assert len(many) == 12 and 30 in many


async def test_grounding_of_the_tap_is_still_checked() -> None:
    # 정답 줄에 없는 이름을 말하는 탭 과제는 예전처럼 바꾸고 "근거 확인 필요"를 붙인다
    absent = branch_item(tap_prompt="isalpha()로 가르는 줄을 눌러 보세요")
    draft = await one(absent)
    assert draft.tap_task.prompt == SAFE_CODE_TAP_PROMPT and GROUNDING_FLAG in draft.flags


# ── live 경로: 검증 단계(같은 호출 안에서) ────────────────────────────────


def review(**kw: Any) -> dict[str, Any]:
    verdict = {"index": 0, "grounded": True, "important": True, "trivia": False,
               "aligned": True, "tap_related": True, "note": ""}  # fmt: skip
    return {"reviews": [verdict | kw]}


async def test_verifier_sees_the_tap_and_an_unrelated_tap_is_swapped_without_a_flag() -> None:
    in_range_but_unrelated = branch_item(tap_line=9, tap_prompt="예외를 잡는 줄을 눌러 보세요")
    stub = StubClaude({"questions": [in_range_but_unrelated]}, review(tap_related=False))
    drafts = await generator(stub, verifier=ClaudeQuestionVerifier(stub, model="m")).generate(  # type: ignore[arg-type]
        SUBMISSION, 1
    )
    assert len(stub.calls) == 2  # 생성 1 + 검증 1 — 탭 때문에 호출이 늘지 않는다
    shown = stub.calls[1]["user"]
    assert "[탭 과제] 예외를 잡는 줄을 눌러 보세요" in shown
    assert "[탭 정답] except ValueError:" in shown
    draft = drafts[0]
    assert draft.tap_task.prompt == SAFE_CODE_TAP_PROMPT
    assert draft.tap_task.correct == frozenset({str(BRANCH_LINE)})
    assert draft.prompt == BRANCH_PROMPT and draft.flags == ()
    assert TAP_UNRELATED not in draft.flags


async def test_verifier_passing_the_tap_keeps_it() -> None:
    stub = StubClaude({"questions": [branch_item()]}, review())
    drafts = await generator(stub, verifier=ClaudeQuestionVerifier(stub, model="m")).generate(  # type: ignore[arg-type]
        SUBMISSION, 1
    )
    assert drafts[0].tap_task.prompt == RELATED and drafts[0].flags == ()


async def test_a_tap_on_the_questioned_box_itself_is_never_called_unrelated() -> None:
    submission = NURSING
    block = next(b for b in submission.page_blocks if b.text.strip() and len(b.text) > 30)
    item = {
        "prompt": "표시한 곳에서 내린 판단의 근거는 무엇인가요?", "topic": "판단 근거", "intent": "근거",
        "block_id": block.block_id,
        "concepts": [{"label": "근거", "keywords": ["근거"]}],
        "follow_up_hint": "", "interjections": [],
        "tap_task": {"prompt": "방금 질문이 가리킨 곳을 눌러 보세요",
                     "correct_block_id": block.block_id, "target_quote": ""},
        "lens": "근거", "goal_index": -1, "review_flags": [],
        "evidence": [block.text.split("\n")[0][:40]],
        "importance": 5, "authorship": 4, "trivia": False, "weight_reason": "핵심",
    }  # fmt: skip
    stub = StubClaude({"questions": [item]}, review(tap_related=False))
    verifier = ClaudeQuestionVerifier(stub, model="m")  # type: ignore[arg-type]
    drafts = await generator(stub, verifier=verifier).generate(submission, 1)
    assert drafts[0].tap_task.prompt == "방금 질문이 가리킨 곳을 눌러 보세요"
    assert drafts[0].tap_task.correct == frozenset({block.block_id})


async def test_a_tap_on_another_page_falls_back_to_the_questioned_box() -> None:
    submission = NURSING
    blocks = [b for b in submission.page_blocks if b.text.strip() and len(b.text) > 30]
    block = blocks[0]
    far = next(b for b in blocks if b.page != block.page)
    item = {
        "prompt": "표시한 곳에서 내린 판단의 근거는 무엇인가요?", "topic": "판단 근거", "intent": "근거",
        "block_id": block.block_id,
        "concepts": [{"label": "근거", "keywords": ["근거"]}],
        "follow_up_hint": "", "interjections": [],
        "tap_task": {"prompt": "다른 내용을 적은 곳을 눌러 보세요",
                     "correct_block_id": far.block_id, "target_quote": ""},
        "lens": "근거", "goal_index": -1, "review_flags": [],
        "evidence": [block.text.split("\n")[0][:40]],
        "importance": 5, "authorship": 4, "trivia": False, "weight_reason": "핵심",
    }  # fmt: skip
    stub = StubClaude({"questions": [item]}, {"questions": [item]})
    draft = (await generator(stub).generate(submission, 1))[0]
    assert draft.tap_task.prompt == SAFE_TAP_PROMPT
    assert draft.tap_task.correct == frozenset({block.block_id})
    assert GROUNDING_FLAG not in draft.flags


# ── 프롬프트 ──────────────────────────────────────────────────────────────


def test_generation_prompt_asks_for_a_tap_about_the_question() -> None:
    system = " ".join(prompts.SYSTEM.split())
    assert "**이 질문이 묻는 것**이 실제로 있는 자리를 짚게 하세요" in system
    assert "질문이 묻지 않는 것(준비 동작, 반복의 시작, 화면 이동, 기다리기, 머리글)" in system
    assert "관련 있지만 그 자체는 아닌 곳" not in system  # 예전 지시: 일부러 다른 곳을 고르게 했다
    assert "정답 줄의 글자를 그대로 읽어 주면" in system
    assert "line_start~line_end 범위 안에서 이 질문의 핵심이 걸린 줄" in prompts.CODE_INSTRUCTIONS
    pages = " ".join(prompts.PAGES_INSTRUCTIONS.split())
    assert "이 질문이 묻는 내용이 실제로 적힌 상자" in pages
    assert "위치 번호 없이 내용으로 찾게 하세요" in pages  # 글·쪽은 위치 번호로 말하지 않는다
    assert "그 상자 자체는 아닌" not in pages


def test_verification_prompt_checks_the_tap_too() -> None:
    assert "tap_related" in verification.SYSTEM
    assert "tap_related" in verification.SCHEMA["properties"]["reviews"]["items"]["required"]
    assert "[탭 과제] {tap_prompt}" in verification.ITEM


# ── 규칙 기반 경로(체험·대체) ─────────────────────────────────────────────


def heuristic_drafts(sample: str) -> tuple[Submission, list[QuestionDraft]]:
    submission = load_sample(sample)
    drafts: list[QuestionDraft] = []
    for seed in range(6):
        made = HeuristicQuestionGenerator(lambda s=seed: random.Random(s)).generate_sync(
            submission, 3
        )
        drafts.extend(made)
    return submission, drafts


@pytest.mark.parametrize("sample", ["sleep-report", *PAGE_SAMPLES])
def test_rule_based_tap_targets_the_place_the_question_points_at(sample: str) -> None:
    submission, drafts = heuristic_drafts(sample)
    assert drafts
    by_term = 0
    for draft in drafts:
        anchor, task = draft.anchor, draft.tap_task
        if isinstance(anchor, RegionAnchor):
            own = f"{anchor.page}-{anchor.block}"
        else:
            assert isinstance(anchor, DocumentAnchor)
            own = f"{anchor.page}-{anchor.paragraph}"
        assert task.correct == frozenset({own}), (draft.prompt, task.prompt)
        assert not has_position_number(task.prompt), task.prompt  # 위치 번호로 말하지 않는다
        target = tap_target_text(submission, anchor, task)
        assert not check_tap(target, task.prompt)  # 과제가 말한 낱말은 그 자리에 실제로 있다
        if "'" in task.prompt:
            by_term += 1
            term = task.prompt.split("'")[1]
            others = [c for c in task.choices if c.id != own]
            assert term in target and all(term not in c.text for c in others)
    assert by_term, "낱말로 찾게 하는 과제가 하나도 없다"


@pytest.mark.parametrize("seed", range(6))
def test_rule_based_code_tap_stays_inside_the_questioned_function(seed: int) -> None:
    submission = load_sample("word-count")
    for draft in HeuristicQuestionGenerator(lambda: random.Random(seed)).generate_sync(
        submission, 3
    ):
        anchor = draft.anchor
        assert isinstance(anchor, CodeAnchor)
        for line in draft.tap_task.correct:
            assert anchor.line_start <= int(line) <= anchor.line_end, draft.tap_task.prompt
