"""넘겨줘 답하기: 꼬리질문과 정리를 동시에 부른다(차례로 부르면 두 시간의 합만큼 기다린다)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import pytest

from app.application.handover_ports import (
    BasisDraft,
    HandoverFollowUpDraft,
    InterviewRequest,
    SentenceDraft,
)
from app.domain.handover import Section
from tests.application.test_handover_grounding_gate import (
    GROUNDED,
    StubAi,
    answer,
    make_service,
    started,
)

DELAY = 0.3
PROMPT = "'보통은'이라고 하셨는데, 건축과로 보내지 않은 때는 어떤 경우였나요?"


@dataclass
class SlowAi(StubAi):
    """꼬리질문·정리가 각각 DELAY초 걸리는 AI. 실패시킬 쪽을 고를 수 있다."""

    fail_follow_up: bool = False
    fail_summary: bool = False

    async def ask(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        await asyncio.sleep(DELAY)
        if self.fail_follow_up:
            raise RuntimeError("꼬리질문 실패")
        return self.follow_up

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]:
        await asyncio.sleep(DELAY)
        if self.fail_summary:
            raise RuntimeError("정리 실패")
        return self.sentences


def slow_ai(**kwargs: bool) -> SlowAi:
    return SlowAi(
        sentences=[
            SentenceDraft(
                Section.EXCEPTIONS,
                GROUNDED,
                (BasisDraft(0, "도로를 점용한 경우는 건설과로 넘겨요"),),
            )
        ],
        follow_up=HandoverFollowUpDraft(PROMPT, "보통은"),
        **kwargs,
    )


def test_follow_up_and_summary_run_at_the_same_time() -> None:
    service = make_service(slow_ai())
    handover = started(service)
    began = time.perf_counter()
    result = answer(service, handover)
    took = time.perf_counter() - began
    assert took < DELAY * 1.8, f"차례로 부른 것 같다: {took:.2f}초"  # 차례로면 2 × DELAY 이상
    assert result.next_turn is not None and result.next_turn.prompt == PROMPT
    assert result.answer.changes is not None and len(result.answer.changes.added) == 1


def test_a_failed_follow_up_still_keeps_the_summary() -> None:
    service = make_service(slow_ai(fail_follow_up=True))
    handover = started(service)
    result = answer(service, handover)
    assert result.next_turn is None  # 꼬리질문 없이 넘어간다
    assert result.answer.changes is not None and len(result.answer.changes.added) == 1


def test_a_failed_summary_is_still_an_error() -> None:
    service = make_service(slow_ai(fail_summary=True))
    handover = started(service)
    with pytest.raises(RuntimeError, match="정리 실패"):
        answer(service, handover)
