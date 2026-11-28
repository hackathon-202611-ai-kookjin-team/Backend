"""말로 고치기 유스케이스 테스트 (Issue #18).

AI 포트는 스텁으로 교체한다(네트워크 없음).
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import pytest

from app.application.handover_ports import (
    BasisDraft,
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
    CreateHandoverCommand,
    HandoverService,
    VoiceEditApplyResult,
    VoiceEditCommand,
)
from app.domain.handover import (
    Handover,
    HandoverDocument,
    HandoverTask,
    ProposalNotFoundError,
    ProposalStaleError,
    QuestionKind,
    Section,
    VoiceEditSentenceDraft,
)
from app.infrastructure.handover_store import InMemoryHandoverRepository
from app.infrastructure.system import RandomIdGenerator, SecureTokenGenerator
from tests.handover_fixture import HandoverClock

INSTRUCTION = "절차를 더 명확하게 고쳐 주세요"


class NoDemo:
    def load(self) -> HandoverDemoPack | None:
        return None


@dataclass
class StubVoiceEditor:
    result: list[VoiceEditSentenceDraft] | None = None

    async def rewrite(
        self,
        task_name: str,
        sentences: object,
        answer_transcripts: list[str],
        instruction: str,
    ) -> list[VoiceEditSentenceDraft] | None:
        return self.result


@dataclass
class StubAi:
    voice_editor: StubVoiceEditor | None = None

    async def extract(self, documents: Sequence[UploadedDocument]) -> list[str]:
        return []

    async def write(
        self, tasks: Sequence[HandoverTask], documents: Sequence[HandoverDocument]
    ) -> list[HandoverQuestionDraft]:
        return [
            HandoverQuestionDraft(task.id, QuestionKind.EXCEPTION, "예외 케이스가 있었나요?")
            for task in tasks
        ]

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]:
        return [SentenceDraft(Section.PROCEDURE, "원래 문장입니다.", (BasisDraft(0, "원래"),))]

    async def ask(self, request: InterviewRequest) -> None:
        return None

    async def answer(self, question: str, sentences: object) -> SuccessorReply | None:
        return None


@dataclass
class FollowUpPort:
    stub: StubAi

    async def follow_up(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        return await self.stub.ask(request)


def make_service(
    stub_ai: StubAi,
    repository: InMemoryHandoverRepository | None = None,
) -> HandoverService:
    ai = HandoverAi(
        tasks=stub_ai,
        questions=stub_ai,
        follow_up=FollowUpPort(stub_ai),  # type: ignore[arg-type]
        summarizer=stub_ai,
        successor=stub_ai,
        voice_editor=stub_ai.voice_editor,
    )
    return HandoverService(
        repository=repository or InMemoryHandoverRepository(),
        ai=ai,
        demo=NoDemo(),
        clock=HandoverClock(),
        ids=RandomIdGenerator(),
        tokens=SecureTokenGenerator(),
    )


def _started(service: HandoverService) -> Handover:
    async def run() -> Handover:
        handover = await service.create(
            CreateHandoverCommand(
                title="위반건축물 업무",
                owner_name="한도윤",
                departure_date=date(2026, 12, 28),
                task_names=("민원 처리",),
            )
        )
        return await service.start(handover.id, handover.owner_token)

    return asyncio.run(run())


def _answer(service: HandoverService, handover: Handover) -> Handover:
    question = handover.questions[0]
    turn = question.turns[-1]
    result = asyncio.run(
        service.answer(
            AnswerCommand(
                handover_id=handover.id,
                question_id=question.id,
                turn_id=turn.id,
                token=handover.owner_token,
                transcript="보통은 건축과로 이관합니다.",
            )
        )
    )
    return result.handover


def _propose(
    service: HandoverService,
    handover: Handover,
    sentence_id: str,
    instruction: str = INSTRUCTION,
) -> object:
    return asyncio.run(
        service.propose_voice_edit(
            VoiceEditCommand(
                handover_id=handover.id,
                token=handover.owner_token,
                sentence_ids=[sentence_id],
                device_transcript=instruction,
            )
        )
    )


# ── 제안 만들기 ──


def test_propose_returns_proposal_with_before_and_after() -> None:
    after = [VoiceEditSentenceDraft(section="procedure", text="고친 문장입니다.")]
    stub = StubAi(voice_editor=StubVoiceEditor(result=after))
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id

    proposal = _propose(service, handover, sid)

    assert proposal.sentence_ids == [sid]
    assert len(proposal.before) == 1
    assert proposal.before[0].id == sid
    assert proposal.after == after
    assert not proposal.fallback


def test_propose_fallback_when_ai_returns_none() -> None:
    stub = StubAi(voice_editor=StubVoiceEditor(result=None))
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id

    proposal = _propose(service, handover, sid)

    assert proposal.fallback
    assert len(proposal.after) == 1
    assert proposal.after[0].text == handover.sentences[0].text


def test_propose_fallback_when_no_voice_editor() -> None:
    stub = StubAi(voice_editor=None)
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id

    proposal = _propose(service, handover, sid)

    assert proposal.fallback


def test_propose_raises_on_empty_sentence_ids() -> None:
    stub = StubAi()
    service = make_service(stub)
    handover = _started(service)

    with pytest.raises(Exception, match="선택한 문장이 없어요"):
        asyncio.run(
            service.propose_voice_edit(
                VoiceEditCommand(
                    handover_id=handover.id,
                    token=handover.owner_token,
                    sentence_ids=[],
                    device_transcript=INSTRUCTION,
                )
            )
        )


def test_propose_raises_on_too_many_sentence_ids() -> None:
    stub = StubAi()
    service = make_service(stub)
    handover = _started(service)

    with pytest.raises(Exception, match="최대 5개"):
        asyncio.run(
            service.propose_voice_edit(
                VoiceEditCommand(
                    handover_id=handover.id,
                    token=handover.owner_token,
                    sentence_ids=["s1", "s2", "s3", "s4", "s5", "s6"],
                    device_transcript=INSTRUCTION,
                )
            )
        )


def test_propose_stores_proposal_in_handover() -> None:
    repo = InMemoryHandoverRepository()
    stub = StubAi(
        voice_editor=StubVoiceEditor(result=[VoiceEditSentenceDraft("procedure", "고침")])
    )
    service = make_service(stub, repository=repo)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id

    proposal = _propose(service, handover, sid)

    saved = repo.get(handover.id)
    assert any(p.id == proposal.id for p in saved.voice_edit_proposals)


# ── 반영하기 ──


def test_apply_updates_first_selected_sentence() -> None:
    after = [VoiceEditSentenceDraft(section="procedure", text="고친 문장")]
    stub = StubAi(voice_editor=StubVoiceEditor(result=after))
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id
    proposal = _propose(service, handover, sid)

    result: VoiceEditApplyResult = asyncio.run(
        service.apply_voice_edit(handover.id, handover.owner_token, proposal.id)
    )

    updated = next(s for s in result.sentences if s.id == sid)
    assert updated.text == "고친 문장"
    assert updated.edited


def test_apply_sets_original_text() -> None:
    original_text = None
    stub = StubAi(
        voice_editor=StubVoiceEditor(result=[VoiceEditSentenceDraft("procedure", "고침")])
    )
    service = make_service(stub)
    handover = _answer(service, _started(service))
    original_text = handover.sentences[0].text
    sid = handover.sentences[0].id
    proposal = _propose(service, handover, sid)

    asyncio.run(service.apply_voice_edit(handover.id, handover.owner_token, proposal.id))

    # 직접 handover에서 확인
    repo = service._repo  # type: ignore[attr-defined]
    h = repo.get(handover.id)
    s = next(x for x in h.sentences if x.id == sid)
    assert s.original_text == original_text


def test_apply_raises_proposal_stale_when_text_changed() -> None:
    after = [VoiceEditSentenceDraft(section="procedure", text="고친 문장")]
    stub = StubAi(voice_editor=StubVoiceEditor(result=after))
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id
    proposal = _propose(service, handover, sid)

    # 직접 문장을 변경해 stale 상태 만들기
    repo = service._repo  # type: ignore[attr-defined]
    h = repo.get(handover.id)
    s = next(x for x in h.sentences if x.id == sid)
    s.text = "다른 텍스트로 바뀜"
    repo.save(h)

    with pytest.raises(ProposalStaleError):
        asyncio.run(service.apply_voice_edit(handover.id, handover.owner_token, proposal.id))


def test_apply_raises_proposal_not_found() -> None:
    stub = StubAi()
    service = make_service(stub)
    handover = _started(service)

    with pytest.raises(ProposalNotFoundError):
        asyncio.run(service.apply_voice_edit(handover.id, handover.owner_token, "nonexistent"))


def test_apply_marks_proposal_applied() -> None:
    after = [VoiceEditSentenceDraft(section="procedure", text="고침")]
    stub = StubAi(voice_editor=StubVoiceEditor(result=after))
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id
    proposal = _propose(service, handover, sid)

    asyncio.run(service.apply_voice_edit(handover.id, handover.owner_token, proposal.id))

    repo = service._repo  # type: ignore[attr-defined]
    h = repo.get(handover.id)
    p = h.voice_edit_proposal(proposal.id)
    assert p.applied


# ── 버리기 ──


def test_discard_removes_proposal() -> None:
    after = [VoiceEditSentenceDraft(section="procedure", text="고침")]
    stub = StubAi(voice_editor=StubVoiceEditor(result=after))
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id
    proposal = _propose(service, handover, sid)

    service.discard_voice_edit(handover.id, handover.owner_token, proposal.id)

    repo = service._repo  # type: ignore[attr-defined]
    h = repo.get(handover.id)
    assert all(p.id != proposal.id for p in h.voice_edit_proposals)


def test_discard_raises_proposal_not_found() -> None:
    stub = StubAi()
    service = make_service(stub)
    handover = _started(service)

    with pytest.raises(ProposalNotFoundError):
        service.discard_voice_edit(handover.id, handover.owner_token, "nonexistent")


def test_discard_does_not_modify_sentences() -> None:
    after = [VoiceEditSentenceDraft(section="procedure", text="고침")]
    stub = StubAi(voice_editor=StubVoiceEditor(result=after))
    service = make_service(stub)
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id
    original_text = handover.sentences[0].text
    proposal = _propose(service, handover, sid)

    service.discard_voice_edit(handover.id, handover.owner_token, proposal.id)

    repo = service._repo  # type: ignore[attr-defined]
    h = repo.get(handover.id)
    s = next(x for x in h.sentences if x.id == sid)
    assert s.text == original_text
    assert not s.edited


def test_propose_fallback_when_ai_returns_same_text() -> None:
    """AI가 고친 것 없이 그대로 돌려주면 fallback(화면이 다시 말하기·직접 고치기를 권함)."""
    service = make_service(StubAi(voice_editor=None))
    handover = _answer(service, _started(service))
    original = handover.sentences[0]
    same = [VoiceEditSentenceDraft(section=original.section.value, text=original.text)]
    service = make_service(StubAi(voice_editor=StubVoiceEditor(result=same)))
    handover = _answer(service, _started(service))
    sid = handover.sentences[0].id

    proposal = _propose(service, handover, sid)

    assert proposal.fallback
    assert proposal.after[0].text == handover.sentences[0].text
