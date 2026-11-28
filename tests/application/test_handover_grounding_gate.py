"""넘겨줘 유스케이스의 마지막 근거 관문: 정리 문장·꼬리질문·후임자 답(SPEC 6-2·6-3·6-7).

AI 포트는 스텁이다(네트워크 없음). 스텁이 근거 밖 사실을 낸 경우 유스케이스가 거르는지만 본다.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

from app.application.handover_ports import (
    BasisDraft,
    DocumentSentence,
    HandoverAi,
    HandoverDemoPack,
    HandoverFollowUpDraft,
    HandoverQuestionDraft,
    InterviewRequest,
    SentenceDraft,
    SuccessorReply,
    UploadedDocument,
)
from app.application.use_cases.handover import (
    AnswerCommand,
    AnswerResult,
    CreateHandoverCommand,
    HandoverService,
)
from app.domain.handover import (
    AskStatus,
    Handover,
    HandoverDocument,
    HandoverTask,
    QuestionKind,
    Section,
)
from app.infrastructure.handover_store import InMemoryHandoverRepository
from app.infrastructure.system import RandomIdGenerator, SecureTokenGenerator
from tests.handover_fixture import HandoverClock

ANSWER = "보통은 건축과로 보내요. 그런데 도로를 점용한 경우는 건설과로 넘겨요."
GROUNDED = "도로를 점용한 위반건축물 민원은 건설과로 넘긴다."
UNGROUNDED_DEPT = "도로를 점용한 위반건축물 민원은 건설과 도로관리팀으로 넘긴다."
UNGROUNDED_DAYS = "도로를 점용한 위반건축물 민원은 3일 안에 건설과로 넘긴다."


class NoDemo:
    def load(self) -> HandoverDemoPack | None:
        return None


@dataclass
class StubAi:
    sentences: list[SentenceDraft] = field(default_factory=list)
    follow_up: HandoverFollowUpDraft | None = None
    reply: SuccessorReply | None = None
    seen_sentences: list[DocumentSentence] = field(default_factory=list)

    async def extract(self, documents: Sequence[UploadedDocument]) -> list[str]:
        return []

    async def write(
        self, tasks: Sequence[HandoverTask], documents: Sequence[HandoverDocument]
    ) -> list[HandoverQuestionDraft]:
        return [
            HandoverQuestionDraft(task.id, QuestionKind.EXCEPTION, "애매했던 민원이 있었나요?")
            for task in tasks
        ]

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]:
        return self.sentences

    async def ask(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        return self.follow_up

    async def answer(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None:
        self.seen_sentences = list(sentences)
        return self.reply


@dataclass
class FollowUpPort:
    stub: StubAi

    async def follow_up(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        return await self.stub.ask(request)


def make_service(
    stub: StubAi, repository: InMemoryHandoverRepository | None = None
) -> HandoverService:
    ai = HandoverAi(
        tasks=stub,
        questions=stub,
        follow_up=FollowUpPort(stub),
        summarizer=stub,
        successor=stub,
    )
    return HandoverService(
        repository=repository or InMemoryHandoverRepository(),
        ai=ai,
        demo=NoDemo(),
        clock=HandoverClock(),
        ids=RandomIdGenerator(),
        tokens=SecureTokenGenerator(),
    )


def started(service: HandoverService) -> Handover:
    async def run() -> Handover:
        handover = await service.create(
            CreateHandoverCommand(
                title="건축과 위반건축물",
                owner_name="한도윤",
                departure_date=date(2026, 12, 28),
                task_names=("위반건축물 민원 접수·이관",),
            )
        )
        return await service.start(handover.id, handover.owner_token)

    return asyncio.run(run())


def answer(service: HandoverService, handover: Handover, text: str = ANSWER) -> AnswerResult:
    question = handover.questions[0]
    turn = question.turns[-1]
    command = AnswerCommand(
        handover_id=handover.id,
        question_id=question.id,
        turn_id=turn.id,
        token=handover.owner_token,
        transcript=text,
    )
    return asyncio.run(service.answer(command))


def drafts(*texts: str) -> list[SentenceDraft]:
    quote = "도로를 점용한 경우는 건설과로 넘겨요"
    return [SentenceDraft(Section.EXCEPTIONS, t, (BasisDraft(0, quote),)) for t in texts]


# ── 정리 문장 ───────────────────────────────────────────────────────────


def test_ungrounded_sentences_are_dropped() -> None:
    stub = StubAi(sentences=drafts(GROUNDED, UNGROUNDED_DEPT, UNGROUNDED_DAYS))
    service = make_service(stub)
    handover = started(service)
    result = answer(service, handover)
    changes = result.answer.changes
    assert changes is not None
    assert changes.dropped == 2
    assert changes.raw == 0
    assert [s.text for s in result.handover.sentences] == [GROUNDED]


def test_all_dropped_puts_the_raw_answer() -> None:
    stub = StubAi(sentences=drafts(UNGROUNDED_DEPT, UNGROUNDED_DAYS))
    service = make_service(stub)
    handover = started(service)
    result = answer(service, handover)
    changes = result.answer.changes
    assert changes is not None
    assert (changes.dropped, changes.raw) == (2, 1)
    [sentence] = result.handover.sentences
    assert sentence.raw
    assert sentence.text == ANSWER


def test_document_page_text_grounds_a_sentence() -> None:
    stub = StubAi(sentences=drafts(UNGROUNDED_DAYS))
    repository = InMemoryHandoverRepository()
    service = make_service(stub, repository)
    handover = repository.get(started(service).id)
    page = "접수 후 3일 이내 소관 부서로 이관한다."
    handover.documents.append(HandoverDocument(id="d1", name="처리지침.pdf", page_texts=[page]))
    repository.save(handover)
    result = answer(service, handover)
    assert [s.text for s in result.handover.sentences] == [UNGROUNDED_DAYS]
    assert result.answer.changes is not None
    assert result.answer.changes.dropped == 0


# ── 꼬리질문 ────────────────────────────────────────────────────────────


def test_grounded_follow_up_is_asked() -> None:
    prompt = "'보통은'이라고 하셨는데, 건축과로 보내지 않은 때는 어떤 경우였나요?"
    stub = StubAi(follow_up=HandoverFollowUpDraft(prompt, "보통은"))
    service = make_service(stub)
    result = answer(service, started(service))
    assert result.next_turn is not None
    assert result.next_turn.prompt == prompt


def test_ungrounded_follow_up_is_not_asked() -> None:
    for prompt in (
        "'보통은'이라고 하셨는데, 도로관리팀 주무관께는 언제 물어보세요?",
        "'보통은'이라고 하셨는데, 3쪽에 적힌 것과 다른 때는 언제였나요?",
        "'보통은'이라고 하셨는데, 도로를 점용했기 때문이죠?",
    ):
        stub = StubAi(follow_up=HandoverFollowUpDraft(prompt, "보통은"))
        service = make_service(stub)
        result = answer(service, started(service))
        assert result.next_turn is None, prompt
        assert result.question.turns[-1].prompt != prompt


# ── 후임자 답 ───────────────────────────────────────────────────────────


def ask(stub: StubAi, reply_text: str) -> AskStatus:
    service = make_service(stub)
    handover = started(service)
    answer(service, handover)
    approved = service.approve(handover.id, handover.owner_token, accept_gaps=True)
    [sentence] = approved.sentences
    stub.reply = SuccessorReply(reply_text, (sentence.id,))
    result = asyncio.run(
        service.ask(handover.id, handover.successor_token, "도로 점용 민원은 어디로 보내요?")
    )
    return result.ask.status


def test_grounded_successor_answer_is_answered() -> None:
    assert ask(StubAi(sentences=drafts(GROUNDED)), "건설과로 넘깁니다.") is AskStatus.ANSWERED


def test_ungrounded_successor_answer_is_forwarded() -> None:
    for reply in ("건설과 도로관리팀으로 넘깁니다.", "건설과 김민수 주무관에게 넘깁니다."):
        status = ask(StubAi(sentences=drafts(GROUNDED)), reply)
        assert status is AskStatus.FORWARDED, reply
