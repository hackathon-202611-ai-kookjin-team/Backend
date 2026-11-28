"""평가는 묻지 않은 것을 "빠졌다"고 적지 않는다.

실제 응시에서 나온 문제: 질문은 "단어표를 미리 모아 두는 방식이 이후 학습에서 어떻게 쓰이는지"였는데,
평가가 "뜻과 예문을 나눠 저장한 이유를 언급하지 않음"을 빠진 개념으로 적었다(어느 질문도 묻지 않았다).
- 질문을 만들 때: 기대 개념은 질문 문장이 묻는 것만(개념마다 질문 문장의 구절을 댄다).
- 평가할 때: 빠진 것마다 그것을 물은 구절을 대고, 서버가 학생이 실제로 받은 질문 문장과 대조한다.
  댈 수 없으면 참고(`concepts_unasked`)로 옮기고 표시한다.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.api.mappers import report_out
from app.application.ports import EvaluationContext, TurnRecord
from app.application.use_cases.answer_capture import shown_interjections
from app.domain.answer import ClientTelemetry, InterjectionShown, TurnKind
from app.domain.assessment import SCOPE_FLAG, SUMMARY_FLAG
from app.domain.grounding import asked_in
from app.domain.rubric import Criterion, LevelDescriptors
from app.infrastructure.ai.claude_evaluator import (
    ClaudeAnswerEvaluator,
    asked_texts,
    split_by_scope,
)
from app.infrastructure.ai.claude_questions import ClaudeQuestionGenerator
from app.infrastructure.ai.fake import FakeAnswerEvaluator
from app.infrastructure.ai.prompts import evaluation as prompts
from app.infrastructure.ai.prompts import questions as question_prompts
from app.infrastructure.file_stores import FileSessionRepository
from tests.application.test_reevaluate import GOOD, World
from tests.conftest import seeded_generator
from tests.infrastructure.scope_fixture import SUBMISSION, WORDBOOK_PROMPT, question
from tests.infrastructure.test_ai_adapters import StubClaude

MAIN_ANSWER = "collect에서 단어들 모은 다음에 퀴즈에서 영단어랑 한글 뜻 매칭시켜서 푸는 방식이야"
FOLLOW_UP = "방금 '매칭시켜서'라고 하셨는데, 두 목록에서 같은 단어임은 무엇으로 보장되나요?"
FOLLOW_ANSWER = "같은 인덱스로 들어가니까 짝이 맞아"

OFF_QUESTION = "뜻과 예문 분리: notes에 예문을 함께 저장하는 이유를 언급하지 않음"
ASKED = "정답 매칭에 재사용: 퀴즈에서 반대쪽 단어를 찾는 흐름을 구체적으로 말하지 않음"


def context(*extra: TurnRecord, **kw: Any) -> EvaluationContext:
    q = kw.pop("question", None) or question()
    main = TurnRecord(TurnKind.MAIN, q.prompt, MAIN_ANSWER, **kw)
    return EvaluationContext(submission=SUBMISSION, question=q, turns=(main, *extra))


def response(**changes: Any) -> dict[str, Any]:
    return {
        "verdict": "partial",
        "summary": "두 목록이 같은 자리로 짝지어진다는 점은 말했지만 퀴즈에서 짝을 찾는 흐름은 말하지 않음",
        "evidence_quotes": ["영단어랑 한글 뜻 매칭시켜서"],
        "concepts_explained": ["짝 목록 구성"],
        "concepts_missing": [],
        "concepts_unasked": [],
        "main_coverage": 0.4,
        "follow_up_coverage": -1,
    } | changes


async def evaluate(data: dict[str, Any], ctx: EvaluationContext | None = None) -> Any:
    stub = StubClaude(data)
    evaluator = ClaudeAnswerEvaluator(stub, model="m", fallback=FakeAnswerEvaluator())  # type: ignore[arg-type]
    return await evaluator.evaluate(ctx or context()), stub


# ── 결정적 대조: 물은 구절을 대야 빠진 것이다 ─────────────────────────────


@pytest.mark.parametrize(
    ("quote", "expected"),
    [
        ("이후 퀴즈에서 어떻게 쓰이는지", True),
        ("이후  퀴즈에서 어떻게 쓰이는지 설명해 주세요.", True),  # 띄어쓰기·끝 부호는 무시
        ("뜻과 예문을 나눠 저장한 이유", False),  # 질문에 없는 구절
        ("이후 퀴즈에서", True),
        ("설명해 주세요", False),  # 어느 질문에나 붙는 부탁 말
        ("주세요", False),
        ("", False),
    ],
)
def test_asked_quote_must_be_a_real_part_of_a_question_the_student_got(
    quote: str, expected: bool
) -> None:
    assert asked_in(quote, (WORDBOOK_PROMPT,)) is expected


def test_a_short_but_specific_quote_is_accepted() -> None:
    # 실제 생성에서 나온 경우: "그 대가는 무엇인가요"를 댄 개념("방식의 위험이나 한계")이 너무 짧다고 빠졌다
    asked = ("이 방식을 따로 둔 이유와, 그 대가는 무엇인가요?",)
    assert asked_in("그 대가는 무엇인가요", asked)
    assert asked_in("따로 둔 이유", asked)
    assert not asked_in("무엇인가요", asked)


def test_a_quote_stitched_across_two_questions_is_not_accepted() -> None:
    asked = ("이 표의 값을 어떻게 썼나요?", "예문을 따로 둔 까닭은 무엇인가요?")
    assert asked_in("예문을 따로 둔 까닭", asked)
    assert not asked_in("어떻게 썼나요? 예문을 따로 둔", asked)


async def test_a_concept_nobody_asked_about_is_not_counted_as_missing() -> None:
    data = response(
        concepts_missing=[
            {"concept": OFF_QUESTION, "asked_quote": "단어표를 미리 모아 두는 이유"},
            {"concept": ASKED, "asked_quote": "이후 퀴즈에서 어떻게 쓰이는지"},
        ]
    )
    result, _ = await evaluate(data)
    assert result.concepts_missing == (ASKED,)
    assert result.concepts_unasked == (OFF_QUESTION,)
    assert SCOPE_FLAG in result.flags  # 제안 판정이 그것 때문에 낮아졌을 수 있다고 교수에게 알린다


async def test_missing_without_any_quote_is_moved_too() -> None:
    result, _ = await evaluate(response(concepts_missing=[OFF_QUESTION, {"concept": ASKED}]))
    assert result.concepts_missing == ()
    assert result.concepts_unasked == (OFF_QUESTION, ASKED)
    assert result.flags == (SCOPE_FLAG,)


async def test_follow_ups_and_shown_interjections_widen_what_was_asked() -> None:
    by_follow_up = "같은 단어임이 보장되는 까닭을 말하지 않음"
    by_interjection = "인덱스가 두 목록을 잇는 방식을 말하지 않음"
    data = response(
        concepts_missing=[
            {"concept": by_follow_up, "asked_quote": "같은 단어임은 무엇으로 보장되나요"},
            {"concept": by_interjection, "asked_quote": "인덱스가 두 목록을 어떻게 잇나요"},
        ]
    )
    only_main, _ = await evaluate(data)
    assert only_main.concepts_missing == ()  # 본 질문만 받았다면 둘 다 묻지 않은 것

    asked = context(
        TurnRecord(TurnKind.FOLLOW_UP, FOLLOW_UP, FOLLOW_ANSWER),
        interjections=("방금 말한 인덱스가 두 목록을 어떻게 잇나요?",),
    )
    result, stub = await evaluate(data, asked)
    assert result.concepts_missing == (by_follow_up, by_interjection)
    assert result.concepts_unasked == () and result.flags == ()
    user = stub.calls[0]["user"]
    assert "(답하는 도중 끼어들기로 물음) Q: 방금 말한 인덱스가 두 목록을 어떻게 잇나요?" in user
    assert f"(꼬리질문) Q: {FOLLOW_UP}" in user


async def test_what_the_model_already_marked_unasked_is_kept_as_a_note_without_a_flag() -> None:
    result, _ = await evaluate(response(concepts_unasked=[OFF_QUESTION]))
    assert result.concepts_unasked == (OFF_QUESTION,)
    assert result.concepts_missing == () and result.flags == ()


async def test_unasked_notes_pass_the_same_grounding_check() -> None:
    made_up = "notes에 '예문 12개'를 저장하는 이유"  # 제출물·답변에 없는 숫자와 인용
    result, _ = await evaluate(response(concepts_unasked=[made_up, OFF_QUESTION]))
    assert result.concepts_unasked == (OFF_QUESTION,)
    assert result.flags == (SUMMARY_FLAG,)


async def test_with_a_rubric_the_level_sentences_count_as_asked() -> None:
    criterion = Criterion.of(
        0,
        "단어표 구조를 설명할 수 있다",
        LevelDescriptors.of(
            understood="두 목록의 짝과 예문을 따로 둔 까닭을 함께 말한다",
            partial="짝만 말한다",
            not_explained="말하지 못한다",
        ),
    )
    data = response(
        concepts_missing=[{"concept": OFF_QUESTION, "asked_quote": "예문을 따로 둔 까닭"}]
    )
    plain, _ = await evaluate(data)
    assert plain.concepts_missing == ()  # 루브릭이 없으면 질문이 묻지 않았다
    with_rubric = context(question=replace(question(), criterion=criterion))
    assert "두 목록의 짝과 예문을 따로 둔 까닭을 함께 말한다" in asked_texts(with_rubric)
    result, stub = await evaluate(data, with_rubric)
    assert result.concepts_missing == (OFF_QUESTION,) and result.flags == ()
    assert "[교수의 수준 문장]" in stub.calls[0]["user"]


def test_split_ignores_blank_items_and_keeps_order_without_duplicates() -> None:
    missing, unasked, moved, asked = split_by_scope(
        [
            {"concept": " ", "asked_quote": "이후 퀴즈에서 어떻게 쓰이는지"},
            {"concept": "가", "asked_quote": "이후 퀴즈에서 어떻게 쓰이는지"},
            {"concept": "나", "asked_quote": ""},
            {"concept": "가", "asked_quote": "이후 퀴즈에서 어떻게 쓰이는지"},
        ],
        ["나", "다"],
        (WORDBOOK_PROMPT,),
    )
    assert (missing, unasked, moved) == (("가",), ("나", "다"), 1)
    assert asked == (("가", "이후 퀴즈에서 어떻게 쓰이는지"),)
    assert split_by_scope(None, None, (WORDBOOK_PROMPT,)) == ((), (), 0, ())


# ── 프롬프트: 모델에게 주는 규칙 ──────────────────────────────────────────


def test_evaluation_prompt_tells_the_model_what_counts_as_missing() -> None:
    system = prompts.SYSTEM
    assert "묻지 않은 것은 빠진 것이 아닙니다" in system
    assert "물었는데 설명하지 못한 것만" in system and "asked_quote" in system
    assert "물은 것만" in system and "concepts_unasked 때문에" in system
    # 루브릭이 있으면 수준 문장이 잣대로 남는다
    assert "그 수준 문장이 잣대입니다" in system
    item = prompts.SCHEMA["properties"]["concepts_missing"]["items"]
    assert item["required"] == ["concept", "asked_quote"]
    assert "concepts_unasked" in prompts.SCHEMA["required"]


def test_evaluation_prompt_asks_for_the_specific_missing_step() -> None:
    system = prompts.SYSTEM
    assert "빠진 단계 하나를 구체적으로" in system
    assert "학생이 한 말을 하지 않았다고 쓰거나" in system
    assert "전사본에서 그 내용에 해당하는 말을 찾아보세요" in system


async def test_user_prompt_marks_reference_material_as_reference() -> None:
    _, stub = await evaluate(response())
    user = stub.calls[0]["user"]
    assert "[기대 개념(참고" in user and "[확인하려는 것(참고)]" in user
    assert "학생이 실제로 받은 질문" in user


# ── 끼어들기: 실제로 뜬 것만 받은 질문이다 ────────────────────────────────


def test_only_interjections_that_were_shown_count() -> None:
    q = question()
    none = ClientTelemetry()
    assert shown_interjections(q, none) == ()
    shown = ClientTelemetry(
        interjections_shown=(
            InterjectionShown(id="q1-i1", at_ms=1_000),
            InterjectionShown(id="unknown", at_ms=2_000),
        )
    )
    assert shown_interjections(q, shown) == ("방금 말한 인덱스가 두 목록을 어떻게 잇나요?",)


# ── 질문을 만들 때: 기대 개념은 질문 문장이 묻는 것만 ─────────────────────


def code_item(concepts: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "prompt": WORDBOOK_PROMPT, "topic": "단어표 쓰임", "intent": "쓰임 이해",
        "path": "wordbook.py", "line_start": 1, "line_end": 10, "highlight_line": 1,
        "concepts": concepts,
        "follow_up_hint": "", "interjections": [],
        "tap_task": {"prompt": "결과를 돌려주는 줄을 눌러 보세요", "correct_line": 10,
                     "choice_lines": [8, 9, 10], "target_quote": "return english, korean, notes"},
        "lens": "연결", "goal_index": -1, "review_flags": [],
        "evidence": ["return english, korean, notes"],
        "importance": 5, "authorship": 4, "trivia": False, "weight_reason": "핵심 흐름",
    }  # fmt: skip


IN_SCOPE = {"label": "짝 목록으로 답 찾기", "keywords": ["인덱스", "짝"],
            "asked_by": "이후 퀴즈에서 어떻게 쓰이는지"}  # fmt: skip
OUT_OF_SCOPE = {"label": "뜻과 예문 분리", "keywords": ["예문", "나눠"],
                "asked_by": "뜻과 예문을 나눈 이유"}  # fmt: skip


async def test_generator_drops_expected_concepts_the_question_does_not_ask() -> None:
    stub = StubClaude({"questions": [code_item([IN_SCOPE, OUT_OF_SCOPE])]})
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator())  # type: ignore[arg-type]
    draft = (await generator.generate(SUBMISSION, 1))[0]
    assert draft.prompt == WORDBOOK_PROMPT
    assert [c.label for c in draft.concepts] == ["짝 목록으로 답 찾기"]


async def test_generator_retries_when_no_concept_is_tied_to_the_question() -> None:
    stub = StubClaude(
        {"questions": [code_item([OUT_OF_SCOPE])]},
        {"questions": [code_item([IN_SCOPE])]},
    )
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator())  # type: ignore[arg-type]
    draft = (await generator.generate(SUBMISSION, 1))[0]
    assert [c.label for c in draft.concepts] == ["짝 목록으로 답 찾기"]
    assert len(stub.calls) == 2
    assert "concepts가 질문 문장과 이어지지 않습니다" in stub.calls[1]["user"]


def test_generation_prompt_ties_concepts_to_the_question_sentence() -> None:
    system = question_prompts.SYSTEM
    assert "이 질문 문장(prompt)에 제대로 답하면" in system
    assert "prompt가 묻지 않는" in system and "asked_by" in system
    assert "중요한 순서로" in system
    concept = question_prompts.CODE_SCHEMA["properties"]["questions"]["items"]["properties"][
        "concepts"
    ]["items"]
    assert concept["required"] == ["label", "keywords", "asked_by"]


# ── 교수용 리포트와 저장 ─────────────────────────────────────────────────


async def test_report_shows_unasked_notes_apart_from_what_is_missing(tmp_path: Path) -> None:
    moved = {
        **GOOD,
        "verdict": "partial",
        "concepts_missing": [
            {"concept": "묻지 않은 설계 이유", "asked_quote": "어디에도 없는 구절"}
        ],
        "concepts_unasked": ["참고로 본 다른 부분"],
    }
    world = World(moved, GOOD, GOOD)
    session = await world.answered()
    done = await world.complete.execute(session.id)
    first, second, _ = report_out(done).items
    assert first.concepts_missing == []
    assert first.concepts_unasked == ["묻지 않은 설계 이유", "참고로 본 다른 부분"]
    assert first.summary_flags == [SCOPE_FLAG]
    assert second.concepts_unasked == [] and second.summary_flags == []

    # 디스크에 적었다가 다시 읽어도 그대로다
    store = FileSessionRepository(tmp_path / "sessions")
    store.add(done)
    again = FileSessionRepository(tmp_path / "sessions").get(done.id)
    assert report_out(again).items[0].concepts_unasked == first.concepts_unasked
