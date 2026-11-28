"""넘겨줘 대본 대역: 꼬리질문 트리거, 정리(대본 / 원문 raw), 후임자 답(match / 겹침 / 넘김), 업무·질문."""

from __future__ import annotations

from pathlib import Path

import pytest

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
from app.infrastructure.ai.scripted_handover import (
    HandoverDemoLoader,
    ScriptedHandoverSummarizer,
    ScriptedInterviewFollowUp,
    ScriptedQuestionWriter,
    ScriptedSuccessorAnswerer,
    ScriptedTaskExtractor,
)
from tests.handover_fixture import (
    LIVE_ANSWER,
    LIVE_FOLLOW_UP,
    LIVE_PROMPT,
    LIVE_SENTENCE,
    SUCCESSOR_ANSWER,
    SUCCESSOR_ASK,
    TASK_1,
    TASK_2,
    write_demo,
)


@pytest.fixture
def demo(tmp_path: Path) -> HandoverDemoLoader:
    return HandoverDemoLoader(write_demo(tmp_path / "demo"))


def request(
    *answers: str, prompt: str = "업무에서 애매했던 경우가 있었나요?", quotes: tuple[str, ...] = ()
) -> InterviewRequest:
    turns = tuple(
        InterviewTurn(
            prompt=f"질문{i}", quote=quotes[i - 1] if 0 < i <= len(quotes) else None, transcript=a
        )
        for i, a in enumerate(answers)
    )
    return InterviewRequest(
        task_name=TASK_1, kind=QuestionKind.EXCEPTION, question_prompt=prompt, turns=turns
    )


def test_missing_demo_file_is_none(tmp_path: Path) -> None:
    assert HandoverDemoLoader(tmp_path / "없음").load() is None


@pytest.mark.parametrize(
    ("answer", "quote"),
    [
        ("대체로 건축과로 보내요.", "대체로"),
        ("그때그때 달라요.", "그때그때"),
        ("거기로 보내면 돼요.", "거기"),
        ("그분께 여쭤보세요.", "그분"),
        ("담당자한테 물어봐요.", "담당자한테"),
        ("서류 날짜를 조심해야 해요.", "조심해야"),
    ],
)
async def test_follow_up_quotes_the_trigger(
    demo: HandoverDemoLoader, answer: str, quote: str
) -> None:
    draft = await ScriptedInterviewFollowUp(demo).follow_up(request(answer))
    assert draft is not None
    assert draft.quote == quote and draft.quote in answer
    assert f"'{quote}'" in draft.prompt


@pytest.mark.parametrize("answer", ["없어요", "딱히 없습니다.", "건설과 도로관리팀으로 이관해요."])
async def test_no_follow_up_for_none_answers_or_concrete_answers(
    demo: HandoverDemoLoader, answer: str
) -> None:
    assert await ScriptedInterviewFollowUp(demo).follow_up(request(answer)) is None


async def test_follow_up_stops_after_two_and_does_not_repeat_a_quote(
    demo: HandoverDemoLoader,
) -> None:
    policy = ScriptedInterviewFollowUp(demo)
    # 이미 '보통은'을 인용했으면 같은 말을 다시 인용하지 않는다
    assert (
        await policy.follow_up(request("보통은 그래요", "보통은 그래요", quotes=("보통은",)))
        is None
    )
    assert (
        await policy.follow_up(
            request(
                "보통은 그래요", "대체로 그래요", "그때그때 달라요", quotes=("보통은", "대체로")
            )
        )
        is None
    )


async def test_follow_up_uses_the_scripted_line_when_it_matches(demo: HandoverDemoLoader) -> None:
    draft = await ScriptedInterviewFollowUp(demo).follow_up(
        request(LIVE_ANSWER, prompt=LIVE_PROMPT)
    )
    assert draft is not None
    assert (draft.prompt, draft.quote) == (LIVE_FOLLOW_UP, "보통은")


async def test_summary_uses_the_script_when_the_basis_quote_is_in_the_answer(
    demo: HandoverDemoLoader,
) -> None:
    drafts = await ScriptedHandoverSummarizer(demo).summarize(
        request(LIVE_ANSWER, prompt=LIVE_PROMPT)
    )
    assert len(drafts) == 1
    assert (drafts[0].section, drafts[0].text, drafts[0].raw) == (
        Section.EXCEPTIONS,
        LIVE_SENTENCE,
        False,
    )
    assert drafts[0].basis[0].quote in LIVE_ANSWER


async def test_summary_falls_back_to_the_raw_answer(demo: HandoverDemoLoader) -> None:
    answer = "건축과로 다 보내요."
    drafts = await ScriptedHandoverSummarizer(demo).summarize(request(answer, prompt=LIVE_PROMPT))
    assert len(drafts) == 1
    draft = drafts[0]
    assert (draft.section, draft.text, draft.raw) == (Section.EXCEPTIONS, answer, True)
    assert (draft.basis[0].turn, draft.basis[0].quote) == (0, answer)


