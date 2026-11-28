"""교수 출제 통제의 AI 쪽: 루브릭 초안(규칙·live), 출제 틀이 들어간 프롬프트, 평가기의 수준 문장,
꼬리질문의 기준 묶기, 다시 만들기 지시 읽기. live는 스텁 클라이언트로만 검증한다(네트워크 없음)."""

from __future__ import annotations

from dataclasses import replace

from app.application.ports import (
    EvaluationContext,
    FollowUpContext,
    QuestionBrief,
    TurnRecord,
)
from app.domain.answer import TurnKind
from app.domain.grounding import check_follow_up
from app.domain.rubric import Blueprint, Criterion, Focus, Lens, LevelDescriptors
from app.infrastructure.ai.claude_client import ClaudeCallError
from app.infrastructure.ai.claude_evaluator import ClaudeAnswerEvaluator
from app.infrastructure.ai.claude_follow_up import ClaudeFollowUpPolicy
from app.infrastructure.ai.claude_questions import ClaudeQuestionGenerator, render_brief
from app.infrastructure.ai.claude_rubric import ClaudeRubricDrafter
from app.infrastructure.ai.fake import FakeAnswerEvaluator, FakeFollowUpPolicy
from app.infrastructure.ai.page_questions import instruction_focus
from app.infrastructure.ai.rubric import RuleBasedRubricDrafter, parse_rubric
from app.infrastructure.ai.scripted import ScriptedQuestionGenerator, scripted_reason
from app.infrastructure.sources.samples import SampleLibrary
from tests.infrastructure.test_ai_adapters import StubClaude, _question
from tests.infrastructure.test_scripted_and_live import uploaded_report

CRITERION = Criterion.of(
    0,
    "딕셔너리를 고른 이유를 설명할 수 있다",
    LevelDescriptors.of(
        understood="리스트와 비교해 키로 바로 찾는 장점을 말한다",
        partial="빠르다고만 한다",
        not_explained="이유를 말하지 못한다",
    ),
    Blueprint.of(
        ask="세는 줄을 짚어 이유를 묻는다",
        lens=Lens.ALTERNATIVE,
        avoid="시간 복잡도 표기는 묻지 않는다",
    ),
)

EVALUATION = {
    "verdict": "partial",
    "summary": "빠르다고만 해 '부분 이해' 문장에 가까움",
    "evidence_quotes": [],
    "concepts_explained": [],
    "concepts_missing": [],
    "main_coverage": 0.5,
    "follow_up_coverage": -1,
}


async def test_live_rubric_drafter_parses_and_falls_back() -> None:
    stub = StubClaude(
        {
            "criteria": [
                {
                    "title": "진단 우선순위의 근거를 설명할 수 있다",
                    "levels": {"understood": "u", "partial": "p", "not_explained": "n"},
                    "blueprint": {"ask": "묻는다", "lens": "근거", "focus": "table", "avoid": ""},
                },
                {"title": "", "levels": {}, "blueprint": {}},  # 빈 기준은 버린다
            ]
        },
        ClaudeCallError("down"),
    )
    drafter = ClaudeRubricDrafter(stub, model="m", fallback=RuleBasedRubricDrafter())  # type: ignore[arg-type]
    criteria = await drafter.draft("안내문", "기준 | 상 | 중 | 하")
    assert [c.title for c in criteria] == ["진단 우선순위의 근거를 설명할 수 있다"]
    assert (
        criteria[0].blueprint.focus is Focus.TABLE and criteria[0].blueprint.lens is Lens.EVIDENCE
    )
    assert "[교수 루브릭]" in stub.calls[0]["user"]
    fallback = await drafter.draft("오차의 원인을 분석하고 그 근거를 설명하시오.")
    assert fallback and all(c.levels.understood for c in fallback)


def test_rule_rubric_parses_title_and_level_lines() -> None:
    rows = parse_rubric(
        "1. 중재의 기전을 설명할 수 있다\n상: 순서대로 말한다\n하: 모른다\n- 둘째 기준"
    )
    assert rows == [
        (
            "중재의 기전을 설명할 수 있다",
            {"understood": "순서대로 말한다", "not_explained": "모른다"},
        ),
        ("둘째 기준", {}),
    ]


