"""마지막 꼬리질문은 질문의 핵심 가운데 아직 설명하지 않은 것을 겨냥한다.

실제 응시에서 나온 문제: "답을 정하는 분기가 어떻게 동작하고 어떤 단어에서 틀릴 수 있나요?"에 꼬리질문 둘이
모두 학생의 말(부가 설명 → ValueError → 그다음 줄)만 따라가서, 질문의 핵심인 분기 조건은 한 번도 묻지 못했고
평가에는 "설명하지 않음"으로 남았다.
- 학생의 말을 인용하는 것은 그대로다(미리 받아 둔 답을 읽지 못하게 하는 핵심).
- 꼬리질문 프롬프트에 "이 질문이 물은 것과 아직 나오지 않은 것"을 함께 싣는다(추가 호출 없음).
- 그 메모의 내용(답)을 질문 문장에 옮기면 안 된다 — 결정적 검사로 막는다.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from app.application.ports import FollowUpContext, FollowUpDraft, TurnRecord
from app.application.sources import SampleSource, SourceLoaderRegistry
from app.application.use_cases.answer_capture import AnswerInput
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.application.use_cases.submit_turn_answer import SubmitTurnAnswer, SubmitTurnAnswerCommand
from app.domain.answer import AnswerRules, TurnKind
from app.domain.grounding import check_follow_up, leaked_answer_terms
from app.infrastructure.ai.claude_follow_up import (
    ClaudeFollowUpPolicy,
    hint_problems,
    render_history,
    render_points,
)
from app.infrastructure.ai.fake import FakeFollowUpPolicy
from app.infrastructure.ai.prompts import follow_up as prompts
from app.infrastructure.persistence import InMemoryAudioStore, InMemorySessionRepository
from app.infrastructure.sources.samples import SampleLibrary
from tests.conftest import FixedClock, SequentialIds, StaticToolkitProvider, fake_toolkit
from tests.infrastructure.scope_fixture import SUBMISSION, branch_question
from tests.infrastructure.test_ai_adapters import StubClaude

MAIN = (
    "화면 단어를 보고 덱에서 일대일로 매칭해서 그 글자를 입력하는 방식인데, "
    "괄호 열고 동사 명사 같은 부가 설명이 붙으면 좀 약하더라고"
)
FIRST_FOLLOW_UP = "방금 말씀하신 '부가 설명'이 붙으면 5행 index 조회는 어떻게 되나요?"
FIRST_ANSWER = "없다고 뜨게 되면 ValueError로 나가지게 되는 거야. 그래서 try를 걸어놨어"

# 학생의 말만 따라간 꼬리질문(전에는 이것이 나갔다) / 분기 자리로 돌린 꼬리질문 / 답을 말해 준 꼬리질문
CHASING = "'ValueError로 나가지게 되는 거야'라고 하셨는데, 7행 조회도 실패하면 어떻게 되나요?"
STEERED = (
    "방금 'ValueError로 나가지게 되는 거야'라고 하셨는데, 그 전에 3행의 조건은 무엇을 가르나요?"
)
LEAKING = (
    "방금 'ValueError로 나가지게 되는 거야'라고 하셨는데, 3행은 단어가 영어인지 한글인지 "
    "가려내는 거죠?"
)


def turns(*, second: bool = True) -> tuple[TurnRecord, ...]:
    q = branch_question()
    main = TurnRecord(TurnKind.MAIN, q.prompt, MAIN)
    if not second:
        return (main,)
    return (main, TurnRecord(TurnKind.FOLLOW_UP, FIRST_FOLLOW_UP, FIRST_ANSWER))


def final_context() -> FollowUpContext:
    return FollowUpContext(
        submission=SUBMISSION,
        question=branch_question(),
        turns=turns(),
        required=False,
        follow_up_number=2,
        is_final=True,
    )


def reply(prompt: str, quoted: str = "ValueError로 나가지게 되는 거야") -> dict[str, Any]:
    return {
        "need_follow_up": True,
        "quoted_phrase": quoted,
        "prompt": prompt,
        "reason": "분기 확인",
    }


def claude(*responses: dict[str, Any]) -> tuple[ClaudeFollowUpPolicy, StubClaude]:
    stub = StubClaude(*responses)
    policy = ClaudeFollowUpPolicy(stub, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    return policy, stub


# ── 프롬프트에 싣는 것(추가 호출 없음) ────────────────────────────────────


def test_points_list_what_the_question_asked_in_order_and_what_was_heard() -> None:
    text = render_points(branch_question(), turns())
    assert text.splitlines() == [
        "1. 문자 종류로 가르기 — 아직 나오지 않음",
        "2. 못 찾을 때의 처리 — 학생 답에 단서가 나옴(설명했는지는 문답으로 판단)",
        "3. 틀리는 단어 — 아직 나오지 않음",
    ]


def test_history_holds_the_earlier_exchange_but_not_the_last_one() -> None:
    assert "직전 질문이 본 질문" in render_history(turns(second=False))
    history = render_history(turns())
    assert "매칭해서" in history and "ValueError로 나가지게" not in history


async def test_final_follow_up_prompt_carries_the_uncovered_points_in_one_call() -> None:
    policy, stub = claude(reply(STEERED))
    draft = await policy.decide(final_context())
    assert draft == FollowUpDraft(prompt=STEERED, reason="분기 확인")
    assert len(stub.calls) == 1  # 무엇이 남았는지 따로 묻는 호출이 없다
    user = stub.calls[0]["user"]
    assert "required=false final=true" in user
    assert "1. 문자 종류로 가르기 — 아직 나오지 않음" in user
    assert "[지금까지의 문답]" in user and "부가 설명이 붙으면 좀 약하더라고" in user
    assert f"[학생의 직전 답] {FIRST_ANSWER}" in user


async def test_first_follow_up_is_not_marked_final() -> None:
    policy, stub = claude(
        reply("방금 '부가 설명'이라고 하셨는데, 3행의 조건은 무엇을 가르나요?", "부가 설명")
    )
    context = replace(final_context(), turns=turns(second=False), required=True, follow_up_number=1)
    assert await policy.decide(replace(context, is_final=False)) is not None
    assert "required=true final=false" in stub.calls[0]["user"]


def test_system_prompt_keeps_the_quote_and_adds_the_steering_rules() -> None:
    system = prompts.SYSTEM
    assert "반드시 학생이 방금 쓴 단어·표현을 작은따옴표로 인용하세요" in system  # 그대로 둔다
    assert "final=true이면 이 질문의 마지막 꼬리질문입니다" in system
    flat = " ".join(system.split())
    assert "아직 설명하지 않은 것이 남아 있으면 **반드시** 그중 가장 앞의 것을 겨냥하세요" in flat
    assert "학생의 말에서 출발하되 그 지점으로 이어 가야 합니다" in flat
    assert "메모의 내용을 질문 문장에 옮기지 마세요" in flat and "있는 자리**만 가리키세요" in flat
    assert "[기준]이 주어지면 그 기준 안에서만 이어 물으세요" in system  # 기준 밖으로 나가지 않는다
    assert "정답을 암시하는 말" in system


# ── 답을 먼저 말하지 않는다(결정적 검사) ──────────────────────────────────


def test_answer_words_the_student_has_not_said_may_not_appear() -> None:
    context = final_context()
    assert hint_problems(context, STEERED) == []
    assert hint_problems(context, CHASING) == []
    first, second = hint_problems(context, LEAKING)
    assert "'영어인지'" in first and "'한글인지'" in second
    assert "그 자리만 가리켜 학생이 말하게 하세요" in first
    leaked = leaked_answer_terms(
        LEAKING, ("대소문자", "영어인지", "한글인지", "알파벳"), (MAIN, FIRST_ANSWER)
    )
    assert leaked == ["영어인지", "한글인지"]


def test_words_on_the_screen_or_already_said_are_not_leaks() -> None:
    context = final_context()
    # ValueError·모름은 제출물에 그대로 있고(화면에 보인다) 학생도 말했다
    assert (
        hint_problems(
            context, "방금 'try를 걸어놨어'라고 하셨는데, ValueError가 나면 '모름'은 왜 넣나요?"
        )
        == []
    )
    # 두 글자 낱말("예외")은 질문 문장에 흔해 보지 않는다
    assert leaked_answer_terms("그 예외는 어디서 잡나요?", ("예외",), ()) == []
    # 학생이 먼저 말한 낱말은 이어 물어도 된다
    said = (*turns(), TurnRecord(TurnKind.FOLLOW_UP, "f", "대소문자가 다르면 영어라고 본 거야"))
    assert (
        hint_problems(replace(context, turns=said), "방금 '대소문자가 다르면'이라고 하셨는데요?")
        == []
    )


async def test_a_leaking_follow_up_is_sent_back_once_and_then_replaced() -> None:
    policy, stub = claude(reply(LEAKING), reply(STEERED))
    draft = await policy.decide(final_context())
    assert draft is not None and draft.prompt == STEERED
    assert len(stub.calls) == 2 and "꼬리질문이 답을 먼저 말했습니다" in stub.calls[1]["user"]

    stubborn, _ = claude(reply(LEAKING), reply(LEAKING))
    fallback = await stubborn.decide(final_context())
    # 모델이 이어 물어야 한다고 본 것은 버리지 않는다: 규칙 기반으로 하나 만들고, 그것도 답을 말하지 않는다
    assert fallback is not None and hint_problems(final_context(), fallback.prompt) == []
    assert "영어인지" not in fallback.prompt and "아직 말하지 않은 부분" in fallback.prompt


async def test_steering_does_not_relax_the_existing_grounding_checks() -> None:
    # 학생이 하지 않은 말을 인용하거나 제출물에 없는 식별자를 쓰면 여전히 버린다
    invented_quote = reply(
        STEERED.replace("ValueError로 나가지게 되는 거야", "분기를 타게 돼"), "분기를 타게 돼"
    )
    invented_fact = reply(
        "방금 'ValueError로 나가지게 되는 거야'라고 하셨는데, 그 전에 isalpha()는 무엇을 가르나요?"
    )
    for bad in (invented_quote, invented_fact):
        policy, stub = claude(bad, reply(STEERED))
        draft = await policy.decide(final_context())
        assert draft is not None and draft.prompt == STEERED and len(stub.calls) == 2
    context = final_context()
    assert not check_follow_up(SUBMISSION, context.question.anchor, STEERED, FIRST_ANSWER)


# ── 규칙 기반(체험·대체 경로) ─────────────────────────────────────────────


async def test_rule_based_final_follow_up_turns_to_what_is_still_unsaid() -> None:
    vague = (
        *turns(second=False),
        TurnRecord(TurnKind.FOLLOW_UP, FIRST_FOLLOW_UP, "그냥 예외가 나요"),
    )
    context = replace(final_context(), turns=vague)
    draft = await FakeFollowUpPolicy().decide(context)
    assert draft is not None
    assert "처음 질문에서 아직 말하지 않은 부분" in draft.prompt
    assert "'예외'" in draft.prompt  # 학생이 방금 쓴 말을 인용한다
    assert draft.reason == "'예외'라고만 해서 질문이 물은 것 가운데 아직 나오지 않은 부분으로"
    # 무엇이 빠졌는지는 말하지 않는다
    assert hint_problems(context, draft.prompt) == []
    for concept in context.question.concepts:
        assert concept.label not in draft.prompt
    assert not check_follow_up(
        SUBMISSION, context.question.anchor, draft.prompt, "그냥 예외가 나요"
    )


async def test_rule_based_follow_up_is_unchanged_when_not_final_or_nothing_is_left() -> None:
    vague = (
        *turns(second=False),
        TurnRecord(TurnKind.FOLLOW_UP, FIRST_FOLLOW_UP, "그냥 예외가 나요"),
    )
    not_final = replace(final_context(), turns=vague, is_final=False)
    draft = await FakeFollowUpPolicy().decide(not_final)
    assert draft is not None and "아직 말하지 않은 부분" not in draft.prompt

    everything = "대소문자로 영어인지 보고 ValueError면 모름, 숫자나 기호는 틀려요. 그냥 그래요"
    covered = (
        TurnRecord(TurnKind.MAIN, "q", everything),
        TurnRecord(TurnKind.FOLLOW_UP, "f", "그냥요"),
    )
    draft = await FakeFollowUpPolicy().decide(replace(final_context(), turns=covered))
    assert draft is not None and "아직 말하지 않은 부분" not in draft.prompt


# ── 유스케이스: 마지막 꼬리질문임을 알려 준다 ─────────────────────────────


class SpyPolicy:
    def __init__(self) -> None:
        self.seen: list[FollowUpContext] = []

    async def decide(self, context: FollowUpContext) -> FollowUpDraft | None:
        self.seen.append(context)
        return FollowUpDraft(prompt="조금 더 말해 주세요.", reason="확인")


@pytest.mark.parametrize(("max_follow_ups", "expected"), [(2, [False, True]), (1, [True])])
async def test_use_case_marks_the_last_follow_up(max_follow_ups: int, expected: list[bool]) -> None:
    spy = SpyPolicy()
    toolkit = replace(fake_toolkit(typed=True), follow_up_policy=spy)
    ai = StaticToolkitProvider(live=toolkit, demo=toolkit)
    repo, clock = InMemorySessionRepository(), FixedClock()
    rules = AnswerRules(max_follow_ups=max_follow_ups)
    start = StartSession(
        loader=SourceLoaderRegistry().register("sample", SampleLibrary()),
        ai=ai,
        repository=repo,
        ids=SequentialIds(),
        clock=clock,
        rules=rules,
    )
    submit = SubmitTurnAnswer(repository=repo, ai=ai, audio_store=InMemoryAudioStore(), clock=clock)
    session = await start.execute(
        StartSessionCommand(student_name="홍길동", source=SampleSource("word-count"))
    )
    item = session.questions[0]
    turn_id: str | None = item.main_turn.id
    while turn_id is not None:
        result = await submit.execute(
            SubmitTurnAnswerCommand(
                session_id=session.id,
                question_id=item.question.id,
                turn_id=turn_id,
                answer=AnswerInput(duration_sec=20, typed_transcript="단어를 세요."),
            )
        )
        turn_id = result.next_turn.id if result.next_turn else None
    assert [c.is_final for c in spy.seen] == expected
    assert [c.follow_up_number for c in spy.seen] == list(range(1, max_follow_ups + 1))
