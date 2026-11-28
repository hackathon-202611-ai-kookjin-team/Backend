"""시연 대본의 말투 변형: 같은 원형의 학생들이 같은 요약·인용 문장을 공유하지 않게 하되, 판정·개념·
확인 신호는 원형 그대로이고 인용은 그 변형의 답에 글자 그대로 있다."""

from __future__ import annotations

from collections import Counter

import pytest

from app.application.ports import (
    EvaluationContext,
    FollowUpContext,
    TranscriptionRequest,
    TurnRecord,
)
from app.application.sources import SampleSource
from app.application.use_cases.seed_demo import NURSING, DemoStudent, script_variants
from app.domain.answer import TurnKind
from app.domain.assessment import Verdict
from app.domain.demo_script import DemoProfile, ProfileScript, ScriptedTurn, ScriptVariant
from app.domain.glossary import Glossary
from app.domain.question import Question
from app.domain.session import DemoScenario
from app.domain.submission import Submission
from app.infrastructure.ai.scripted import (
    ScriptedAnswerEvaluator,
    ScriptedFollowUpPolicy,
    ScriptedQuestionGenerator,
    ScriptedSpeechTranscriber,
)
from app.infrastructure.integrity.style import RuleBasedStyleDetector
from app.infrastructure.sources.samples import SAMPLE_DATA_DIR, SampleLibrary
from tests.api.test_flow import make_client

NURSING_READY = (SAMPLE_DATA_DIR / "nursing_care" / "demo.json").is_file()
S, P, W, R = DemoProfile.STRONG, DemoProfile.PARTIAL, DemoProfile.WEAK, DemoProfile.RELAYED


def test_profile_forms_cycle_from_the_original() -> None:
    script = ProfileScript(
        verdict=Verdict.PARTIAL,
        summary="원형",
        turns=(ScriptedTurn("가"),),
        variants=(ScriptVariant("변형 1", (ScriptedTurn("나"),)),),
    )
    assert [f.summary for f in script.forms] == ["원형", "변형 1"]
    assert script.form(0).summary == "원형" and script.form(3).summary == "변형 1"
    assert all(f.verdict is Verdict.PARTIAL and not f.variants for f in script.forms)
    plain = ProfileScript(verdict=Verdict.UNDERSTOOD, summary="하나", turns=(ScriptedTurn("가"),))
    assert plain.form(5) is not plain and plain.form(5).summary == "하나"


def test_variants_are_dealt_round_robin_within_the_same_criterion_and_profile() -> None:
    plan = script_variants(
        [
            DemoStudent("가", profiles=(S, W, P)),
            DemoStudent("나", profiles=(S, W, W)),
            DemoStudent("다", DemoScenario.RELAYED, (R, R, R)),  # 낭독 대본은 나누지 않는다
            DemoStudent("라", profiles=(P, W, P)),
        ]
    )
    assert [plan[(n, 0)] for n in ("가", "나")] == [0, 1]
    assert plan[("라", 0)] == 0  # 기준 0의 부분 이해는 첫 학생
    assert [plan[(n, 1)] for n in ("가", "나", "라")] == [0, 1, 2]
    assert ("다", 0) not in plan
    # 간호 지금 과제: 기준 1의 설명 못함 10명이 한 문장을 공유하지 않는다
    nursing = script_variants(NURSING.students)
    weak = [
        nursing[(s.name, 1)]
        for s in NURSING.students
        if s.scenario is DemoScenario.HONEST and s.profiles[1] is W
    ]
    assert len(weak) >= 8 and weak == list(range(len(weak)))  # 말투 수로 돌려 쓴다(0 = 원형)


