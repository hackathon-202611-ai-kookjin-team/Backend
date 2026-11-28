"""넘겨줘 대역 전환 감싸기: 시간 초과·실패·빈 결과·검사 실패에서 대본 대역으로 넘어가는가(네트워크 없음)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from app.application.handover_ports import (
    DocumentSentence,
    HandoverFollowUpDraft,
    HandoverQuestionDraft,
    InterviewRequest,
    InterviewTurn,
    SentenceDraft,
    SuccessorReply,
    UploadedDocument,
)
from app.domain.handover import (
    INTERVIEW_KINDS,
    DocumentKind,
    HandoverDocument,
    HandoverTask,
    QuestionKind,
    Section,
)
from app.infrastructure.ai.claude_handover import (
    ClaudeHandoverSummarizer,
    ClaudeInterviewFollowUp,
    ClaudeQuestionWriter,
    ClaudeSuccessorAnswerer,
    ClaudeTaskExtractor,
)
from app.infrastructure.ai.handover_fallback import (
    FallbackHandoverSummarizer,
    FallbackInterviewFollowUp,
    FallbackQuestionWriter,
    FallbackSuccessorAnswerer,
    FallbackTaskExtractor,
)

ANSWER = "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요."
GOOD_FOLLOW_UP = {
    "need_follow_up": True,
    "quoted_phrase": "보통은",
    "prompt": "'보통은'이라고 하셨는데, 건축과로 보내지 않은 때는 무엇을 보고 정하셨어요?",
}
GOOD_SUMMARY = {
    "sentences": [
        {
            "section": "exceptions",
            "text": "도로를 점용한 위반건축물 민원은 건설과로 넘긴다.",
            "basis": [{"turn": 0, "quote": "도로를 점용한 경우는 건설과로 넘겨요"}],
        }
    ]
}


class StubClaude:
    """ClaudeJsonClient 대역: 준비한 응답(또는 예외)을 차례로. `delay`만큼 기다렸다가 답한다."""

    def __init__(self, *responses: dict[str, Any] | Exception, delay: float = 0.0) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.delay = delay

    async def complete_json(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FakeTasks:
    def __init__(self) -> None:
        self.calls = 0

    async def extract(self, documents: Sequence[UploadedDocument]) -> list[str]:
        self.calls += 1
        return ["대역 업무"]


class FakeQuestions:
    async def write(
        self, tasks: Sequence[HandoverTask], documents: Sequence[HandoverDocument]
    ) -> list[HandoverQuestionDraft]:
        return [
            HandoverQuestionDraft(task_id=t.id, kind=k, prompt=f"대역 {t.name} {k.value}", day=1)
            for t in tasks
            for k in INTERVIEW_KINDS
        ]


SCRIPTED = HandoverFollowUpDraft(
    prompt="'보통은'이라고 하셨는데, 그렇지 않았던 때는요?", quote="보통은"
)


class FakeFollowUp:
    def __init__(self) -> None:
        self.calls = 0

    async def follow_up(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        self.calls += 1
        return SCRIPTED


class FakeSummarizer:
    def __init__(self) -> None:
        self.calls = 0

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]:
        self.calls += 1
        text = request.turns[-1].transcript
        return [SentenceDraft(Section.EXCEPTIONS, text, (), raw=True)]


def _request() -> InterviewRequest:
    return InterviewRequest(
        task_name="민원 접수·이관",
        kind=QuestionKind.EXCEPTION,
        question_prompt="애매했던 민원이 있었나요?",
        turns=(InterviewTurn(prompt="애매했던 민원이 있었나요?", quote=None, transcript=ANSWER),),
        anchor_excerpt="접수 후 3일 이내 소관 부서로 이관한다.",
        earlier_answers=("관계 부서는 건설과예요.",),
    )


# ── 업무 뽑기 ─────────────────────────────────────────────────────────────

DOCS = [UploadedDocument("분장표.hwp", DocumentKind.DUTY_TABLE, b"x", ("1. 민원 접수",))]


async def test_tasks_live_result_is_used() -> None:
    fallback = FakeTasks()
    wrapper = FallbackTaskExtractor(
        ClaudeTaskExtractor(StubClaude({"tasks": ["민원 접수"]}), model="m"),  # type: ignore[arg-type]
        fallback,
        timeout_sec=1,
    )
    assert await wrapper.extract(DOCS) == ["민원 접수"]
    assert fallback.calls == 0


async def test_tasks_timeout_error_or_empty_falls_back() -> None:
    for stub in (
        StubClaude({"tasks": ["늦은 업무"]}, delay=0.5),
        StubClaude(RuntimeError("offline")),
        StubClaude({"tasks": []}),
    ):
        fallback = FakeTasks()
        live = ClaudeTaskExtractor(stub, model="m")  # type: ignore[arg-type]
        wrapper = FallbackTaskExtractor(live, fallback, timeout_sec=0.05)
        assert await wrapper.extract(DOCS) == ["대역 업무"]
        assert fallback.calls == 1


# ── 질문 만들기 ───────────────────────────────────────────────────────────

TASKS = [HandoverTask(id="t2", name="둘째", order=2), HandoverTask(id="t1", name="첫째", order=1)]


async def test_questions_missing_slots_are_filled_from_fallback_in_order() -> None:
    stub = StubClaude(
        {
            "questions": [
                {
                    "kind": "people",
                    "prompt": "누구와 협의하세요?",
                    "anchor": {"document_id": "", "page": 0, "excerpt": ""},
                }
            ]
        },
        RuntimeError("offline"),  # 둘째 업무는 실패
    )
    wrapper = FallbackQuestionWriter(
        ClaudeQuestionWriter(stub, model="m"),  # type: ignore[arg-type]
        FakeQuestions(),
        timeout_sec=1,
    )
    drafts = await wrapper.write(TASKS, [])
    assert len(drafts) == 10
    assert [(d.task_id, d.kind) for d in drafts] == [
        (t, k) for t in ("t1", "t2") for k in INTERVIEW_KINDS
    ]
    people = drafts[1]
    assert people.prompt == "누구와 협의하세요?"  # 실제 AI 질문
    assert drafts[0].prompt == "대역 첫째 exception"
    assert all(d.day is None for d in drafts)  # 섞으면 날짜는 유스케이스가 나눈다


async def test_questions_timeout_uses_fallback_as_is() -> None:
    stub = StubClaude({"questions": []}, {"questions": []}, delay=0.5)
    wrapper = FallbackQuestionWriter(
        ClaudeQuestionWriter(stub, model="m"),  # type: ignore[arg-type]
        FakeQuestions(),
        timeout_sec=0.05,
    )
    drafts = await wrapper.write(TASKS, [])
    assert len(drafts) == 10 and all(d.day == 1 for d in drafts)


# ── 꼬리질문 ──────────────────────────────────────────────────────────────


def _follow_up(
    stub: StubClaude, *, timeout: float = 1.0, validate: Any = None
) -> tuple[FallbackInterviewFollowUp, FakeFollowUp]:
    fallback = FakeFollowUp()
    live = ClaudeInterviewFollowUp(stub, model="h")  # type: ignore[arg-type]
    return FallbackInterviewFollowUp(
        live, fallback, timeout_sec=timeout, validate=validate
    ), fallback


async def test_follow_up_live_none_stays_none() -> None:
    wrapper, fallback = _follow_up(
        StubClaude({"need_follow_up": False, "quoted_phrase": "", "prompt": ""})
    )
    assert await wrapper.follow_up(_request()) is None
    assert fallback.calls == 0


async def test_follow_up_timeout_or_error_falls_back() -> None:
    for stub in (StubClaude(GOOD_FOLLOW_UP, delay=0.5), StubClaude(RuntimeError("offline"))):
        wrapper, fallback = _follow_up(stub, timeout=0.05)
        assert await wrapper.follow_up(_request()) is SCRIPTED
        assert fallback.calls == 1


async def test_follow_up_validate_fails_once_then_passes() -> None:
    seen: list[tuple[str, str, str, tuple[str, ...]]] = []

    def validate(prompt: str, quote: str, last: str, context: Sequence[str]) -> list[str]:
        seen.append((prompt, quote, last, tuple(context)))
        return ["'3일'은 답이나 문서에 없습니다"] if len(seen) == 1 else []

    stub = StubClaude(GOOD_FOLLOW_UP, GOOD_FOLLOW_UP)
    wrapper, fallback = _follow_up(stub, validate=validate)
    draft = await wrapper.follow_up(_request())
    assert draft is not None and draft.quote == "보통은" and draft is not SCRIPTED
    assert fallback.calls == 0
    assert len(stub.calls) == 2
    assert "'3일'은 답이나 문서에 없습니다" in stub.calls[1]["user"]  # 문제 목록을 넣어 다시
    _prompt, quote, last, context = seen[0]
    assert quote == "보통은" and last == ANSWER
    assert "접수 후 3일 이내 소관 부서로 이관한다." in context
    assert "관계 부서는 건설과예요." in context


async def test_follow_up_validate_fails_twice_falls_back() -> None:
    stub = StubClaude(GOOD_FOLLOW_UP, GOOD_FOLLOW_UP)
    wrapper, fallback = _follow_up(stub, validate=lambda *_: ["근거 없음"])
    assert await wrapper.follow_up(_request()) is SCRIPTED
    assert len(stub.calls) == 2 and fallback.calls == 1


async def test_follow_up_invented_quote_retries_then_falls_back() -> None:
    bad = {
        "need_follow_up": True,
        "quoted_phrase": "대부분",
        "prompt": "'대부분'이라고 하셨는데요?",
    }
    stub = StubClaude(bad, bad)
    wrapper, _fallback = _follow_up(stub)
    assert await wrapper.follow_up(_request()) is SCRIPTED
    assert "직전 답에 글자 그대로 없습니다" in stub.calls[1]["user"]


async def test_follow_up_no_retry_after_half_the_time() -> None:
    stub = StubClaude(GOOD_FOLLOW_UP, GOOD_FOLLOW_UP, delay=0.06)
    wrapper, _fallback = _follow_up(stub, timeout=0.1, validate=lambda *_: ["근거 없음"])
    assert await wrapper.follow_up(_request()) is SCRIPTED
    assert len(stub.calls) == 1


async def test_follow_up_with_two_questions_retries() -> None:
    double = {
        "need_follow_up": True,
        "quoted_phrase": "보통은",
        "prompt": "'보통은'이라고 하셨는데, 판단 기준은 무엇이었나요? 기억나는 사례가 있나요?",
    }
    stub = StubClaude(double, GOOD_FOLLOW_UP)
    wrapper, fallback = _follow_up(stub)
    draft = await wrapper.follow_up(_request())
    assert draft is not None and draft.prompt == GOOD_FOLLOW_UP["prompt"]
    assert "물음표 하나" in stub.calls[1]["user"] and fallback.calls == 0


# ── 정리 ──────────────────────────────────────────────────────────────────


def _summarizer(
    stub: StubClaude, *, timeout: float = 1.0, validate: Any = None
) -> tuple[FallbackHandoverSummarizer, FakeSummarizer]:
    fallback = FakeSummarizer()
    live = ClaudeHandoverSummarizer(stub, model="s")  # type: ignore[arg-type]
    return FallbackHandoverSummarizer(
        live, fallback, timeout_sec=timeout, validate=validate
    ), fallback


async def test_summary_validate_fails_once_then_passes() -> None:
    seen: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []

    def validate(text: str, basis: Sequence[str], documents: Sequence[str]) -> list[str]:
        seen.append((text, tuple(basis), tuple(documents)))
        return ["'도로관리팀'은 답에 없습니다"] if len(seen) == 1 else []

    stub = StubClaude(GOOD_SUMMARY, GOOD_SUMMARY)
    wrapper, fallback = _summarizer(stub, validate=validate)
    drafts = await wrapper.summarize(_request())
    assert [d.text for d in drafts] == ["도로를 점용한 위반건축물 민원은 건설과로 넘긴다."]
    assert fallback.calls == 0
    assert "'도로관리팀'은 답에 없습니다" in stub.calls[1]["user"]
    _text, basis, documents = seen[0]
    assert basis == (ANSWER,)  # 근거로 든 턴의 답 전체
    assert documents == ("접수 후 3일 이내 소관 부서로 이관한다.",)


async def test_summary_validate_fails_twice_falls_back_to_raw() -> None:
    stub = StubClaude(GOOD_SUMMARY, GOOD_SUMMARY)
    wrapper, fallback = _summarizer(stub, validate=lambda *_: ["근거 없음"])
    drafts = await wrapper.summarize(_request())
    assert fallback.calls == 1 and drafts[0].raw and drafts[0].text == ANSWER


async def test_summary_bad_basis_retries_with_problem() -> None:
    bad = {
        "sentences": [
            {
                "section": "exceptions",
                "text": "건설과로 넘긴다.",
                "basis": [{"turn": 0, "quote": "건설과로 넘긴다"}],
            }
        ]
    }
    stub = StubClaude(bad, GOOD_SUMMARY)
    wrapper, fallback = _summarizer(stub)
    drafts = await wrapper.summarize(_request())
    assert drafts[0].basis[0].quote == "도로를 점용한 경우는 건설과로 넘겨요"
    assert "글자 그대로" in stub.calls[1]["user"] and fallback.calls == 0


async def test_summary_timeout_error_or_empty_falls_back() -> None:
    for stub in (
        StubClaude(GOOD_SUMMARY, delay=0.5),
        StubClaude(RuntimeError("offline")),
        StubClaude({"sentences": []}),
    ):
        wrapper, fallback = _summarizer(stub, timeout=0.05)
        drafts = await wrapper.summarize(_request())
        assert fallback.calls == 1 and drafts[0].raw


def _request_with(answer: str) -> InterviewRequest:
    base = _request()
    turn = InterviewTurn(prompt=base.question_prompt, quote=None, transcript=answer)
    return InterviewRequest(
        task_name=base.task_name,
        kind=base.kind,
        question_prompt=base.question_prompt,
        turns=(turn,),
    )


async def test_summary_empty_for_a_closing_answer_is_trusted() -> None:
    for answer in ("네 그게 다예요.", "그건 그때그때 달라요.", "딱히 정해진 건 없어요"):
        stub = StubClaude({"sentences": []})
        wrapper, fallback = _summarizer(stub)
        assert await wrapper.summarize(_request_with(answer)) == []
        assert fallback.calls == 0 and len(stub.calls) == 1


async def test_summary_empty_for_a_substantive_answer_falls_back() -> None:
    long_answer = (
        "민원인이 서류를 늦게 내면 접수는 일단 받아 두고 보완 요청을 먼저 보낸 다음에 "
        "처리 기한을 다시 잡아서 알려 드려요."
    )
    for answer in ("작년엔 12건 정도였어요.", "주로 도로관리팀이 해요.", long_answer):
        wrapper, fallback = _summarizer(StubClaude({"sentences": []}))
        drafts = await wrapper.summarize(_request_with(answer))
        assert fallback.calls == 1 and drafts[0].raw and drafts[0].text == answer


async def test_summary_failure_for_a_closing_answer_still_falls_back() -> None:
    for stub in (StubClaude(GOOD_SUMMARY, delay=0.5), StubClaude(RuntimeError("offline"))):
        wrapper, fallback = _summarizer(stub, timeout=0.05)
        await wrapper.summarize(_request_with("그 정도예요."))
        assert fallback.calls == 1


# ── 후임자 답 ─────────────────────────────────────────────────────────────


def _doc_sentences() -> list[DocumentSentence]:
    return [
        DocumentSentence(
            id="s1",
            task_name="민원 접수",
            section=Section.PROCEDURE,
            text="접수 후 3일 이내 소관 부서로 이관한다.",
        ),
        DocumentSentence(
            id="s2",
            task_name="민원 접수",
            section=Section.PEOPLE,
            text="도로를 점용한 경우는 건설과로 넘긴다.",
        ),
    ]


class FakeSuccessorAnswerer:
    def __init__(self, reply: SuccessorReply | None = None) -> None:
        self.reply = reply
        self.calls = 0

    async def answer(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None:
        self.calls += 1
        return self.reply


GOOD_REPLY = SuccessorReply(answer="건설과로 넘기면 돼요.", sentence_ids=("s2",))


def _successor(
    stub: StubClaude, timeout: float = 1.0
) -> tuple[FallbackSuccessorAnswerer, FakeSuccessorAnswerer]:
    fallback = FakeSuccessorAnswerer(SuccessorReply(answer="대역 답이에요.", sentence_ids=("s1",)))
    live = ClaudeSuccessorAnswerer(stub, model="h")  # type: ignore[arg-type]
    wrapper = FallbackSuccessorAnswerer(live, fallback, timeout_sec=timeout)
    return wrapper, fallback


async def test_successor_answered_returns_live_reply() -> None:
    stub = StubClaude({"answer": "건설과로 넘기면 돼요.", "sentence_ids": ["s2"]})
    wrapper, fallback = _successor(stub)
    reply = await wrapper.answer("도로 점용은 누구한테요?", _doc_sentences())
    assert reply is not None and reply.answer == "건설과로 넘기면 돼요."
    assert fallback.calls == 0


async def test_successor_null_answer_returns_none_without_fallback() -> None:
    stub = StubClaude({"answer": None, "sentence_ids": None})
    wrapper, fallback = _successor(stub)
    reply = await wrapper.answer("문서에 없는 질문", _doc_sentences())
    assert reply is None and fallback.calls == 0


async def test_successor_timeout_falls_back() -> None:
    stub = StubClaude({"answer": "건설과로요.", "sentence_ids": ["s2"]}, delay=0.5)
    wrapper, fallback = _successor(stub, timeout=0.05)
    reply = await wrapper.answer("질문", _doc_sentences())
    assert fallback.calls == 1 and reply is not None and "대역" in reply.answer


async def test_successor_exception_falls_back() -> None:
    stub = StubClaude(RuntimeError("offline"))
    wrapper, fallback = _successor(stub)
    await wrapper.answer("질문", _doc_sentences())
    assert fallback.calls == 1


async def test_successor_bad_grounding_retries_then_falls_back() -> None:
    bad = {"answer": "건설과 도로과로요.", "sentence_ids": ["s2"]}

    def strict_validate(answer: str, sentence_texts: Sequence[str]) -> list[str]:
        if "도로과" in answer:
            return ["근거 문장에 없는 '도로과'"]
        return []

    stub = StubClaude(bad, bad)
    fallback = FakeSuccessorAnswerer(SuccessorReply(answer="대역 답이에요.", sentence_ids=("s1",)))
    live = ClaudeSuccessorAnswerer(stub, model="h")  # type: ignore[arg-type]
    wrapper = FallbackSuccessorAnswerer(live, fallback, timeout_sec=1.0, validate=strict_validate)
    await wrapper.answer("질문", _doc_sentences())
    assert fallback.calls == 1 and len(stub.calls) == 2


# ── 질문 근거 검사 ──────────────────────────────────────────────────────────


def _doc_with_page(page_text: str) -> HandoverDocument:
    return HandoverDocument(id="doc1", kind=DocumentKind.DUTY_TABLE, page_texts=[page_text])


async def test_questions_validate_passes_keeps_question() -> None:
    """앵커 쪽 글자에 사실이 있으면 질문이 그대로 남는다."""
    page_text = "접수 후 3일 이내 소관 부서로 이관한다."
    stub = StubClaude(
        {
            "questions": [
                {
                    "kind": "exception",
                    "prompt": "3일 이내에 처리 못 한 경우는요?",
                    "anchor": {"document_id": "doc1", "page": 1, "excerpt": page_text},
                }
            ]
        }
    )
    wrapper = FallbackQuestionWriter(
        ClaudeQuestionWriter(stub, model="m"),  # type: ignore[arg-type]
        FakeQuestions(),
        timeout_sec=1,
        validate=lambda prompt, excerpt, page: [],  # 항상 통과
    )
    drafts = await wrapper.write(TASKS, [_doc_with_page(page_text)])
    exception_drafts = [d for d in drafts if d.kind == QuestionKind.EXCEPTION and d.task_id == "t1"]
    assert exception_drafts[0].prompt == "3일 이내에 처리 못 한 경우는요?"


async def test_questions_validate_fails_replaced_by_fallback() -> None:
    """근거 검사에 걸린 질문은 버려지고 빠진 자리를 대역이 채운다."""
    page_text = "접수 후 3일 이내 소관 부서로 이관한다."
    stub = StubClaude(
        {
            "questions": [
                {
                    "kind": "exception",
                    "prompt": "99일 이내에 처리 못 한 경우는요?",  # 99일은 쪽 글자에 없다
                    "anchor": {"document_id": "doc1", "page": 1, "excerpt": page_text},
                }
            ]
        }
    )

    def _validate(prompt: str, excerpt: str, page_text: str) -> list[str]:
        if "99" in prompt and "99" not in page_text:
            return ["질문의 숫자 '99'이(가) 짚은 쪽 글자에 없습니다"]
        return []

    wrapper = FallbackQuestionWriter(
        ClaudeQuestionWriter(stub, model="m"),  # type: ignore[arg-type]
        FakeQuestions(),
        timeout_sec=1,
        validate=_validate,
    )
    drafts = await wrapper.write(TASKS, [_doc_with_page(page_text)])
    exception_t1 = [d for d in drafts if d.kind == QuestionKind.EXCEPTION and d.task_id == "t1"]
    # 대역 질문으로 채워진다
    assert exception_t1[0].prompt.startswith("대역")
    assert len(drafts) == 10  # 모든 (업무, 유형) 자리가 채워져 있다
