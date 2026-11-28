"""시연 대본(demo.json) 해석과 체험 모드 어댑터, 그리고 키가 없어 실행할 수 없는 live(Claude)
경로를 스텁 클라이언트로 검증한다(쪽 질문 생성·goal 초안·손풀이 읽기)."""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

import pytest

from app.application.ports import (
    EvaluationContext,
    FollowUpContext,
    QuestionBrief,
    TranscriptionRequest,
    TurnRecord,
)
from app.application.sources import FileSource, SampleSource
from app.domain.answer import TurnKind
from app.domain.assessment import Verdict
from app.domain.demo_script import DemoProfile
from app.domain.glossary import Glossary
from app.domain.question import Lens, Question
from app.domain.submission import BlockKind, RegionAnchor, Submission
from app.infrastructure.ai.claude_client import ClaudeCallError
from app.infrastructure.ai.claude_goals import ClaudeGoalDrafter
from app.infrastructure.ai.claude_handwriting import ClaudeHandwritingReader
from app.infrastructure.ai.claude_questions import ClaudeQuestionGenerator
from app.infrastructure.ai.fake import FakeFollowUpPolicy
from app.infrastructure.ai.goals import RuleBasedGoalDrafter, draft_goals
from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator
from app.infrastructure.ai.scripted import (
    ScriptedAnswerEvaluator,
    ScriptedFollowUpPolicy,
    ScriptedQuestionGenerator,
    ScriptedSpeechTranscriber,
    find_block,
)
from app.infrastructure.page_images import InMemoryPageImageStore
from app.infrastructure.sources.pages.convert import OfficeConverter
from app.infrastructure.sources.pages.loader import PageDocumentReader, PageFileLoader
from app.infrastructure.sources.sample_pack import BlockFinder, SamplePackError, parse_demo
from app.infrastructure.sources.samples import SAMPLE_DATA_DIR, SampleLibrary
from tests.infrastructure.pages_fixture import handwriting_png, report_pdf
from tests.infrastructure.test_ai_adapters import StubClaude

NURSING_READY = (SAMPLE_DATA_DIR / "nursing_care" / "demo.json").is_file()
needs_nursing = pytest.mark.skipif(not NURSING_READY, reason="간호 시연 과제가 아직 없다")


async def uploaded_report() -> tuple[Submission, InMemoryPageImageStore]:
    store = InMemoryPageImageStore()
    loader = PageFileLoader(PageDocumentReader(store), OfficeConverter(soffice_path="/no"))
    return await loader.load(FileSource(filename="report.pdf", content=report_pdf())), store


def _question(draft: Any, order: int = 1) -> Question:
    return Question.from_draft(draft, question_id=f"q{order}", order=order)


# ── 시연 대본 ───────────────────────────────────────────────────────────


@needs_nursing
async def test_demo_script_resolves_to_real_blocks_with_goals_and_lenses() -> None:
    library = SampleLibrary()
    submission = await library.load(SampleSource(sample_id="nursing-care", variant=3))
    drafts = await ScriptedQuestionGenerator(library).generate(submission, 3)
    pack = library.demo_pack("nursing-care")
    assert pack is not None
    assert [d.goal_index for d in drafts] == [q.goal_index for q in pack.questions] == [0, 1, 2]
    assert [d.lens for d in drafts] == [Lens.EVIDENCE, Lens.PROCESS, Lens.WHAT_IF]
    for draft, scripted in zip(drafts, pack.questions, strict=True):
        assert isinstance(draft.anchor, RegionAnchor)
        assert draft.anchor.page == scripted.anchor.page
        assert draft.anchor.region_kind is scripted.anchor.kind
        block = submission.page_block(draft.anchor.page, draft.anchor.block)
        assert scripted.anchor.find.replace(" ", "") in block.text.replace(" ", "")
        assert draft.script is not None and draft.prompt == scripted.prompt
        assert draft.tap_task.choice_kind.value == "region"
        assert all(c.page is not None and c.box is not None for c in draft.tap_task.choices)
        assert scripted.tap is not None
        target = find_block(submission, scripted.tap.target)
        assert draft.tap_task.correct == frozenset({target.block_id})


