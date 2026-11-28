"""규칙 기반·대본 질문의 품질: 근거가 확인되고(환각 없음), 지엽적이지 않고, 탭 과제가 정답 위치와 맞는다.

모든 시연 샘플(코드·글·쪽 네 과제)에 대해 규칙 기반 생성기(여러 시드·개수·루브릭 기준)와
시연 대본이 만든 모든 질문을 결정적 검사(`check_question`·`check_tap`·`trivia_reasons`)에 통과시킨다.
"""

from __future__ import annotations

import asyncio
import random
import re
from dataclasses import replace

import pytest

from app.application.ports import FollowUpContext, QuestionBrief, TurnRecord
from app.domain.answer import TurnKind
from app.domain.grounding import (
    check_follow_up,
    check_question,
    check_tap,
    contains,
    extract_claims,
    tap_target_text,
)
from app.domain.question import Question, QuestionDraft
from app.domain.question_quality import trivia_reasons
from app.domain.submission import CodeAnchor, Submission
from app.infrastructure.ai.fake import (
    PLAIN_STEER_FOLLOW_UP,
    SAFE_FOLLOW_UP,
    FakeFollowUpPolicy,
)
from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator
from app.infrastructure.ai.scripted import resolve_script
from app.infrastructure.sources.samples import SampleLibrary
from tests.conftest import load_sample

PAGE_SAMPLES = ["nursing-care", "chem-lab", "biz-case", "calc-handwriting"]
ALL_SAMPLES = ["word-count", "sleep-report", *PAGE_SAMPLES]
_PAGE_NUMBER = re.compile(r"\d+\s*쪽|\d+\s*번째\s*(?:문단|줄)|\d+\s*번\s*슬라이드|[표그림]\s*\d")

_library = SampleLibrary()


def _heuristic_drafts(sample: str) -> list[QuestionDraft]:
    submission = load_sample(sample)
    pack = _library.demo_pack(sample)
    briefs: list[QuestionBrief | None] = [None]
    if pack is not None and pack.assignment is not None and pack.assignment.criteria:
        a = pack.assignment
        briefs.append(
            QuestionBrief(instructions=a.instructions, goals=a.goals, criteria=a.criteria)
        )
    drafts: list[QuestionDraft] = []
    for seed in range(6):
        for count in (3, 5):
            for brief in briefs:
                generator = HeuristicQuestionGenerator(lambda s=seed: random.Random(s))
                drafts.extend(generator.generate_sync(submission, count, brief))
    return drafts


def _assert_grounded(submission: Submission, draft: QuestionDraft) -> None:
    result = check_question(submission, draft.anchor, draft.prompt, draft.evidence)
    assert not result.hard, (draft.prompt, result.hard)
    assert result.evidence, (draft.prompt, result.soft)
    assert not result.soft, (draft.prompt, result.soft)
    target = tap_target_text(submission, draft.anchor, draft.tap_task)
    assert not check_tap(target, draft.tap_task.prompt), (draft.tap_task.prompt, target[:80])
    assert draft.tap_task.correct <= {c.id for c in draft.tap_task.choices}
    assert not trivia_reasons(draft.prompt), draft.prompt
    if not isinstance(draft.anchor, CodeAnchor):  # 글·쪽: 위치 번호 대신 "표시한 …"
        assert not _PAGE_NUMBER.search(draft.prompt), draft.prompt


@pytest.mark.parametrize("sample", ALL_SAMPLES)
def test_heuristic_drafts_are_grounded_and_not_trivia(sample: str) -> None:
    submission = load_sample(sample)
    drafts = _heuristic_drafts(sample)
    assert drafts
    for draft in drafts:
        _assert_grounded(submission, draft)


@pytest.mark.parametrize("sample", PAGE_SAMPLES)
def test_scripted_drafts_are_grounded_and_not_trivia(sample: str) -> None:
    submission = load_sample(sample)
    pack = _library.demo_pack(sample)
    assert pack is not None
    drafts = resolve_script(submission, pack)
    assert len(drafts) == len(pack.questions)
    for item, draft in zip(pack.questions, drafts, strict=True):
        _assert_grounded(submission, draft)
        assert item.evidence and set(item.evidence) <= set(draft.evidence)


@pytest.mark.parametrize("sample", PAGE_SAMPLES)
def test_scripted_follow_ups_quote_only_what_the_student_said(sample: str) -> None:
    """대본 이어 묻기: 따옴표 속 말은 직전 학생 답(또는 제출물 원문)에 그대로 있다."""
    submission = load_sample(sample)
    pack = _library.demo_pack(sample)
    assert pack is not None
    for item, draft in zip(pack.questions, resolve_script(submission, pack), strict=True):
        for _, profile in item.script.profiles:
            for previous, turn in zip(profile.turns, profile.turns[1:], strict=False):
                assert turn.follow_up is not None
                problems = check_follow_up(
                    submission, draft.anchor, turn.follow_up, previous.answer
                )
                assert not problems, (turn.follow_up, problems)
                for quoted in extract_claims(turn.follow_up).quoted:
                    in_answer = contains(previous.answer, quoted)
                    in_source = contains(submission.anchor_text(draft.anchor), quoted) or any(
                        contains(b.text, quoted) for b in submission.page_blocks
                    )
                    assert in_answer or in_source, (turn.follow_up, quoted)