def test_render_brief_lists_blueprints_and_regeneration() -> None:
    fixed = replace(
        CRITERION, blueprint=replace(CRITERION.blueprint, fixed_question="그대로 물어요")
    )
    brief = QuestionBrief.for_criteria(
        "안내문", (fixed,), instruction="더 어렵게", exclude=("23행", "지금 질문")
    )
    text = render_brief(brief)
    for part in (
        "ask: 세는 줄을",
        "lens: 대안",
        "focus: any",
        "avoid: 시간 복잡도",
        "fixed_question: 그대로 물어요",
    ):
        assert part in text
    assert "교수 지시: 더 어렵게" in text and "지금 짚은 곳: 23행" in text
    assert "[질문 하나 다시 만들기]" not in render_brief(QuestionBrief.for_criteria("", (fixed,)))


async def test_live_question_generator_keeps_self_check_flags() -> None:
    submission, store = await uploaded_report()
    item = {
        "prompt": "표시한 표에서 비효과적 기도청결을 1순위로 둔 근거는 무엇인가요?",
        "topic": "우선순위 근거",
        "intent": "i",
        "block_id": "1-3",
        "concepts": [{"label": "객담", "keywords": ["객담", "가래"]}],
        "follow_up_hint": "h",
        "tap_task": {"prompt": "SpO2 칸을 눌러 보세요", "correct_block_id": "1-5"},
        "interjections": [],
        "lens": "근거",
        "goal_index": 0,
        "review_flags": ["틀에서 벗어남: 약물 용량을 물음"],
        "evidence": [" ".join(submission.page_block(1, 3).text.split())[:30]],
    }
    stub = StubClaude({"questions": [item]})
    generator = ClaudeQuestionGenerator(
        stub,  # type: ignore[arg-type]
        model="m",
        fallback=ScriptedQuestionGenerator(SampleLibrary()),
        images=store,
    )
    brief = QuestionBrief.for_criteria("안내문", (CRITERION,))
    drafts = await generator.generate(submission, 1, brief)
    assert drafts[0].flags == ("틀에서 벗어남: 약물 용량을 물음",) and drafts[0].goal_index == 0
    sent = stub.calls[0]["user"][-1]["text"]
    assert "기준마다 질문 하나" in sent and "ask: 세는 줄을 짚어" in sent


async def test_evaluator_receives_level_descriptors() -> None:
    question, submission = _question()
    question = replace(question, criterion=CRITERION)
    stub = StubClaude(dict(EVALUATION))
    evaluator = ClaudeAnswerEvaluator(stub, model="s", fallback=FakeAnswerEvaluator())  # type: ignore[arg-type]
    await evaluator.evaluate(
        EvaluationContext(
            submission=submission,
            question=question,
            turns=(TurnRecord(TurnKind.MAIN, question.prompt, "빨라서요"),),
        )
    )
    user = stub.calls[0]["user"]
    assert "[교수의 수준 문장]" in user
    assert "리스트와 비교해 키로 바로 찾는 장점을 말한다" in user and "빠르다고만 한다" in user
    plain, _ = _question()
    stub2 = StubClaude(dict(EVALUATION))
    evaluator2 = ClaudeAnswerEvaluator(stub2, model="s", fallback=FakeAnswerEvaluator())  # type: ignore[arg-type]
    await evaluator2.evaluate(
        EvaluationContext(
            submission=submission, question=plain, turns=(TurnRecord(TurnKind.MAIN, "q", "a"),)
        )
    )
    assert "[교수의 수준 문장]" not in stub2.calls[0]["user"]


async def test_follow_up_is_bound_to_the_criterion_and_keeps_reason() -> None:
    question, submission = _question()
    question = replace(question, criterion=CRITERION)
    stub = StubClaude(
        {
            "need_follow_up": True,
            "quoted_phrase": "빨라서",
            "prompt": "방금 '빨라서'라고 하셨는데, 무엇과 비교해 빠른가요?",
            "reason": "'빨라서'라고만 해서 비교 대상을 확인",
        }
    )
    policy = ClaudeFollowUpPolicy(stub, model="h", fallback=FakeFollowUpPolicy())  # type: ignore[arg-type]
    draft = await policy.decide(
        FollowUpContext(
            submission=submission,
            question=question,
            turns=(TurnRecord(TurnKind.MAIN, question.prompt, "음 빨라서요"),),
            required=True,
            follow_up_number=1,
        )
    )
    assert draft is not None and draft.reason == "'빨라서'라고만 해서 비교 대상을 확인"
    user = stub.calls[0]["user"]
    assert "[기준] 딕셔너리를 고른 이유를 설명할 수 있다" in user
    assert "[묻지 않을 것] 시간 복잡도 표기는 묻지 않는다" in user


