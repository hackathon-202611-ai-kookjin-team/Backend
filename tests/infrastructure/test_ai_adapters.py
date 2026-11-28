"""질문 생성기·꼬리질문·평가 어댑터(fake와 Claude 어댑터의 검증·대체 로직)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from typing import Any

import pytest

from app.application.ports import (
    EvaluationContext,
    FollowUpContext,
    QuestionBrief,
    TurnRecord,
)
from app.domain.answer import TurnKind
from app.domain.assessment import Verdict
from app.domain.question import TOPIC_MAX_CHARS, Question
from app.domain.submission import CodeAnchor, DocumentAnchor
from app.infrastructure.ai.claude_client import ClaudeCallError
from app.infrastructure.ai.claude_evaluator import ClaudeAnswerEvaluator
from app.infrastructure.ai.claude_follow_up import ClaudeFollowUpPolicy
from app.infrastructure.ai.claude_questions import ClaudeQuestionGenerator, render_numbered_source
from app.infrastructure.ai.fake import FakeAnswerEvaluator, FakeFollowUpPolicy
from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator, request_seed
from tests.conftest import load_sample, seeded_generator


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


# ── 규칙 기반 질문 생성기 ───────────────────────────────────────────────────


@pytest.mark.parametrize("sample", ["word-count", "sleep-report"])
@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_heuristic_questions_point_at_real_locations(sample: str, seed: int) -> None:
    submission = load_sample(sample)
    drafts = seeded_generator(seed).generate_sync(submission, 3)
    assert len(drafts) == 3
    assert len({d.anchor for d in drafts}) == 3
    for draft in drafts:
        if isinstance(draft.anchor, CodeAnchor):
            again = submission.resolve_code_anchor(
                draft.anchor.path, draft.anchor.line_start, draft.anchor.line_end
            )
            assert again.snippet == draft.anchor.snippet
            # 줄 번호가 아니라 함수(또는 표시한 부분)를 짚어 묻는다
            head = submission.code_chunks[0].line(draft.anchor.line_start)
            assert "번째 줄" not in draft.prompt
            assert "표시한 부분" in draft.prompt or any(
                name in draft.prompt for name in re.findall(r"def (\w+)", head)
            )
        else:
            assert isinstance(draft.anchor, DocumentAnchor)
            submission.resolve_document_anchor(draft.anchor.page, draft.anchor.paragraph)
        task = draft.tap_task
        assert task.correct <= {c.id for c in task.choices}
        assert task.time_limit_sec == 20
        assert len(draft.topic) <= TOPIC_MAX_CHARS
        assert draft.concepts


def test_heuristic_questions_vary_between_sessions_but_are_reproducible() -> None:
    submission = load_sample("word-count")
    runs = {
        tuple(d.prompt for d in seeded_generator(s).generate_sync(submission, 3)) for s in range(8)
    }
    assert len(runs) > 1
    a = seeded_generator(5).generate_sync(submission, 3)
    b = seeded_generator(5).generate_sync(submission, 3)
    assert [d.prompt for d in a] == [d.prompt for d in b]


def _question(sample: str = "word-count") -> tuple[Question, Any]:
    submission = load_sample(sample)
    draft = next(
        d
        for seed in range(30)
        for d in seeded_generator(seed).generate_sync(submission, 3)
        if d.topic == "결과를 쌓는 방식" and "count_words" in d.prompt
    )
    return Question.from_draft(draft, question_id="q1", order=1), submission


def test_demo_questions_are_the_same_on_every_run_and_in_every_process() -> None:
    """체험 모드는 실행마다 달라지지 않는다: 씨앗을 제출물과 요청에서 만든다."""
    submission = load_sample("word-count")
    first = HeuristicQuestionGenerator().generate_sync(submission, 3)
    again = HeuristicQuestionGenerator().generate_sync(submission, 3)
    assert [(d.prompt, d.anchor, d.tap_task) for d in first] == [
        (d.prompt, d.anchor, d.tap_task) for d in again
    ]
    script = (
        "from tests.conftest import load_sample\n"
        "from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator\n"
        "ds = HeuristicQuestionGenerator().generate_sync(load_sample('word-count'), 3)\n"
        "print('|'.join(d.prompt for d in ds))\n"
    )
    outputs = set()
    for hash_seed in ("0", "1", "random"):  # 다른 프로세스(문자열 해시가 달라도)에서도 같다
        env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": "."}
        run = subprocess.run(
            [sys.executable, "-W", "ignore", "-c", script],
            capture_output=True, text=True, env=env, check=True,
        )  # fmt: skip
        outputs.add(run.stdout.strip())
    assert outputs == {"|".join(d.prompt for d in first)}
    # 다시 만들기는 지금 질문을 피해 다른 것을 내되, 같은 요청에는 같은 답을 낸다
    brief = QuestionBrief.for_criteria("", (), exclude=("x", first[0].prompt))
    assert request_seed(submission, 3, None) != request_seed(submission, 3, brief)
    assert request_seed(submission, 3, brief) == request_seed(submission, 3, brief)


# ── fake 꼬리질문·평가 ──────────────────────────────────────────────────────


async def test_fake_follow_up_quotes_the_students_own_words() -> None:
    question, submission = _question()
    draft = await FakeFollowUpPolicy().decide(
        FollowUpContext(
            submission=submission,
            question=question,
            turns=(
                TurnRecord(TurnKind.MAIN, question.prompt, "해시를 쓰니까 O(1)로 찾을 수 있어서요"),
            ),
            required=True,
            follow_up_number=1,
        )
    )
    assert draft is not None
    assert "'O(1)'" in draft.prompt
    assert question.anchor.short_label() in draft.prompt


async def test_fake_second_follow_up_only_for_vague_answers() -> None:
    question, submission = _question()
    turns = (TurnRecord(TurnKind.MAIN, question.prompt, "해시로 바로 찾아요"),)

    def ctx(answer: str) -> FollowUpContext:
        return FollowUpContext(
            submission=submission,
            question=question,
            turns=(*turns, TurnRecord(TurnKind.FOLLOW_UP, "f", answer)),
            required=False,
            follow_up_number=2,
        )

    policy = FakeFollowUpPolicy()
    assert await policy.decide(ctx("그냥 빨라서요")) is not None
    concrete = "키를 해시 함수에 넣으면 위치가 바로 계산돼서 리스트처럼 하나씩 안 봐도 돼요"
    assert await policy.decide(ctx(concrete)) is None


async def test_fake_evaluator_verdicts_from_concept_coverage() -> None:
    question, submission = _question()
    evaluator = FakeAnswerEvaluator()

    async def run(main: str, follow: str) -> Any:
        return await evaluator.evaluate(
            EvaluationContext(
                submission=submission,
                question=question,
                turns=(
                    TurnRecord(TurnKind.MAIN, question.prompt, main),
                    TurnRecord(TurnKind.FOLLOW_UP, "f", follow),
                ),
            )
        )

    full = await run("해시로 바로 찾아요. 리스트는 하나씩 봐야 해요.", "키로 찾으니까 O(1)이에요.")
    assert full.verdict is Verdict.UNDERSTOOD
    assert full.evidence_quotes
    assert all(
        q in "해시로 바로 찾아요. 리스트는 하나씩 봐야 해요. 키로 찾으니까 O(1)이에요."
        for q in full.evidence_quotes
    )
    partial = await run("해시로 바로 찾아요.", "음 그건 잘 모르겠어요")
    assert partial.verdict is Verdict.PARTIAL
    assert "설명 못함" in partial.summary
    none = await run("그냥요", "몰라요")
    assert none.verdict is Verdict.NOT_EXPLAINED


# ── Claude 어댑터: 검증과 대체 ──────────────────────────────────────────────


_WORD_COUNT = load_sample("word-count").code_chunks[0]


def _code_item(line: int, *, correct: int, path: str = "word_count.py") -> dict[str, Any]:
    quote = _WORD_COUNT.line(line).strip() if _WORD_COUNT.contains(line) else "x"
    return {
        "evidence": [quote],
        "prompt": f"{line}번째 줄에서 이렇게 한 이유는?",
        "topic": "이유",
        "intent": "의도",
        "path": path,
        # 탭 정답 줄은 질문이 짚은 범위 안에 있어야 한다
        "line_start": min(line, correct),
        "line_end": max(line, correct),
        "highlight_line": line,
        "concepts": [{"label": "개념", "keywords": ["해시"]}],
        "follow_up_hint": "더 말해 주세요",
        "tap_task": {
            "prompt": "눌러 보세요",
            "correct_line": correct,
            "choice_lines": [correct, line],
        },
    }


async def test_claude_questions_accepted_when_anchors_are_valid() -> None:
    submission = load_sample("word-count")
    stub = StubClaude(
        {
            "questions": [
                _code_item(23, correct=30),
                _code_item(35, correct=36),
                _code_item(19, correct=18),
            ]
        }
    )
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator())  # type: ignore[arg-type]
    drafts = await generator.generate(submission, 3)
    assert [d.anchor.short_label() for d in drafts] == ["23–30행", "35–36행", "18–19행"]  # type: ignore[union-attr]
    assert drafts[0].tap_task.correct == frozenset({"30"})
    # 보기는 정답 줄의 이웃까지: 서너 줄에서 소거로 맞히지 못하게
    assert [c.id for c in drafts[0].tap_task.choices] == [
        "23",
        "26",
        "27",
        "28",
        "29",
        "30",
        "31",
        "34",
    ]
    assert "  23 | " in stub.calls[0]["user"]


async def test_claude_questions_retry_once_then_fill_from_heuristic() -> None:
    submission = load_sample("word-count")
    bad = {
        "questions": [
            _code_item(23, correct=30),
            _code_item(999, correct=1),
            _code_item(5, correct=5, path="nope.py"),
        ]
    }
    stub = StubClaude(bad, bad)
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator())  # type: ignore[arg-type]
    drafts = await generator.generate(submission, 3)
    assert len(stub.calls) == 2
    assert "이전 응답에서 다음 후보를 쓸 수 없었습니다" in stub.calls[1]["user"]
    assert len(drafts) == 3
    assert drafts[0].anchor.short_label() == "23–30행"  # type: ignore[union-attr]


async def test_claude_questions_fall_back_on_api_failure() -> None:
    submission = load_sample("sleep-report")
    stub = StubClaude(ClaudeCallError("offline"))
    generator = ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator())  # type: ignore[arg-type]
    drafts = await generator.generate(submission, 3)
    assert len(drafts) == 3


async def test_claude_follow_up_rejects_invented_quotes_and_falls_back() -> None:
    question, submission = _question()
    context = FollowUpContext(
        submission=submission,
        question=question,
        turns=(TurnRecord(TurnKind.MAIN, question.prompt, "해시라서 빨라요"),),
        required=True,
        follow_up_number=1,
    )
    good = StubClaude(
        {
            "need_follow_up": True,
            "quoted_phrase": "해시",
            "prompt": "방금 말씀하신 '해시'는요?",
            "reason": "",
        }
    )
    policy = ClaudeFollowUpPolicy(good, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    draft = await policy.decide(context)
    assert draft is not None and draft.prompt == "방금 말씀하신 '해시'는요?"
    assert good.calls[0]["effort"] == "low"

    made_up = {
        "need_follow_up": True,
        "quoted_phrase": "B-트리",
        "prompt": "'B-트리'는요?",
        "reason": "",
    }
    invented = StubClaude(made_up, made_up)  # 한 번 다시 물어도 지어내면 규칙 기반으로
    policy = ClaudeFollowUpPolicy(invented, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    draft = await policy.decide(context)
    assert draft is not None and "B-트리" not in draft.prompt
    assert (
        len(invented.calls) == 2 and "B-트리" in invented.calls[1]["user"]
    )  # 문제를 알려 주고 재요청


async def test_claude_evaluator_drops_quotes_not_in_transcript() -> None:
    question, submission = _question()
    stub = StubClaude(
        {
            "verdict": "partial",
            "summary": "해시는 설명, 비교는 설명 못함",
            "evidence_quotes": ["해시라서 빨라요", "리스트는 O(n)입니다"],
            "concepts_explained": ["해시"],
            "concepts_missing": [{"concept": "비교", "asked_quote": question.prompt[:20]}],
            "main_coverage": 0.5,
            "follow_up_coverage": 1.7,
        }
    )
    evaluator = ClaudeAnswerEvaluator(stub, model="s", fallback=FakeAnswerEvaluator())  # type: ignore[arg-type]
    result = await evaluator.evaluate(
        EvaluationContext(
            submission=submission,
            question=question,
            turns=(
                TurnRecord(TurnKind.MAIN, question.prompt, "음 해시라서 빨라요"),
                TurnRecord(TurnKind.FOLLOW_UP, "f", "잘 모르겠어요"),
            ),
        )
    )
    assert result.verdict is Verdict.PARTIAL
    assert result.evidence_quotes == ("해시라서 빨라요",)
    assert result.follow_up_coverage == 1.0


def test_render_numbered_source_truncates() -> None:
    text, truncated = render_numbered_source(load_sample("word-count"), max_chars=100)
    assert truncated and len(text) == 100
    full, truncated = render_numbered_source(load_sample("sleep-report"), max_chars=100_000)
    assert not truncated and full.startswith("[p.1 ¶1]")
