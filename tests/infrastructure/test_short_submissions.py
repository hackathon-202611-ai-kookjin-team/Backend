"""짧은 제출물(짚을 곳이 루브릭 기준보다 적다): 같은 곳을 다른 기준·다른 각도로 다시 묻는다.
빈 쪽뿐인 파일은 질문을 지어내지 않고 읽는 단계에서 거절한다."""

from __future__ import annotations

from typing import Any

import pytest

from app.application.blueprints import fit_to_criteria
from app.application.errors import EmptySourceError
from app.application.ports import QuestionBrief
from app.application.sources import FileSource
from app.domain.rubric import Blueprint, Criterion, Focus, Lens, LevelDescriptors
from app.domain.submission import Submission
from app.infrastructure.ai.claude_questions import (
    ClaudeQuestionGenerator,
    anchor_capacity,
    anchor_key,
)
from app.infrastructure.ai.scripted import ScriptedQuestionGenerator
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.sources.pages.convert import OfficeConverter
from app.infrastructure.sources.pages.loader import PageDocumentReader, PageFileLoader
from app.infrastructure.sources.samples import SampleLibrary
from tests.infrastructure.pages_fixture import blank_pdf, short_pdf
from tests.infrastructure.test_ai_adapters import StubClaude


def criteria(*, lens: Lens | None = None) -> tuple[Criterion, ...]:
    rows = (
        ("우선순위의 근거를 설명할 수 있다", "1순위로 둔 근거를 묻는다", Focus.TABLE),
        ("중재의 기전을 설명할 수 있다", "중재가 왜 효과가 있는지 묻는다", Focus.TEXT),
        ("평가와 한계를 설명할 수 있다", "한계가 결론에 주는 영향을 묻는다", Focus.ANY),
    )
    return tuple(
        Criterion.of(
            i,
            title,
            LevelDescriptors.of(understood="u", partial="p", not_explained="n"),
            Blueprint.of(ask=ask, focus=focus, lens=lens),
        )
        for i, (title, ask, focus) in enumerate(rows)
    )


async def load(pdf: bytes) -> Submission:
    loader = PageFileLoader(
        PageDocumentReader(InMemoryPageImageStore()), OfficeConverter(soffice_path="/no")
    )
    return await loader.load(FileSource(filename="short.pdf", content=pdf))


def rules() -> ScriptedQuestionGenerator:
    return ScriptedQuestionGenerator(SampleLibrary())


@pytest.mark.parametrize("paragraphs", [1, 2])
async def test_rule_based_generator_fills_every_criterion_on_a_short_submission(
    paragraphs: int,
) -> None:
    submission = await load(short_pdf(paragraphs))
    assert len(submission.page_blocks) == paragraphs and anchor_capacity(submission) < 3
    brief = QuestionBrief.for_criteria("안내", criteria())
    drafts = await rules().generate(submission, 3, brief)
    assert [d.goal_index for d in drafts] == [0, 1, 2]
    assert len({d.prompt for d in drafts}) == 3  # 같은 곳이어도 같은 질문을 두 번 하지 않는다
    assert len({d.lens for d in drafts}) == 3  # 다시 짚을 때는 다른 각도
    assert len({anchor_key(d.anchor) for d in drafts}) == paragraphs  # 있는 곳은 다 쓴다
    assert len(fit_to_criteria(drafts, brief.criteria)) == 3
    plain = await rules().generate(submission, 3)  # 과제 없는 세션(질문 3개)도 같다
    assert len(plain) == 3 and len({d.prompt for d in plain}) == 3


async def test_same_block_and_same_mandated_lens_still_gives_different_questions() -> None:
    submission = await load(short_pdf(1))
    brief = QuestionBrief.for_criteria("안내", criteria(lens=Lens.EVIDENCE)[:2])
    drafts = await rules().generate(submission, 2, brief)
    assert [d.lens for d in drafts] == [Lens.EVIDENCE, Lens.EVIDENCE]
    assert drafts[0].prompt != drafts[1].prompt


