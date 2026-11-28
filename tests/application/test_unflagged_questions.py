"""바로 응시(교수가 미리 보지 않음)에는 "근거 확인 필요" 질문이 나가지 않는다.
검수 후 응시와 미리 보기는 표시를 단 채 교수에게 보인다."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from app.application.blueprints import ground_draft
from app.application.ports import QuestionBrief
from app.application.sources import SampleSource, SourceLoaderRegistry
from app.application.use_cases.start_session import StartSession, StartSessionCommand
from app.domain.answer import AnswerRules
from app.domain.assignment import Assignment
from app.domain.exam import ExamMode
from app.domain.grounding import GROUNDING_FLAG, extract_claims
from app.domain.question import Lens, QuestionDraft
from app.domain.question_quality import TRIVIA_FLAG
from app.domain.rubric import Blueprint, Criterion, ReviewMode
from app.domain.session import Session, SessionMode
from app.domain.submission import RegionAnchor, Submission
from app.infrastructure.ai.page_questions import candidate_blocks
from app.infrastructure.ai.plain_questions import TemplatePlainQuestionWriter
from app.infrastructure.persistence import InMemorySessionRepository
from app.infrastructure.sources.samples import SAMPLE_DATA_DIR, SampleLibrary
from tests.conftest import (
    FixedClock,
    SequentialIds,
    StaticToolkitProvider,
    fake_toolkit,
    load_sample,
    seeded_generator,
)

NURSING_READY = (SAMPLE_DATA_DIR / "nursing_care" / "demo.json").is_file()
INVENTED = "표시한 표에서 '혈중 젖산 9.9'를 근거로 삼은 이유는 무엇인가요?"


class InventingGenerator:
    """규칙 기반 질문의 첫 문장을 제출물에 없는 사실을 말하는 문장으로 바꿔 내놓는다."""

    async def generate(
        self, submission: Submission, count: int, brief: QuestionBrief | None = None
    ) -> list[QuestionDraft]:
        drafts = await seeded_generator().generate(submission, count, brief)
        return [replace(drafts[0], prompt=INVENTED), *drafts[1:]]


def assignment(review: ReviewMode, *, fixed: str | None = None) -> Assignment:
    return Assignment.create(
        assignment_id="a1",
        course="c",
        title="t",
        instructions="i",
        criteria=(
            Criterion.of(0, "우선순위의 근거", blueprint=Blueprint.of(fixed_question=fixed)),
            Criterion.of(1, "중재의 기전"),
        ),
        exam_mode=ExamMode.VOICE_ONLY,
        mode=SessionMode.LIVE,
        created_at=datetime(2026, 11, 26, tzinfo=UTC),
        review_mode=review,
    )


async def started(sample: str = "nursing-care", **command: object) -> Session:
    toolkit = replace(fake_toolkit(typed=True), question_generator=InventingGenerator())
    start = StartSession(
        loader=SourceLoaderRegistry().register("sample", SampleLibrary()),
        ai=StaticToolkitProvider(live=toolkit, demo=toolkit),
        repository=InMemorySessionRepository(),
        ids=SequentialIds(),
        clock=FixedClock(),
        rules=AnswerRules(),
        plain=TemplatePlainQuestionWriter(),
    )
    return await start.execute(
        StartSessionCommand(student_name="홍길동", source=SampleSource(sample), **command)  # type: ignore[arg-type]
    )


pytestmark = pytest.mark.skipif(not NURSING_READY, reason="간호 시연 과제가 아직 없다")


async def test_auto_mode_swaps_an_ungrounded_question_for_a_quote_free_one_at_the_same_place() -> (
    None
):
    reviewed = await started(assignment=assignment(ReviewMode.REVIEW))
    flagged = reviewed.questions[0].question
    assert (
        flagged.prompt == INVENTED and GROUNDING_FLAG in flagged.flags
    )  # 교수에게는 그대로 보인다
    session = await started(assignment=assignment(ReviewMode.AUTO))
    first = session.questions[0].question
    assert first.prompt != INVENTED and "젖산" not in first.prompt
    assert GROUNDING_FLAG not in first.flags and first.evidence
    assert first.anchor == flagged.anchor and first.lens == flagged.lens
    assert first.goal_index == flagged.goal_index and first.script is None
    claims = extract_claims(first.prompt)
    assert not claims.quoted and not claims.numbers  # 제출물의 값·용어를 말하지 않는다
    assert isinstance(first.anchor, RegionAnchor)
    assert first.tap_task.correct == {f"{first.anchor.page}-{first.anchor.block}"}
    assert all(GROUNDING_FLAG not in p.question.flags for p in session.questions)
    # 문제없는 질문은 건드리지 않는다
    assert session.questions[1].question.prompt == reviewed.questions[1].question.prompt
    loose = await started()  # 과제 없이 바로 응시하는 세션도 같다
    assert loose.questions[0].question.prompt != INVENTED
    assert all(GROUNDING_FLAG not in p.question.flags for p in loose.questions)


async def test_preview_keeps_the_flag_for_the_professor() -> None:
    preview = await started(assignment=assignment(ReviewMode.AUTO), preview=True)
    first = preview.questions[0].question
    assert first.prompt == INVENTED and GROUNDING_FLAG in first.flags


async def test_fixed_question_keeps_the_professors_sentence() -> None:
    fixed = "표시한 곳에서 가장 먼저 다룬 문제와 그 이유를 말해 주세요."
    session = await started(assignment=assignment(ReviewMode.AUTO, fixed=fixed))
    first = session.questions[0].question
    assert first.prompt == fixed and GROUNDING_FLAG not in first.flags and first.evidence


async def test_code_question_is_swapped_too() -> None:
    session = await started("word-count")
    first = session.questions[0].question
    assert first.prompt.startswith("표시한 부분") and GROUNDING_FLAG not in first.flags
    assert first.evidence and first.tap_task.correct == {str(first.anchor.line_start)}  # type: ignore[union-attr]


@pytest.mark.parametrize("sample", ["nursing-care", "chem-lab", "biz-case", "calc-handwriting"])
def test_quote_free_question_is_clean_on_every_block_and_lens(sample: str) -> None:
    submission = load_sample(sample)
    writer = TemplatePlainQuestionWriter()
    template = seeded_generator().generate_sync(submission, 1)[0]
    for block in candidate_blocks(submission):
        anchor = submission.resolve_region_anchor(block.page, block.block)
        assert isinstance(anchor, RegionAnchor)
        for lens in Lens:
            draft = replace(template, anchor=anchor, lens=lens, prompt=INVENTED)
            safe = ground_draft(submission, writer.plain(submission, draft))
            assert safe.lens is lens and safe.evidence, (block.label, lens)
            assert GROUNDING_FLAG not in safe.flags and TRIVIA_FLAG not in safe.flags, (
                block.label,
                lens,
                safe.prompt,
            )
