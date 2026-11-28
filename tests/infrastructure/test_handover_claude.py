"""넘겨줘 실제 Claude 구현(스텁 클라이언트, 네트워크 없음): 모델 출력을 코드가 어떻게 거르는가."""

from __future__ import annotations

import json
from typing import Any

from app.application.handover_ports import (
    DocumentSentence,
    InterviewRequest,
    InterviewTurn,
    UploadedDocument,
)
from app.domain.handover import (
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
from app.infrastructure.ai.prompts import handover as prompts

PAGE_1 = "제3조(접수) 민원을 접수하면 소관을 확인한다.\n접수 후 3일 이내 소관 부서로 이관한다."
PAGE_2 = "제5조(협의) 필요하면 관계 부서와 협의한다."
ANSWER = "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요."


class StubClaude:
    """ClaudeJsonClient 대역: 미리 준비한 응답(또는 예외)을 차례로 돌려준다."""

    def __init__(self, *responses: dict[str, Any] | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete_json(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _documents() -> list[HandoverDocument]:
    return [
        HandoverDocument(id="d1", name="업무분장표.hwp", kind=DocumentKind.DUTY_TABLE),
        HandoverDocument(
            id="d2", name="처리지침.pdf", kind=DocumentKind.MANUAL, page_texts=[PAGE_1, PAGE_2]
        ),
    ]


def _request(*turns: InterviewTurn, **extra: Any) -> InterviewRequest:
    return InterviewRequest(
        task_name="위반건축물 민원 접수·이관",
        kind=QuestionKind.EXCEPTION,
        question_prompt="지침에는 '3일 이내 이관한다'고 돼 있는데, 애매했던 민원이 있었나요?",
        turns=turns,
        **extra,
    )


MAIN = InterviewTurn(prompt="애매했던 민원이 있었나요?", quote=None, transcript=ANSWER)


# ── 업무 뽑기 ─────────────────────────────────────────────────────────────


async def test_tasks_come_from_duty_table_and_manual_text() -> None:
    stub = StubClaude({"tasks": ["민원 접수·이관", " 민원 접수·이관 ", "현장조사", "", *"abcdef"]})
    extractor = ClaudeTaskExtractor(stub, model="m")  # type: ignore[arg-type]
    names = await extractor.extract(
        [
            UploadedDocument("분장표.hwp", DocumentKind.DUTY_TABLE, b"x", ("1. 민원 접수",)),
            UploadedDocument("지침.pdf", DocumentKind.MANUAL, b"x", (PAGE_1,)),
            UploadedDocument("법령.pdf", DocumentKind.LAW, b"x", ("법령 본문",)),
        ]
    )
    assert names == ["민원 접수·이관", "현장조사", "a", "b", "c", "d"]  # 중복·빈 이름 빼고 6개까지
    user = stub.calls[0]["user"]
    assert "1. 민원 접수" in user and "3일 이내" in user
    assert "법령 본문" not in user  # 업무분장표·매뉴얼이 있으면 그것만


async def test_tasks_without_page_text_skip_the_call() -> None:
    stub = StubClaude()
    extractor = ClaudeTaskExtractor(stub, model="m")  # type: ignore[arg-type]
    assert await extractor.extract([UploadedDocument("a.hwp", DocumentKind.DUTY_TABLE, b"x")]) == []
    assert stub.calls == []


# ── 질문 만들기 ───────────────────────────────────────────────────────────


def _item(kind: str, prompt: str, excerpt: str = "", page: int = 1, doc: str = "d2") -> Any:
    return {
        "kind": kind,
        "prompt": prompt,
        "anchor": {"document_id": doc, "page": page, "excerpt": excerpt},
    }


async def test_questions_keep_real_excerpts_and_drop_invented_ones() -> None:
    stub = StubClaude(
        {
            "questions": [
                _item(
                    "exception",
                    "지침에는 '3일 이내'라는데, 애매했던 적이 있었나요?",
                    "접수 후 3일 이내 소관 부서로 이관한다.",
                ),
                # 쪽을 잘못 적었다 → 같은 문서의 맞는 쪽으로
                _item(
                    "people",
                    "주로 어느 부서와 협의하세요?",
                    "필요하면 관계 부서와 협의한다.",
                    page=1,
                ),
                # 문서에 없는 문장 → anchor만 None, 질문은 살린다
                _item("schedule", "해마다 언제 정리하세요?", "매년 1월에 대장을 정리한다."),
                # 쪽 번호가 든 질문 → 버린다
                _item(
                    "mistake",
                    "2쪽의 이관 단계에서 자주 하는 실수는요?",
                    "필요하면 관계 부서와 협의한다.",
                ),
                # 같은 유형 두 번째 → 버린다
                _item("exception", "또 다른 예외가 있나요?"),
                {
                    "kind": "practice",
                    "prompt": "지침과 실제가 다른 점이 있나요?",
                    "anchor": {"document_id": "", "page": 0, "excerpt": ""},
                },
            ]
        }
    )
    writer = ClaudeQuestionWriter(stub, model="m")  # type: ignore[arg-type]
    task = HandoverTask(id="t1", name="민원 접수·이관", order=1)
    drafts = await writer.write([task], _documents())
    by_kind = {d.kind: d for d in drafts}
    assert [d.kind for d in drafts] == [
        QuestionKind.EXCEPTION,
        QuestionKind.PEOPLE,
        QuestionKind.SCHEDULE,
        QuestionKind.PRACTICE,
    ]
    assert by_kind[QuestionKind.EXCEPTION].anchor is not None
    assert by_kind[QuestionKind.EXCEPTION].anchor.page == 1
    people = by_kind[QuestionKind.PEOPLE].anchor
    assert people is not None and (people.document_id, people.page) == ("d2", 2)
    assert by_kind[QuestionKind.SCHEDULE].anchor is None
    assert by_kind[QuestionKind.PRACTICE].anchor is None
    assert all(d.day is None and d.task_id == "t1" for d in drafts)
    user = stub.calls[0]["user"]
    assert "id=d2" in user and "<2쪽>" in user and "관계 부서와 협의" in user


async def test_questions_one_call_per_task_and_a_failed_task_is_left_empty() -> None:
    stub = StubClaude(
        {"questions": [_item("people", "누구와 협의하세요?", "필요하면 관계 부서와 협의한다.")]},
        RuntimeError("offline"),
    )
    writer = ClaudeQuestionWriter(stub, model="m")  # type: ignore[arg-type]
    tasks = [
        HandoverTask(id="t2", name="둘째", order=2),
        HandoverTask(id="t1", name="첫째", order=1),
    ]
    drafts = await writer.write(tasks, _documents())
    assert len(stub.calls) == 2
    assert "[업무] 첫째" in stub.calls[0]["user"]  # 중요도 순서대로
    assert [d.task_id for d in drafts] == ["t1"]


# ── 꼬리질문 ──────────────────────────────────────────────────────────────


async def test_follow_up_quotes_the_last_answer() -> None:
    stub = StubClaude(
        {
            "need_follow_up": True,
            "quoted_phrase": "보통은",
            "prompt": "'보통은'이라고 하셨는데, 건축과로 보내지 않은 때는 무엇을 보고 정하셨어요?",
        }
    )
    follow = ClaudeInterviewFollowUp(stub, model="h")  # type: ignore[arg-type]
    request = _request(
        MAIN,
        anchor_excerpt="접수 후 3일 이내 소관 부서로 이관한다.",
        anchor_page_text=PAGE_1,
        earlier_answers=("관계 부서는 건설과 도로관리팀이에요.",),
    )
    draft = await follow.follow_up(request)
    assert draft is not None and draft.quote == "보통은"
    call = stub.calls[0]
    assert call["fast"] is True and call["model"] == "h"
    assert "건설과 도로관리팀" in call["user"]  # 이미 들은 답(다시 묻지 않게)
    assert "제3조(접수)" in call["user"]  # 짚은 쪽의 글자
    assert "판단 기준, 실제 사례" in call["user"]  # 유형별 목표


async def test_follow_up_with_invented_quote_is_none() -> None:
    stub = StubClaude(
        {"need_follow_up": True, "quoted_phrase": "대부분", "prompt": "'대부분'이라고 하셨는데요?"}
    )
    follow = ClaudeInterviewFollowUp(stub, model="h")  # type: ignore[arg-type]
    assert await follow.follow_up(_request(MAIN)) is None


async def test_follow_up_not_needed_or_not_allowed() -> None:
    stub = StubClaude({"need_follow_up": False, "quoted_phrase": "", "prompt": ""})
    follow = ClaudeInterviewFollowUp(stub, model="h")  # type: ignore[arg-type]
    assert await follow.follow_up(_request(MAIN)) is None
    assert len(stub.calls) == 1
    none = InterviewTurn(prompt="예외가 있었나요?", quote=None, transcript="없어요")
    assert await follow.follow_up(_request(none)) is None
    twice = (
        MAIN,
        InterviewTurn(prompt="'보통은'…?", quote="보통은", transcript="도로 점용이면요."),
        InterviewTurn(prompt="'점용'…?", quote="점용", transcript="그때그때 달라요."),
    )
    assert await follow.follow_up(_request(*twice)) is None
    assert len(stub.calls) == 1  # "없어요"류·이미 2번은 부르지도 않는다


# ── 정리 ──────────────────────────────────────────────────────────────────


async def test_summary_keeps_only_sentences_with_verbatim_basis_in_this_turn() -> None:
    follow_turn = InterviewTurn(
        prompt="'보통은'이라고 하셨는데요?",
        quote="보통은",
        transcript="지적도랑 현장 사진을 같이 놓고 봐요.",
    )
    stub = StubClaude(
        {
            "sentences": [
                {
                    "section": "exceptions",
                    "text": "도로 점용 여부는 지적도와 현장 사진을 같이 놓고 판단한다.",
                    "basis": [{"turn": 1, "quote": "지적도랑 현장 사진을 같이 놓고 봐요"}],
                },
                {  # 인용을 고쳐 썼다
                    "section": "exceptions",
                    "text": "현장 사진을 본다.",
                    "basis": [{"turn": 1, "quote": "현장 사진을 본다"}],
                },
                {  # 앞 턴만 근거(이미 정리된 내용)
                    "section": "exceptions",
                    "text": "도로를 점용한 경우는 건설과로 넘긴다.",
                    "basis": [{"turn": 0, "quote": "도로를 점용한 경우는 건설과로 넘겨요"}],
                },
                {"section": "nope", "text": "칸이 없다.", "basis": []},
            ]
        }
    )
    summarizer = ClaudeHandoverSummarizer(stub, model="s")  # type: ignore[arg-type]
    drafts = await summarizer.summarize(_request(MAIN, follow_turn))
    assert [d.text for d in drafts] == ["도로 점용 여부는 지적도와 현장 사진을 같이 놓고 판단한다."]
    assert drafts[0].section is Section.EXCEPTIONS and not drafts[0].raw
    user = stub.calls[0]["user"]
    assert "[턴 0]" in user and "턴 1" in user


# ── 후임자 답 ─────────────────────────────────────────────────────────────


def _sentences() -> list[DocumentSentence]:
    return [
        DocumentSentence(
            id="s1",
            task_name="위반건축물 민원 접수·이관",
            section=Section.PROCEDURE,
            text="접수 후 3일 이내 소관 부서로 이관한다.",
        ),
        DocumentSentence(
            id="s2",
            task_name="위반건축물 민원 접수·이관",
            section=Section.PEOPLE,
            text="도로를 점용한 경우는 건설과로 넘긴다.",
        ),
        DocumentSentence(
            id="s3",
            task_name="위반건축물 민원 접수·이관",
            section=Section.EXCEPTIONS,
            text="예외적으로 도시과 협의가 필요할 수 있다.",
        ),
    ]


async def test_handover_successor_answered_with_valid_ids() -> None:
    stub = StubClaude(
        {"answer": "도로를 점용한 경우는 건설과로 넘기면 돼요.", "sentence_ids": ["s2"]}
    )
    answerer = ClaudeSuccessorAnswerer(stub, model="h")  # type: ignore[arg-type]
    reply = await answerer.answer("도로 점용 민원은 누구한테 넘겨요?", _sentences())
    assert reply is not None
    assert reply.sentence_ids == ("s2",)
    assert "건설과" in reply.answer
    call = stub.calls[0]
    assert "도로 점용 민원은" in call["user"]
    assert "id=s1" in call["user"] and "id=s2" in call["user"]


async def test_handover_successor_null_answer_returns_none() -> None:
    stub = StubClaude({"answer": None, "sentence_ids": None})
    answerer = ClaudeSuccessorAnswerer(stub, model="h")  # type: ignore[arg-type]
    assert await answerer.answer("문서에 없는 질문이에요", _sentences()) is None


async def test_handover_successor_invalid_ids_dropped() -> None:
    stub = StubClaude({"answer": "건설과로 넘겨요.", "sentence_ids": ["s2", "s999"]})
    answerer = ClaudeSuccessorAnswerer(stub, model="h")  # type: ignore[arg-type]
    reply = await answerer.answer("누구한테 넘겨요?", _sentences())
    assert reply is not None and reply.sentence_ids == ("s2",)


async def test_handover_successor_all_invalid_ids_returns_none() -> None:
    stub = StubClaude({"answer": "건설과로 넘겨요.", "sentence_ids": ["s999", "s888"]})
    answerer = ClaudeSuccessorAnswerer(stub, model="h")  # type: ignore[arg-type]
    assert await answerer.answer("누구한테 넘겨요?", _sentences()) is None


async def test_handover_successor_empty_sentences_returns_none() -> None:
    stub = StubClaude()
    answerer = ClaudeSuccessorAnswerer(stub, model="h")  # type: ignore[arg-type]
    assert await answerer.answer("질문이에요", []) is None
    assert stub.calls == []


# ── 프롬프트 ──────────────────────────────────────────────────────────────


def test_follow_up_prompt_carries_spec_6_2() -> None:
    system = prompts.FOLLOW_UP_SYSTEM
    for phrase in (
        "글자 그대로",  # 인용
        '"보통은", "대체로", "그때그때"',
        '"거기", "그분", "담당자한테"',
        "절차만 있고 이유가 없음",
        "지침과 실제가 다른 점",
        "지어낸 말·사실",
        "답을 미리 말해 주기",
        "쪽·줄 번호",
        "민원인 개인정보",
        "탓하는 말투",
        "이미 답한 것",
        "업무 밖",
    ):
        assert phrase in system, phrase
    assert "글자 그대로" in prompts.QUESTIONS_SYSTEM
    assert "글자 그대로" in prompts.SUMMARY_SYSTEM and "~한다" in prompts.SUMMARY_SYSTEM


def test_structured_output_schemas_have_no_one_of() -> None:
    """구조화 출력 스키마에 `oneOf`가 없어야 한다. Claude API가 이 꼴을 400으로 거부한다."""
    schemas = [
        prompts.TASKS_SCHEMA,
        prompts.QUESTIONS_SCHEMA,
        prompts.FOLLOW_UP_SCHEMA,
        prompts.SUMMARY_SCHEMA,
        prompts.SUCCESSOR_SCHEMA,
        prompts.VOICE_EDIT_SCHEMA,
    ]
    for schema in schemas:
        dumped = json.dumps(schema)
        assert "oneOf" not in dumped, f"oneOf found in schema: {dumped[:200]}"
