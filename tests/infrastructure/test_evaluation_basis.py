"""평가가 대조하고 버리던 "물은 구절"을 남긴다(#27). 대조 로직·판정은 그대로다."""

from __future__ import annotations

from dataclasses import replace

from app.domain.assessment import QuestionAssessment, Verdict
from app.infrastructure.ai.claude_evaluator import kept_asked
from app.infrastructure.file_stores import named_dumps, named_loads
from tests.infrastructure.test_evaluation_scope import (
    ASKED,
    OFF_QUESTION,
    context,
    evaluate,
    response,
)


async def test_missing_concepts_keep_the_question_phrase_that_asked_them() -> None:
    data = response(
        concepts_missing=[
            {"concept": OFF_QUESTION, "asked_quote": "단어표를 미리 모아 두는 이유"},
            {"concept": ASKED, "asked_quote": " 이후 퀴즈에서 어떻게 쓰이는지 "},
        ]
    )
    result, _ = await evaluate(data)
    assert result.concepts_missing == (ASKED,)  # 대조·판정은 그대로
    assert result.missing_asked == ((ASKED, "이후 퀴즈에서 어떻게 쓰이는지"),)


async def test_rule_based_fallback_has_no_asked_phrases() -> None:
    result, _ = await evaluate({"verdict": "모름"})  # 판정 값이 틀려 규칙 기반으로 대신한다
    assert result.missing_asked == ()


def test_only_concepts_that_survived_the_post_check_keep_their_phrase() -> None:
    asked = (("가", "이후 퀴즈에서"), ("나", "어떻게 쓰이는지"))
    assert kept_asked(context(), asked, ("나",)) == (("나", "어떻게 쓰이는지"),)
    assert kept_asked(context(), asked, ()) == ()


def test_assessment_saved_before_the_field_reads_with_no_phrases() -> None:
    saved = QuestionAssessment(
        verdict=Verdict.PARTIAL,
        summary="s",
        evidence_quotes=(),
        concepts_explained=(),
        concepts_missing=("가",),
        main_coverage=0.5,
        follow_up_coverage=None,
        missing_asked=(("가", "구절"),),
    )
    data = named_dumps(saved)
    # 예전 파일에는 missing_asked 칸이 없다 → 필드 이름을 모르는 이름으로 바꿔 적는다
    old = data.replace(b"missing_asked", b"missing_xxxxx")
    assert old != data
    loaded = named_loads(old)
    assert loaded == replace(saved, missing_asked=())