async def test_scripted_generator_leaves_regeneration_to_rules() -> None:
    submission, _ = await uploaded_report()
    library = SampleLibrary()
    brief = QuestionBrief.for_criteria(
        "", (CRITERION,), sample_id="nursing-care", instruction="표를 짚어 줘"
    )
    drafts = await ScriptedQuestionGenerator(library).generate(submission, 1, brief)
    assert len(drafts) == 1 and drafts[0].script is None
    assert drafts[0].anchor.region_kind.value == "table"  # type: ignore[union-attr]


def test_instruction_focus_and_scripted_reason() -> None:
    assert instruction_focus("그래프 말고 표를 짚어 줘") is Focus.TABLE
    assert instruction_focus("표는 빼고 문단을") is Focus.TEXT
    assert instruction_focus("도표를 봐 주세요") is Focus.FIGURE
    assert instruction_focus("더 어렵게") is None
    assert (
        scripted_reason("방금 '원인부터'라고 하셨는데요") == "'원인부터'라고만 해서 근거를 더 확인"
    )
    assert scripted_reason("조금 더 말해 주세요") == "본 답을 같은 기준에서 더 구체적으로 확인"


async def test_live_path_never_lets_a_page_number_reach_the_student() -> None:
    """원칙 6(live): 모델이 탭 과제·끼어들기·꼬리질문에 쪽 번호를 쓰면 걸러 낸다."""
    submission, store = await uploaded_report()
    block = submission.page_block(1, 3)
    item = {
        "prompt": "표시한 표에서 비효과적 기도청결을 1순위로 둔 근거는 무엇인가요?",
        "topic": "우선순위 근거",
        "intent": "i",
        "block_id": "1-3",
        "concepts": [{"label": "객담", "keywords": ["객담", "가래"]}],
        "follow_up_hint": "2쪽 둘째 문단의 계획과는 어떻게 이어지나요?",
        "tap_task": {"prompt": "1쪽에서 산소포화도를 적은 곳을 눌러 보세요",
                     "correct_block_id": "1-2", "target_quote": ""},
        "interjections": [
            {"trigger_terms": ["객담"], "prompt": "방금 말한 객담이 1쪽 표와 어떻게 이어지나요?"},
            {"trigger_terms": ["수포음"], "prompt": "방금 말한 수포음이 이 판단과 어떻게 이어지나요?"},
        ],
        "lens": "근거",
        "goal_index": 0,
        "review_flags": [],
        "evidence": [" ".join(block.text.split())[:30]],
        "importance": 4, "authorship": 4, "trivia": False, "weight_reason": "핵심",
    }  # fmt: skip
    stub = StubClaude({"questions": [item]}, {"questions": [item]})
    generator = ClaudeQuestionGenerator(
        stub,  # type: ignore[arg-type]
        model="m",
        fallback=ScriptedQuestionGenerator(SampleLibrary()),
        images=store,
    )
    draft = (await generator.generate(submission, 1, QuestionBrief.for_criteria("", (CRITERION,))))[
        0
    ]
    sent = stub.calls[0]["user"][-1]["text"]
    assert (
        "[1-3] table · " in sent and "1쪽 표" not in sent
    )  # 상자 목록의 이름표에도 쪽 번호가 없다
    assert draft.follow_up_hint is None
    assert all("쪽" not in i.prompt for i in draft.interjections) and draft.interjections
    assert "쪽" not in draft.tap_task.prompt  # 안전한 탭 과제로 바뀐다
    last = "객담 때문에요"
    assert check_follow_up(submission, draft.anchor, "2쪽 표에서는 어떻게 되나요?", last)
    assert not check_follow_up(submission, draft.anchor, "표시한 표에서는 어떻게 되나요?", last)