@pytest.mark.skipif(not NURSING_READY, reason="간호 시연 과제가 아직 없다")
async def test_every_nursing_variant_keeps_the_verdict_concepts_and_quotes_its_own_words() -> None:
    library = SampleLibrary()
    submission = await library.load(SampleSource(sample_id="nursing-care"))
    drafts = await ScriptedQuestionGenerator(library).generate(submission, 3)
    glossary = Glossary.from_submission(submission)
    transcriber, policy, evaluator = (
        ScriptedSpeechTranscriber(),
        ScriptedFollowUpPolicy(),
        ScriptedAnswerEvaluator(),
    )
    varied = 0
    for order, draft in enumerate(drafts, start=1):
        question = Question.from_draft(draft, question_id=f"q{order}", order=order)
        assert question.script is not None
        for profile in (S, P, W):
            script = question.script.for_profile(profile)
            assert script is not None
            results = []
            for number, form in enumerate(script.forms):
                turns: list[TurnRecord] = []
                for index, scripted in enumerate(form.turns):
                    kind = TurnKind.MAIN if index == 0 else TurnKind.FOLLOW_UP
                    if index:  # 다음 꼬리질문은 이 변형의 대본 그대로
                        decided = await policy.decide(
                            _follow_up(submission, question, turns, profile)
                        )
                        assert decided is not None and decided.prompt == scripted.follow_up
                    said = await transcriber.transcribe(
                        TranscriptionRequest(
                            audio=None,  # type: ignore[arg-type]
                            glossary=glossary,
                            question=question,
                            turn_kind=kind,
                            turn_prompt=scripted.follow_up or question.prompt,
                            attempt_number=1,
                            turn_index=index,
                            profile=profile,
                            script_variant=number,
                        )
                    )
                    assert said == scripted.answer
                    turns.append(TurnRecord(kind=kind, prompt="", transcript=said))
                assessment = await evaluator.evaluate(
                    EvaluationContext(
                        submission=submission,
                        question=question,
                        turns=tuple(turns),
                        profile=profile,
                    )
                )
                text = " ".join(t.transcript for t in turns)
                assert assessment.summary == form.summary
                assert all(quote in text for quote in assessment.evidence_quotes)
                assert RuleBasedStyleDetector.assess_sync(text).score < 0.5  # 말투는 말하는 투
                results.append(assessment)
            original = results[0]
            for other in results[1:]:
                varied += 1
                assert other.verdict is original.verdict
                assert other.concepts_explained == original.concepts_explained
                assert other.concepts_missing == original.concepts_missing
                assert other.main_coverage == original.main_coverage
                assert other.follow_up_coverage == original.follow_up_coverage
            assert len({r.summary for r in results}) == len(results)
            assert len(results) >= 3  # 원형 + 말투 변형 2개 이상
    assert varied >= 20


def _follow_up(
    submission: Submission, question: Question, turns: list[TurnRecord], profile: DemoProfile
) -> FollowUpContext:
    return FollowUpContext(
        submission=submission,
        question=question,
        turns=tuple(turns),
        required=True,
        follow_up_number=len(turns),
        profile=profile,
    )


@pytest.mark.skipif(not NURSING_READY, reason="간호 시연 과제가 아직 없다")
def test_seeded_class_no_longer_shares_one_sentence_per_archetype() -> None:
    with make_client() as client:
        body = client.post("/api/demo/seed").json()
        nursing = [a for a in body["assignments"] if a["sample_id"] == "nursing-care"][-1]
        rows = [
            r
            for r in body["sessions"]
            if r["assignment_id"] == nursing["id"] and r["status"] == "completed"
        ]
        summaries: Counter[str] = Counter()
        for row in rows:
            report = client.get(f"/api/sessions/{row['id']}/report").json()
            item = next(i for i in report["items"] if i["goal_index"] == 1)
            if item["verdict"] == "not_explained" and not row["needs_check"]:
                summaries[item["summary"]] += 1
        # 기준 2 "설명 못함" 10명이 예전에는 한 문장을 같이 썼다
        assert sum(summaries.values()) == 10
        assert len(summaries) >= 3 and max(summaries.values()) <= 3