async def test_find_block_respects_kind_and_page() -> None:
    submission, _ = await uploaded_report()
    table = find_block(submission, BlockFinder(page=1, find="SpO2", kind=BlockKind.TABLE))
    assert table.kind is BlockKind.TABLE
    with pytest.raises(Exception, match="찾지 못했습니다"):
        find_block(submission, BlockFinder(page=2, find="SpO2", kind=BlockKind.TABLE))


@needs_nursing
async def test_script_is_skipped_for_an_unrelated_upload() -> None:
    submission, _ = await uploaded_report()
    generator = ScriptedQuestionGenerator(
        SampleLibrary(), HeuristicQuestionGenerator(lambda: random.Random(3))
    )
    brief = QuestionBrief(instructions="", goals=("a", "b", "c"), sample_id="nursing-care")
    drafts = await generator.generate(submission, 3, brief)
    assert all(d.script is None for d in drafts)
    assert all(isinstance(d.anchor, RegionAnchor) for d in drafts)


@needs_nursing
async def test_scripted_turns_follow_ups_and_verdicts_per_profile() -> None:
    library = SampleLibrary()
    submission = await library.load(SampleSource(sample_id="nursing-care"))
    drafts = await ScriptedQuestionGenerator(library).generate(submission, 3)
    question = _question(drafts[1], order=2)
    assert question.script is not None
    partial = question.script.for_profile(DemoProfile.PARTIAL)
    assert partial is not None
    transcriber, policy, evaluator = (
        ScriptedSpeechTranscriber(),
        ScriptedFollowUpPolicy(),
        ScriptedAnswerEvaluator(),
    )
    glossary = Glossary.from_submission(submission)

    async def say(index: int, kind: TurnKind, prompt: str) -> str:
        return await transcriber.transcribe(
            TranscriptionRequest(
                audio=None,  # type: ignore[arg-type]
                glossary=glossary,
                question=question,
                turn_kind=kind,
                turn_prompt=prompt,
                attempt_number=1,
                turn_index=index,
                profile=DemoProfile.PARTIAL,
            )
        )

    main = await say(0, TurnKind.MAIN, question.prompt)
    assert main == partial.turns[0].answer
    turns = (TurnRecord(TurnKind.MAIN, question.prompt, main),)
    follow = await policy.decide(
        FollowUpContext(submission, question, turns, True, 1, DemoProfile.PARTIAL)
    )
    assert follow is not None and follow.prompt == partial.turns[1].follow_up
    answer = await say(1, TurnKind.FOLLOW_UP, follow.prompt)
    turns = (*turns, TurnRecord(TurnKind.FOLLOW_UP, follow.prompt, answer))
    assert await policy.decide(FollowUpContext(submission, question, turns, False, 2)) is None
    assessment = await evaluator.evaluate(EvaluationContext(submission, question, turns))
    assert assessment.verdict is Verdict.PARTIAL and assessment.summary == partial.summary

    # 대본과 다른 답(학생이 직접 타이핑)에는 규칙 기반 꼬리질문 — 글에 "동작"을 묻지 않는다
    own = (TurnRecord(TurnKind.MAIN, question.prompt, "음 가래가 묽어져서 잘 나온다고 배웠어요"),)
    fallback = await policy.decide(FollowUpContext(submission, question, own, True, 1))
    assert fallback is not None and fallback.prompt != partial.turns[1].follow_up
    assert "동작" not in fallback.prompt

    relayed = await transcriber.transcribe(
        TranscriptionRequest(
            audio=None,  # type: ignore[arg-type]
            glossary=glossary,
            question=_question(drafts[0], order=1),
            turn_kind=TurnKind.MAIN,
            turn_prompt=drafts[0].prompt,
            attempt_number=1,
            profile=DemoProfile.RELAYED,
        )
    )
    assert relayed.startswith(drafts[0].prompt)  # 낭독 시연은 질문을 먼저 소리 내어 읽는다


