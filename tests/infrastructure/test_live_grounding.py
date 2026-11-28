"""live(Claude) 경로의 근거 확인: 후보 선별·재요청·탭 대체·검증 단계·평가 요약 사후 검사.
네트워크 없이 스텁 클라이언트로만 검증한다."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.application.ports import EvaluationContext, QuestionBrief, TurnRecord
from app.domain.answer import TurnKind
from app.domain.assessment import SUMMARY_FLAG
from app.domain.grounding import GROUNDING_FLAG
from app.domain.question import Question
from app.domain.question_quality import TRIVIA_FLAG
from app.domain.rubric import ALIGNMENT_FLAG, Blueprint, Criterion, LevelDescriptors
from app.domain.submission import DocumentChunk, MaterialKind, SourceKind, SourceRef, Submission
from app.infrastructure.ai.claude_client import ClaudeCallError
from app.infrastructure.ai.claude_evaluator import ClaudeAnswerEvaluator
from app.infrastructure.ai.claude_questions import (
    ClaudeQuestionGenerator,
    reads_as_question_to_student,
    render_brief,
)
from app.infrastructure.ai.claude_verifier import ClaudeQuestionVerifier
from app.infrastructure.ai.fake import FakeAnswerEvaluator
from app.infrastructure.ai.prompts import questions as prompts
from tests.conftest import load_sample, seeded_generator
from tests.infrastructure.test_ai_adapters import StubClaude

CODE = load_sample("word-count")
CHUNK = CODE.code_chunks[0]


def item(
    start: int,
    end: int,
    prompt: str,
    *,
    evidence: str | None = None,
    tap_line: int | None = None,
    tap_prompt: str = "단어를 세는 줄을 눌러 보세요",
    target_quote: str = "",
    importance: int = 4,
    authorship: int = 4,
    trivia: bool = False,
) -> dict[str, Any]:
    tap = tap_line or end
    return {
        "prompt": prompt, "topic": "흐름", "intent": "설계 이해",
        "path": "word_count.py", "line_start": start, "line_end": end, "highlight_line": start,
        "concepts": [{"label": "정규화", "keywords": ["정규화", "소문자"]}],
        "follow_up_hint": "", "interjections": [],
        "tap_task": {"prompt": tap_prompt, "correct_line": tap, "choice_lines": [tap, start],
                     "target_quote": target_quote},
        "lens": "과정", "goal_index": -1, "review_flags": [],
        "evidence": [evidence if evidence is not None else CHUNK.line(start + 1).strip()],
        "importance": importance, "authorship": authorship, "trivia": trivia,
        "weight_reason": "핵심 흐름",
    }  # fmt: skip


GOOD = item(22, 31, "count_words가 단어를 세기 전에 normalize를 거치게 한 이유는 무엇인가요?")


def generator(stub: StubClaude, **kw: Any) -> ClaudeQuestionGenerator:
    return ClaudeQuestionGenerator(stub, model="m", fallback=seeded_generator(), **kw)  # type: ignore[arg-type]


async def test_trivia_candidates_are_dropped_and_the_reason_is_sent_back() -> None:
    trivia = item(
        17, 19, "18번째 줄에서 리스트 대신 딕셔너리를 쓴 이유는 무엇인가요?", importance=5
    )
    self_marked = item(34, 36, "top_n의 정렬 방식은요?", trivia=True)
    stub = StubClaude({"questions": [trivia, self_marked, GOOD]}, {"questions": []})
    drafts = await generator(stub).generate(CODE, 1)
    assert drafts[0].prompt == GOOD["prompt"]
    assert len(stub.calls) == 1  # 깨끗한 후보로 채워졌으면 다시 묻지 않는다


async def test_ungrounded_question_triggers_regeneration_then_is_never_used() -> None:
    invented = item(22, 31, "count_tokens()가 캐시를 쓰는 이유는 무엇인가요?")
    stub = StubClaude({"questions": [invented]}, {"questions": [GOOD]})
    drafts = await generator(stub).generate(CODE, 1)
    assert len(stub.calls) == 2
    assert "count_tokens" in stub.calls[1]["user"]  # 무엇이 없는지 알려 주고 재요청
    assert drafts[0].prompt == GOOD["prompt"] and drafts[0].evidence
    still_bad = StubClaude({"questions": [invented]}, {"questions": [invented]})
    filled = await generator(still_bad).generate(CODE, 1)
    assert "count_tokens" not in filled[0].prompt  # 끝까지 근거 없으면 버리고 규칙 기반으로 채운다


async def test_missing_evidence_is_flagged_not_silently_passed() -> None:
    weak = item(22, 31, GOOD["prompt"], evidence="이 줄은 제출물에 없습니다")
    stub = StubClaude({"questions": [weak]}, {"questions": [weak]})
    drafts = await generator(stub).generate(CODE, 1)
    assert GROUNDING_FLAG in drafts[0].flags and drafts[0].evidence == ()


async def test_weak_self_rating_is_kept_only_with_a_flag() -> None:
    low = item(22, 31, GOOD["prompt"], importance=2)
    stub = StubClaude({"questions": [low]}, {"questions": [low]})
    drafts = await generator(stub).generate(CODE, 1)
    assert TRIVIA_FLAG in drafts[0].flags


async def test_tap_that_names_something_absent_is_replaced_by_a_safe_tap() -> None:
    wrong_tap = item(
        22, 31, GOOD["prompt"], tap_line=30, tap_prompt="STOPWORDS를 거르는 줄을 눌러 보세요"
    )
    stub = StubClaude({"questions": [wrong_tap]}, {"questions": [wrong_tap]})
    drafts = await generator(stub).generate(CODE, 1)
    task = drafts[0].tap_task
    assert "STOPWORDS" not in task.prompt and task.correct == frozenset({"22"})
    assert GROUNDING_FLAG in drafts[0].flags
    right_tap = item(22, 31, GOOD["prompt"], tap_line=28, tap_prompt="STOPWORDS를 거르는 줄을 눌러 보세요",
                     target_quote="if word in STOPWORDS")  # fmt: skip
    stub = StubClaude({"questions": [right_tap]})
    kept = await generator(stub).generate(CODE, 1)
    assert kept[0].tap_task.correct == frozenset({"28"}) and not kept[0].flags


async def test_verifier_runs_once_at_low_effort_and_only_adds_flags() -> None:
    stub = StubClaude(
        {"questions": [GOOD]},
        {
            "reviews": [
                {"index": 0, "grounded": False, "important": True, "trivia": False, "note": "x"}
            ]
        },
    )
    drafts = await generator(stub, verifier=ClaudeQuestionVerifier(stub, model="m")).generate(  # type: ignore[arg-type]
        CODE, 1
    )
    assert stub.calls[1]["effort"] == "low" and stub.calls[1]["model"] == "m"
    assert drafts[0].prompt == GOOD["prompt"] and GROUNDING_FLAG in drafts[0].flags


ALT = item(
    46,
    59,
    "main에서 파일을 찾지 못했을 때 1을 돌려주게 한 이유는 무엇인가요?",
    tap_line=57,
    authorship=3,
)  # GOOD보다 순위는 낮지만 결정적 검사는 깨끗한 둘째 후보
FLAG_FIRST = {"reviews": [{"index": 0, "grounded": False, "important": True, "trivia": False}]}
PASS_FIRST = {"reviews": [{"index": 0, "grounded": True, "important": True, "trivia": False}]}
TRIVIA_FIRST = {"reviews": [{"index": 0, "grounded": True, "important": True, "trivia": True}]}


def verified(stub: StubClaude) -> ClaudeQuestionGenerator:
    return generator(stub, verifier=ClaudeQuestionVerifier(stub, model="m"))  # type: ignore[arg-type]


async def test_flagged_question_is_swapped_for_a_verified_alternative() -> None:
    stub = StubClaude({"questions": [GOOD, ALT]}, FLAG_FIRST, PASS_FIRST)
    drafts = await verified(stub).generate(CODE, 1)
    assert len(stub.calls) == 3  # 생성 1 + 검증 1 + 대안 검증 1
    assert stub.calls[2]["effort"] == "low" and ALT["prompt"] in stub.calls[2]["user"]
    assert GOOD["prompt"] not in stub.calls[2]["user"]  # 대안만 다시 점검한다
    assert drafts[0].prompt == ALT["prompt"] and drafts[0].flags == ()


async def test_flagged_question_is_kept_when_the_alternative_is_also_flagged() -> None:
    stub = StubClaude({"questions": [GOOD, ALT]}, FLAG_FIRST, TRIVIA_FIRST)
    drafts = await verified(stub).generate(CODE, 1)
    assert len(stub.calls) == 3
    assert drafts[0].prompt == GOOD["prompt"] and drafts[0].flags == (GROUNDING_FLAG,)


async def test_unverified_alternative_is_never_swapped_in() -> None:
    failed = StubClaude({"questions": [GOOD, ALT]}, FLAG_FIRST, ClaudeCallError("down"))
    drafts = await verified(failed).generate(CODE, 1)
    assert drafts[0].prompt == GOOD["prompt"] and GROUNDING_FLAG in drafts[0].flags
    silent = StubClaude({"questions": [GOOD, ALT]}, FLAG_FIRST, {"reviews": []})
    drafts = await verified(silent).generate(CODE, 1)  # 검토가 빠진 대안도 통과로 치지 않는다
    assert drafts[0].prompt == GOOD["prompt"] and GROUNDING_FLAG in drafts[0].flags


async def test_only_clean_strong_alternatives_are_considered() -> None:
    weak = item(46, 59, ALT["prompt"], tap_line=57, importance=2)
    no_evidence = item(46, 59, ALT["prompt"], tap_line=57, evidence="제출물에 없는 문장")
    for alternative in (weak, no_evidence):
        stub = StubClaude({"questions": [GOOD, alternative]}, FLAG_FIRST)
        drafts = await verified(stub).generate(CODE, 1)
        assert len(stub.calls) == 2  # 쓸 대안이 없으면 추가 검증 호출도 없다
        assert drafts[0].prompt == GOOD["prompt"] and GROUNDING_FLAG in drafts[0].flags
    passed = StubClaude({"questions": [GOOD, ALT]}, PASS_FIRST)
    drafts = await verified(passed).generate(CODE, 1)
    assert len(passed.calls) == 2 and drafts[0].prompt == GOOD["prompt"] and not drafts[0].flags


NINE = Submission(
    title="낙상 보고서",
    source=SourceRef(SourceKind.SAMPLE, "t"),
    material=MaterialKind.DOCUMENT,
    chunks=(DocumentChunk(1, 1, "병동 환자 9명을 대상으로 TUG를 측정했다."),),
)


async def test_evaluator_rewrites_a_summary_that_denies_the_submission() -> None:
    draft = (await seeded_generator().generate(NINE, 1))[0]
    question = Question.from_draft(draft, question_id="q1", order=1)
    context = EvaluationContext(
        submission=NINE,
        question=question,
        turns=(TurnRecord(TurnKind.MAIN, question.prompt, "환자 9명을 골라서 측정했어요"),),
    )
    data = {
        "verdict": "partial",
        "summary": "학생이 말한 '9명'은 원문에 없는 내용임",
        "evidence_quotes": ["환자 9명을 골라서"],
        "concepts_explained": ["표본 선정"],
        "concepts_missing": [
            {"concept": "표본 30명의 근거", "asked_quote": "방법을 고른 이유는 무엇"}
        ],
        "main_coverage": 0.5,
        "follow_up_coverage": -1,
    }
    evaluator = ClaudeAnswerEvaluator(StubClaude(data), model="m", fallback=FakeAnswerEvaluator())  # type: ignore[arg-type]
    result = await evaluator.evaluate(context)
    assert "원문에 없는" not in result.summary and result.flags == (SUMMARY_FLAG,)
    assert result.concepts_missing == ()  # 지어낸 '30명'이 든 개념은 뺀다
    assert result.evidence_quotes == ("환자 9명을 골라서",)
    clean = ClaudeAnswerEvaluator(
        StubClaude(replace_summary(data, "표본 선정 이유는 설명함")),
        model="m",
        fallback=FakeAnswerEvaluator(),  # type: ignore[arg-type]
    )
    ok = await clean.evaluate(context)
    assert ok.summary == "표본 선정 이유는 설명함" and ok.flags == ()


def replace_summary(data: dict[str, Any], summary: str) -> dict[str, Any]:
    return {**data, "summary": summary, "concepts_missing": []}


async def test_summary_quoting_level_names_and_rubric_sentences_survives() -> None:
    draft = (await seeded_generator().generate(NINE, 1))[0]
    criterion = Criterion.of(
        0,
        "표본을 고른 이유를 설명할 수 있다",
        LevelDescriptors.of(
            understood="표본 9명을 고른 기준 두 가지를 말한다",
            partial="기준을 하나만 말한다",
            not_explained="기준을 말하지 못한다",
        ),
    )
    question = replace(Question.from_draft(draft, question_id="q1", order=1), criterion=criterion)
    context = EvaluationContext(
        submission=NINE,
        question=question,
        turns=(TurnRecord(TurnKind.MAIN, question.prompt, "환자 9명을 골라서 측정했어요"),),
    )
    data = {
        "verdict": "partial",
        "evidence_quotes": [],
        "concepts_explained": [],
        "concepts_missing": [],
        "main_coverage": 0.5,
        "follow_up_coverage": -1,
    }
    for summary in (
        "고른 기준을 하나만 대 '부분 이해' 문장에 가까움",
        "'이해함'의 '기준 두 가지'에는 못 미치고 '기준을 하나만 말한다'에 해당",
        "'표본을 고른 이유'는 말했지만 '설명 못함'은 아님",
    ):
        evaluator = ClaudeAnswerEvaluator(
            StubClaude({**data, "summary": summary}),  # type: ignore[arg-type]
            model="m",
            fallback=FakeAnswerEvaluator(),
        )
        result = await evaluator.evaluate(context)
        assert result.summary == summary and result.flags == ()
    # 허용 목록은 판정 이름·루브릭 문장뿐이다: 지어낸 인용·숫자는 여전히 걸린다.
    invented = ClaudeAnswerEvaluator(
        StubClaude({**data, "summary": "'부분 이해'에 가깝고 '무작위 추출'을 30명에게 했다고 함"}),  # type: ignore[arg-type]
        model="m",
        fallback=FakeAnswerEvaluator(),
    )
    result = await invented.evaluate(context)
    assert result.flags == (SUMMARY_FLAG,) and "무작위" not in result.summary


BRIEF = QuestionBrief.for_criteria(
    "안내문",
    (
        Criterion.of(
            0,
            "정규화를 먼저 하는 이유를 설명할 수 있다",
            blueprint=Blueprint.of(
                ask="세기 전에 정규화를 거치게 한 이유를 묻는다", avoid="정규식 문법은 묻지 않는다"
            ),
        ),
        Criterion.of(1, "종료 코드", blueprint=Blueprint.of(fixed_question=ALT["prompt"])),
    ),
)


def review(index: int, **verdict: bool) -> dict[str, Any]:
    base = {"index": index, "grounded": True, "important": True, "trivia": False, "aligned": True}
    return {**base, **verdict, "note": "x"}


async def test_verifier_is_shown_the_rubric_for_each_question() -> None:
    stub = StubClaude({"reviews": [review(0), review(1)]})
    drafts = [
        replace((await generator(StubClaude({"questions": [GOOD]})).generate(CODE, 1))[0], goal_index=0),
        replace((await generator(StubClaude({"questions": [ALT]})).generate(CODE, 1))[0], goal_index=1),
    ]  # fmt: skip
    verdicts = await ClaudeQuestionVerifier(stub, model="m").assess(CODE, drafts, BRIEF.criteria)  # type: ignore[arg-type]
    sent = stub.calls[0]["user"]
    assert "[교수의 기준] 정규화를 먼저 하는 이유를 설명할 수 있다" in sent
    assert "ask: 세기 전에 정규화를 거치게 한 이유를 묻는다" in sent
    assert "avoid: 정규식 문법은 묻지 않는다" in sent and "고정 질문" in sent
    assert "aligned" in stub.calls[0]["schema"]["properties"]["reviews"]["items"]["required"]
    assert "ask가 시킨 대로 묻는 질문" in stub.calls[0]["system"]
    assert verdicts == [(), ()]
    plain = StubClaude({"reviews": [review(0)]})
    await ClaudeQuestionVerifier(plain, model="m").assess(CODE, drafts[:1])  # type: ignore[arg-type]
    assert "[교수의 기준]" not in plain.calls[0]["user"]  # 기준이 없는 세션은 예전 그대로


async def test_verifier_flags_misaligned_questions_but_not_the_professors_fixed_question() -> None:
    stub = StubClaude(
        {"reviews": [review(0, aligned=False), review(1, aligned=False, trivia=True, important=False)]}
    )  # fmt: skip
    drafts = [
        replace((await generator(StubClaude({"questions": [GOOD]})).generate(CODE, 1))[0], goal_index=0),
        replace((await generator(StubClaude({"questions": [ALT]})).generate(CODE, 1))[0], goal_index=1),
    ]  # fmt: skip
    verdicts = await ClaudeQuestionVerifier(stub, model="m").assess(CODE, drafts, BRIEF.criteria)  # type: ignore[arg-type]
    assert verdicts[0] == (ALIGNMENT_FLAG,)
    assert verdicts[1] == ()  # 교수가 문장까지 정한 질문은 지엽·기준 여부를 따지지 않는다
    loose = StubClaude({"reviews": [review(0, aligned=False, trivia=True)]})
    unbound = await ClaudeQuestionVerifier(loose, model="m").assess(CODE, drafts[:1])  # type: ignore[arg-type]
    assert unbound == [(TRIVIA_FLAG,)]  # 기준이 없으면 aligned는 보지 않는다


async def test_generator_passes_criteria_to_the_verifier_and_swaps_a_misaligned_question() -> None:
    first, second = {**GOOD, "goal_index": 0}, {**ALT, "goal_index": 0}
    stub = StubClaude(
        {"questions": [first, second]},
        {"reviews": [review(0, aligned=False)]},
        {"reviews": [review(0)]},
    )
    brief = QuestionBrief.for_criteria("안내문", BRIEF.criteria[:1])
    drafts = await verified(stub).generate(CODE, 1, brief)
    assert "[교수의 기준]" in stub.calls[1]["user"] and "[교수의 기준]" in stub.calls[2]["user"]
    assert drafts[0].prompt == ALT["prompt"] and drafts[0].flags == ()


def test_follow_up_hint_must_read_as_a_question_to_the_student() -> None:
    for note in (
        "산소를 늘려도 SpO2가 충분히 오르지 않은 자료와 어떻게 연결되는지 물어보세요.",
        "일반 기침에서는 왜 기도 허탈이 더 생기는지 비교해 보게 하세요.",
        "표의 근거 칸과 설문 수치를 연결해 결론까지 이어 말하는지 확인",
        "심장·신장 기능을 먼저 확인한 이유도 이어 물으세요.",
        "2y는 어디서 왔고 dy/dx는 왜 곱해졌는지 나눠서 말하게 하세요.",
    ):
        assert not reads_as_question_to_student(note), note
    for spoken in (
        "그렇게 판단한 근거가 된 자료를 하나만 더 짚어 주시겠어요?",
        "그 처리를 빼면 결과가 어떻게 달라질까요?",
        "그 과정을 한 단계씩, 과제에 쓴 내용을 짚어 가며 다시 말해 주세요.",
    ):
        assert reads_as_question_to_student(spoken), spoken


async def test_hint_written_as_a_note_to_the_professor_is_never_kept() -> None:
    note = {**GOOD, "follow_up_hint": "정규화를 빼면 어떻게 되는지 이어서 물어보세요."}
    spoken = {**GOOD, "follow_up_hint": "정규화를 빼면 결과가 어떻게 달라질까요?"}
    dropped = await generator(StubClaude({"questions": [note]})).generate(CODE, 1)
    kept = await generator(StubClaude({"questions": [spoken]})).generate(CODE, 1)
    assert (
        dropped[0].follow_up_hint is None
    )  # 학생에게 읽히는 문장이 아니다 → 안전한 일반 질문을 쓴다
    assert kept[0].follow_up_hint == spoken["follow_up_hint"]
    assert (
        "학생에게 그대로 읽어 줄" in prompts.SYSTEM
        and "답을 먼저 말해 주지 않습니다" in prompts.SYSTEM
    )


def test_brief_tells_the_generator_what_the_student_must_say_unprompted() -> None:
    criterion = Criterion.of(
        0,
        "오차의 방향을 설명할 수 있다",
        LevelDescriptors.of(understood="농도가 낮아 산도가 크게 계산된다고 말한다"),
        Blueprint.of(ask="오차 원인이 결과를 어느 방향으로 바꾸는지 묻는다"),
    )
    text = render_brief(QuestionBrief.for_criteria("안내", (criterion,)))
    assert "must_say(질문에 쓰지 말 것): 농도가 낮아 산도가 크게 계산된다고 말한다" in text
    bare = render_brief(QuestionBrief.for_criteria("안내", (Criterion.of(0, "기준"),)))
    assert "must_say" not in bare


async def test_a_question_type_the_professor_mandated_is_not_dropped_as_trivia() -> None:
    asked = item(
        22, 31, "count_words에서 리스트 대신 딕셔너리를 고른 이유는 무엇인가요?", importance=4
    )
    asked["goal_index"] = 0
    mandated = QuestionBrief.for_criteria(
        "안내",
        (Criterion.of(0, "자료구조", blueprint=Blueprint.of(ask="리스트 대신 딕셔너리를 고른 이유를 묻는다")),),
    )  # fmt: skip
    kept = await generator(StubClaude({"questions": [asked]})).generate(CODE, 1, mandated)
    assert kept[0].prompt == asked["prompt"]  # 교수가 시킨 질문은 버리지 않는다
    other = QuestionBrief.for_criteria("안내", (Criterion.of(0, "정규화의 이유"),))
    stub = StubClaude({"questions": [asked]}, {"questions": [{**GOOD, "goal_index": 0}]})
    dropped = await generator(stub).generate(CODE, 1, other)
    assert dropped[0].prompt == GOOD["prompt"] and "지엽적인 질문" in stub.calls[1]["user"]