def test_code_questions_are_function_level_design_questions() -> None:
    drafts = _heuristic_drafts("word-count")
    for draft in drafts:
        assert isinstance(draft.anchor, CodeAnchor)
        assert not re.search(r"\d+\s*(?:번째\s*줄|행)", draft.prompt), draft.prompt
        assert re.search(r"\b(?:read_text|normalize|count_words|top_n|format_report|main)\b",
                         draft.prompt) or "표시한 부분" in draft.prompt  # fmt: skip
    prompts = " ".join(d.prompt for d in drafts)
    assert "normalize 함수를 먼저" in prompts  # 다듬는 단계가 세기보다 먼저 오는 이유
    assert "main 함수" in prompts and "read_text, count_words, top_n, format_report" in prompts
    assert all(d.anchor.line_end > d.anchor.line_start for d in drafts)  # type: ignore[union-attr]


@pytest.mark.parametrize("sample", PAGE_SAMPLES)
def test_page_questions_skip_furniture(sample: str) -> None:
    for draft in _heuristic_drafts(sample):
        label = draft.anchor.short_label()
        assert not re.search(r"제목|머리말|참고문헌|팀원|학번|과제 이름", label), label


@pytest.mark.parametrize(
    "answer",
    [
        "해시를 쓰니까 O(1)로 찾을 수 있어서요",
        "음 그냥 빨라서요",
        "카운트를 딕셔너리에다가 넣었어요",
        "잘 모르겠어요",
    ],
)
@pytest.mark.parametrize("sample", ["word-count", "sleep-report", "nursing-care"])
def test_rule_follow_ups_quote_only_the_students_words(sample: str, answer: str) -> None:
    submission = load_sample(sample)
    policy = FakeFollowUpPolicy()
    for index, draft in enumerate(HeuristicQuestionGenerator(lambda: random.Random(2)).generate_sync(
        submission, 3
    )):  # fmt: skip
        question = Question.from_draft(draft, question_id=f"q{index}", order=index + 1)
        for required in (True, False):
            context = FollowUpContext(
                submission=submission,
                question=question,
                turns=(TurnRecord(TurnKind.MAIN, question.prompt, answer),),
                required=required,
                follow_up_number=1 if required else 2,
            )
            follow = asyncio.run(policy.decide(context))
            if follow is None:
                continue
            for quoted in extract_claims(follow.prompt).quoted:
                assert contains(answer, quoted), (follow.prompt, answer)
            assert not check_follow_up(submission, question.anchor, follow.prompt, answer)
            if not isinstance(question.anchor, CodeAnchor):
                assert not _PAGE_NUMBER.search(follow.prompt), follow.prompt


def test_rule_follow_up_drops_sentences_that_fail_the_grounding_check() -> None:
    submission = load_sample("sleep-report")
    draft = HeuristicQuestionGenerator(lambda: random.Random(1)).generate_sync(submission, 1)[0]
    # 제출물에 없는 숫자를 말하는 질문(교수가 고친 문장일 수 있다): 그 물음을 옮긴 꼬리질문은 근거 확인에
    # 걸린다 → 제출물에 대해 아무것도 말하지 않는 문장으로 물러난다.
    question = Question.from_draft(
        replace(draft, prompt="표시한 문단에서 999명을 조사한 이유는 무엇인가요?"),
        question_id="q1",
        order=1,
    )

    def decide(*earlier: str) -> str:
        turns = [TurnRecord(TurnKind.MAIN, question.prompt, "음 그러니까요 뭐랄까")]
        turns += [TurnRecord(TurnKind.FOLLOW_UP, text, "음 그러니까요 뭐랄까") for text in earlier]
        follow = asyncio.run(
            FakeFollowUpPolicy().decide(
                FollowUpContext(
                    submission=submission,
                    question=question,
                    turns=tuple(turns),
                    required=True,
                    follow_up_number=len(turns),
                )
            )
        )
        assert follow is not None
        assert not check_follow_up(submission, question.anchor, follow.prompt, turns[-1].transcript)
        return follow.prompt

    first = decide()
    assert "999" not in first and first == PLAIN_STEER_FOLLOW_UP.format(where="표시한 문단")
    # 같은 말을 되풀이하지 않는다: 쓸 문장이 남지 않으면 안전한 일반 문장
    assert decide(first) == SAFE_FOLLOW_UP