def test_demo_json_goal_numbers_may_start_at_one(tmp_path: Path) -> None:
    profile = {"verdict": "understood", "summary": "", "turns": [{"answer": "음, 네."}]}
    data = {
        "id": "x",
        "major": "수학",
        "title": "t",
        "assignment": {"course": "c", "title": "t", "instructions": "i", "goals": ["a", "b"]},
        "questions": [
            {"goal": g, "lens": "과정", "topic": "t", "anchor": {"page": 1, "find": "f"},
             "prompt": "p", "concepts": [], "profiles": {"strong": profile}}
            for g in (1, 2)
        ],
    }  # fmt: skip
    path = tmp_path / "demo.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert [q.goal_index for q in parse_demo(path).questions] == [0, 1]
    data["questions"][0]["profiles"] = {"strong": {"verdict": "understood", "turns": []}}  # type: ignore[index]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SamplePackError):
        parse_demo(path)


# ── 업로드(대본 없음)의 규칙 기반 질문 ───────────────────────────────────────


async def test_heuristic_page_questions_mix_kinds_lenses_and_point_at_the_marked_box() -> None:
    submission, _ = await uploaded_report()
    brief = QuestionBrief(
        instructions="",
        goals=("간호진단의 우선순위를 설명할 수 있다", "산소포화도 변화를 설명할 수 있다"),
    )
    drafts = HeuristicQuestionGenerator(lambda: random.Random(5)).generate_sync(
        submission, 3, brief
    )
    assert len(drafts) == 3
    kinds = {d.anchor.region_kind for d in drafts if isinstance(d.anchor, RegionAnchor)}
    assert {BlockKind.TABLE, BlockKind.FIGURE} <= kinds
    assert len({d.lens for d in drafts}) == 3
    assert {d.goal_index for d in drafts} >= {0, 1}
    for draft in drafts:
        assert isinstance(draft.anchor, RegionAnchor)
        # 학생은 쪽 번호를 기억하지 못한다: 번호 대신 화면에 표시한 곳을 가리킨다.
        assert "표시한" in draft.prompt
        assert "쪽" not in draft.prompt
        assert draft.tap_task.correct <= {c.id for c in draft.tap_task.choices}
        follow = await FakeFollowUpPolicy().decide(
            FollowUpContext(
                submission,
                _question(draft),
                (
                    TurnRecord(
                        TurnKind.MAIN, draft.prompt, "음 산소포화도가 떨어져서 기도청결이 먼저예요"
                    ),
                ),
                True,
                1,
            )
        )
        assert follow is not None and "동작" not in follow.prompt


# ── live(Claude) 경로: 키가 없어 스텁으로만 검증 ─────────────────────────────


async def test_claude_page_questions_send_images_and_blocks_and_retry_bad_ids() -> None:
    submission, store = await uploaded_report()
    table = next(b for b in submission.page_blocks if b.kind is BlockKind.TABLE)
    figure = next(b for b in submission.page_blocks if b.kind is BlockKind.FIGURE)
    text = next(b for b in submission.page_blocks if b.label.endswith("첫째 문단"))

    def item(block_id: str, tap_id: str, lens: str, goal: int) -> dict[str, Any]:
        return {
            "block_id": block_id, "prompt": "질문", "topic": "주제", "intent": "의도",
            "concepts": [{"label": "개념", "keywords": ["객담", "가래"]}],
            "follow_up_hint": "", "interjections": [],
            "tap_task": {"prompt": "눌러 보세요", "correct_block_id": tap_id},
            "lens": lens, "goal_index": goal,
        }  # fmt: skip

    bad = {"questions": [item("9-9", table.block_id, "근거", 0)] * 3}
    good = {
        "questions": [
            item(table.block_id, text.block_id, "근거", 0),
            item(figure.block_id, table.block_id, "연결", 1),
            item(text.block_id, figure.block_id, "과정", 7),
        ]
    }
    stub = StubClaude(bad, good)
    generator = ClaudeQuestionGenerator(
        stub,  # type: ignore[arg-type]
        model="claude-sonnet-5-5",
        fallback=HeuristicQuestionGenerator(),
        images=store,
    )
    brief = QuestionBrief(instructions="간호과정을 쓰시오", goals=("우선순위", "기전"))
    drafts = await generator.generate(submission, 3, brief)
    assert len(stub.calls) == 2  # 없는 상자 id → 한 번 다시 요청
    user = stub.calls[0]["user"]
    assert isinstance(user, list)
    images = [b for b in user if b["type"] == "image"]
    assert len(images) == len(submission.sheets)
    prompt = user[-1]["text"]
    assert f"[{table.block_id}] table" in prompt and "0. 우선순위" in prompt
    assert "9쪽 9번 상자" in stub.calls[1]["user"][-1]["text"]
    assert [d.goal_index for d in drafts] == [0, 1, None]  # 범위 밖 goal은 버린다
    assert [d.lens for d in drafts] == [Lens.EVIDENCE, Lens.CONNECTION, Lens.PROCESS]
    first = drafts[0]
    assert isinstance(first.anchor, RegionAnchor) and first.anchor.block == table.block
    assert first.tap_task.correct == frozenset({text.block_id})