def claude_item(goal: int, lens: str, prompt: str, submission: Submission) -> dict[str, Any]:
    block = submission.page_blocks[0]
    return {
        "prompt": prompt,
        "topic": "주제",
        "intent": "의도",
        "block_id": block.block_id,
        "concepts": [{"label": "객담", "keywords": ["객담", "가래"]}],
        "follow_up_hint": "",
        "tap_task": {"prompt": "방금 질문이 가리킨 곳을 눌러 보세요", "target_quote": "",
                     "correct_block_id": block.block_id},
        "interjections": [],
        "lens": lens,
        "goal_index": goal,
        "review_flags": [],
        "evidence": [" ".join(block.text.split())[:30]],
        "importance": 4,
        "authorship": 4,
        "trivia": False,
        "weight_reason": "핵심",
    }  # fmt: skip


async def test_claude_candidates_may_share_an_anchor_across_criteria_when_blocks_are_few() -> None:
    submission = await load(short_pdf(1))
    items = [
        claude_item(0, "근거", "표시한 문단에서 기도 청결을 먼저 둔 근거는 무엇인가요?", submission),
        claude_item(1, "과정", "표시한 문단의 판단에 이르기까지 어떤 순서로 생각했나요?", submission),
        claude_item(2, "근거", "표시한 문단의 자료 가운데 가장 약한 근거는 무엇인가요?", submission),
        claude_item(2, "바꿔 보기", "표시한 문단의 상태가 달랐다면 순위가 어떻게 바뀌나요?", submission),
    ]  # fmt: skip
    stub = StubClaude({"questions": items})
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=rules())  # type: ignore[arg-type]
    brief = QuestionBrief.for_criteria("안내", criteria())
    drafts = await generator.generate(submission, 3, brief)
    assert len(stub.calls) == 1 and "[짧은 제출물]" in str(stub.calls[0]["user"])
    assert sorted(d.goal_index or 0 for d in drafts) == [0, 1, 2]
    # 같은 곳을 다시 짚는 질문끼리는 각도가 다르다: 기준 2는 "근거"가 겹치므로 "바꿔 보기" 후보를 쓴다
    assert sorted(str(d.lens) for d in drafts) == sorted(["근거", "과정", "바꿔 보기"])
    assert all(d.prompt in {i["prompt"] for i in items} for d in drafts)  # 규칙 기반 보충 없음


async def test_claude_shortfall_on_a_short_submission_is_filled_by_rules() -> None:
    submission = await load(short_pdf(1))
    only = claude_item(
        0, "근거", "표시한 문단에서 기도 청결을 먼저 둔 근거는 무엇인가요?", submission
    )
    stub = StubClaude({"questions": [only]}, {"questions": [only]})
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=rules())  # type: ignore[arg-type]
    brief = QuestionBrief.for_criteria("안내", criteria())
    drafts = await generator.generate(submission, 3, brief)
    assert len(drafts) == 3 and drafts[0].prompt == only["prompt"]
    assert len(fit_to_criteria(drafts, brief.criteria)) == 3
    assert len({(d.goal_index, d.lens) for d in drafts}) == 3


async def test_reuse_is_not_allowed_when_there_are_enough_places() -> None:
    submission = await load(short_pdf(2))
    first = claude_item(
        0, "근거", "표시한 문단에서 기도 청결을 먼저 둔 근거는 무엇인가요?", submission
    )
    second = claude_item(
        1, "과정", "표시한 문단의 판단에 이르기까지 어떤 순서로 생각했나요?", submission
    )
    stub = StubClaude({"questions": [first, second]}, {"questions": [first, second]})
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=rules())  # type: ignore[arg-type]
    drafts = await generator.generate(submission, 2, QuestionBrief.for_criteria("", criteria()[:2]))
    assert "[짧은 제출물]" not in str(stub.calls[0]["user"])
    assert len({anchor_key(d.anchor) for d in drafts}) == 2  # 둘째 자리는 다른 곳으로 채운다


async def test_blank_file_is_rejected_instead_of_asking_about_empty_bands() -> None:
    with pytest.raises(EmptySourceError, match="다시 올려 주세요"):
        await load(blank_pdf())