@pytest.mark.parametrize(
    "answer", ["네 그게 다예요.", "그 정도예요", "딱히 정해진 건 없어요", "없어요"]
)
async def test_summary_writes_nothing_for_closing_or_none_answers(
    demo: HandoverDemoLoader, answer: str
) -> None:
    drafts = await ScriptedHandoverSummarizer(demo).summarize(request(answer, prompt=LIVE_PROMPT))
    assert drafts == []


def sentences() -> list[DocumentSentence]:
    return [
        DocumentSentence(id="s7", task_name=TASK_1, section=Section.EXCEPTIONS, text=LIVE_SENTENCE),
        DocumentSentence(
            id="s8",
            task_name=TASK_2,
            section=Section.SCHEDULE,
            text="이행강제금은 매년 3월에 부과한다.",
        ),
    ]


async def test_successor_scripted_answer_when_match_words_and_sentence_exist(
    demo: HandoverDemoLoader,
) -> None:
    reply = await ScriptedSuccessorAnswerer(demo).answer(SUCCESSOR_ASK, sentences())
    assert reply is not None
    assert (reply.answer, reply.sentence_ids) == (SUCCESSOR_ANSWER, ("s7",))


async def test_successor_scripted_answer_needs_the_sentence(demo: HandoverDemoLoader) -> None:
    reply = await ScriptedSuccessorAnswerer(demo).answer(SUCCESSOR_ASK, sentences()[1:])
    assert reply is None


async def test_successor_overlap_answers_with_the_sentence_itself(
    demo: HandoverDemoLoader,
) -> None:
    reply = await ScriptedSuccessorAnswerer(demo).answer(
        "이행강제금은 매년 언제 부과해요?", sentences()
    )
    assert reply is not None
    assert (reply.answer, reply.sentence_ids) == ("이행강제금은 매년 3월에 부과한다.", ("s8",))


async def test_successor_forwards_without_a_basis(demo: HandoverDemoLoader) -> None:
    assert (
        await ScriptedSuccessorAnswerer(demo).answer("불법 주차 견인은 누가 해요?", sentences())
        is None
    )


async def test_tasks_come_from_matching_demo_documents(demo: HandoverDemoLoader) -> None:
    extractor = ScriptedTaskExtractor(demo)
    by_name = UploadedDocument("위반건축물_처리지침.pdf", DocumentKind.MANUAL, b"x")
    by_bytes = UploadedDocument("다른이름.pdf", DocumentKind.OTHER, b"%PDF-duty")
    other = UploadedDocument("모르는문서.pdf", DocumentKind.OTHER, b"other")
    assert await extractor.extract([by_name]) == [TASK_1, TASK_2]
    assert await extractor.extract([by_bytes]) == [TASK_1, TASK_2]
    assert await extractor.extract([other]) == []


async def test_questions_from_demo_or_five_kind_templates(demo: HandoverDemoLoader) -> None:
    writer = ScriptedQuestionWriter(demo)
    docs = [HandoverDocument(id="d2", name="위반건축물_처리지침.pdf", kind=DocumentKind.MANUAL)]
    tasks = [
        HandoverTask(id="t1", name=TASK_1, order=1),
        HandoverTask(id="t2", name="민원 회신", order=2),
    ]
    drafts = await writer.write(tasks, docs)
    scripted = [d for d in drafts if d.task_id == "t1"]
    templated = [d for d in drafts if d.task_id == "t2"]
    assert scripted[0].day == 1 and scripted[0].anchor is not None
    assert scripted[0].anchor.document_id == "d2"
    assert [d.kind for d in templated] == [
        QuestionKind.EXCEPTION,
        QuestionKind.PEOPLE,
        QuestionKind.SCHEDULE,
        QuestionKind.MISTAKE,
        QuestionKind.PRACTICE,
    ]
    assert templated[0].prompt == "민원 회신 업무에서 절차대로 하기 애매했던 경우가 있었나요?"
    assert all(d.anchor is None and d.day is None for d in templated)


async def test_successor_does_not_answer_from_a_couple_of_common_words(
    demo: HandoverDemoLoader,
) -> None:
    """질문 낱말 8개 중 흔한 말 2개("민원"·"처리")만 겹치면 답하지 않고 넘긴다."""
    common = [
        DocumentSentence(
            id="s9",
            task_name=TASK_1,
            section=Section.PROCEDURE,
            text="민원 처리 결과는 접수 대장에 적는다.",
        )
    ]
    asked = "시정이 끝난 건물은 민원 처리 뒤 건축물대장 표기를 언제 정정해요?"
    assert await ScriptedSuccessorAnswerer(demo).answer(asked, common) is None