async def test_claude_goal_drafter_and_fallback() -> None:
    stub = StubClaude({"goals": ["우선순위를 설명할 수 있다", "기전을 설명할 수 있다", ""]})
    drafter = ClaudeGoalDrafter(stub, model="claude-sonnet-5-5", fallback=RuleBasedGoalDrafter())  # type: ignore[arg-type]
    assert await drafter.draft("안내문") == ["우선순위를 설명할 수 있다", "기전을 설명할 수 있다"]
    offline = ClaudeGoalDrafter(
        StubClaude(ClaudeCallError("offline")),  # type: ignore[arg-type]
        model="claude-sonnet-5-5",
        fallback=RuleBasedGoalDrafter(),
    )
    assert await offline.draft("오차의 원인을 분석하시오.") == draft_goals(
        "오차의 원인을 분석하시오."
    )


def test_rule_based_goals_come_from_the_instructions() -> None:
    goals = draft_goals(
        "폐렴 환자의 간호과정을 사정, 진단, 계획, 평가 순서로 작성하시오. "
        "간호진단의 우선순위를 정하고 그 근거를 제시하시오. 이론값과 실험값을 비교하시오."
    )
    assert goals[0] == "폐렴 환자의 간호과정을 자기 말로 설명할 수 있다"
    assert "간호진단의 우선순위의 근거를 자기 말로 댈 수 있다" in goals
    assert "이론값과 실험값을 비교해 차이를 설명할 수 있다" in goals
    assert 2 <= len(draft_goals("열심히 하세요")) <= 4


async def test_live_handwriting_reader_is_used_for_photos_unless_offline() -> None:
    stub = StubClaude(
        {
            "lines": [
                {"box": [0.1, 0.1, 0.9, 0.2], "text": "f(x)=x^2"},
                {"box": [0, 0, 0, 0], "text": ""},
            ]
        },
        ClaudeCallError("offline"),
    )
    reader = ClaudeHandwritingReader(stub, model="claude-sonnet-5-5")  # type: ignore[arg-type]
    loader = PageFileLoader(
        PageDocumentReader(InMemoryPageImageStore()),
        OfficeConverter(soffice_path="/no"),
        handwriting=reader,
    )
    live = await loader.load(FileSource(filename="a.png", content=handwriting_png()))
    assert [(b.label, b.text) for b in live.page_blocks] == [("풀이 1번째 줄", "f(x)=x^2")]
    assert stub.calls[0]["user"][0]["type"] == "image"
    failed = await loader.load(FileSource(filename="b.jpg", content=handwriting_png()))
    assert len(failed.page_blocks) >= 3  # Claude 실패 → 가로 띠
    offline = await loader.load(
        FileSource(filename="c.png", content=handwriting_png(), offline=True)
    )
    assert len(stub.calls) == 2 and len(offline.page_blocks) >= 3


@pytest.mark.skipif(
    not (SAMPLE_DATA_DIR / "calc_handwriting" / "demo.json").is_file(), reason="손풀이 과제가 없다"
)
async def test_handwriting_script_finds_the_exact_formula_line() -> None:
    library = SampleLibrary()
    submission = await library.load(SampleSource(sample_id="calc-handwriting"))
    drafts = await ScriptedQuestionGenerator(library).generate(submission, 3)
    second = drafts[1].anchor
    assert isinstance(second, RegionAnchor)
    assert "/ (x + 2y)" in submission.page_block(second.page, second.block).text
    assert second.label == "풀이 5번째 줄"
