"""ClaudeVoiceEditor 스텁 클라이언트 테스트 (Issue #18, 네트워크 없음)."""

from __future__ import annotations

from typing import Any

import pytest

from app.domain.grounding import voice_edit_problems
from app.domain.handover import HandoverSentence, Section, SentenceBasis
from app.infrastructure.ai.claude_handover import ClaudeVoiceEditor
from app.infrastructure.ai.handover_fallback import (
    FallbackVoiceEditor,
    ScriptedVoiceEditor,
    _simple_substitute,
)


class StubClaude:
    def __init__(self, *responses: dict[str, Any] | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete_json(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _sentence(
    sid: str = "s1", text: str = "원래 문장입니다.", section: Section = Section.PROCEDURE
) -> HandoverSentence:
    return HandoverSentence(
        id=sid,
        task_id="t1",
        section=section,
        text=text,
        basis=[SentenceBasis(answer_id="a1", question_id="q1", turn_id="t1-t1", quote="원래")],
    )


async def test_rewrite_returns_drafts() -> None:
    stub = StubClaude({"after": [{"section": "procedure", "text": "고친 문장입니다."}]})
    editor = ClaudeVoiceEditor(stub, model="m")  # type: ignore[arg-type]

    result = await editor.rewrite(
        task_name="민원 처리",
        sentences=[_sentence()],
        answer_transcripts=["절차를 명확히 해주세요"],
        instruction="절차를 명확히 해주세요",
    )

    assert result is not None
    assert len(result) == 1
    assert result[0].text == "고친 문장입니다."
    assert result[0].section == "procedure"


async def test_rewrite_raises_on_exception() -> None:
    """ClaudeVoiceEditor는 예외를 그대로 올린다. FallbackVoiceEditor가 감싼다."""
    stub = StubClaude(RuntimeError("API 오류"))
    editor = ClaudeVoiceEditor(stub, model="m")  # type: ignore[arg-type]

    with pytest.raises(RuntimeError):
        await editor.rewrite(
            task_name="민원 처리",
            sentences=[_sentence()],
            answer_transcripts=["고쳐 주세요"],
            instruction="고쳐 주세요",
        )


async def test_rewrite_falls_back_on_invalid_section() -> None:
    """AI가 잘못된 section 값을 돌려줘도 첫 번째 문장의 section으로 대체한다."""
    stub = StubClaude({"after": [{"section": "invalid_section", "text": "고침"}]})
    editor = ClaudeVoiceEditor(stub, model="m")  # type: ignore[arg-type]

    result = await editor.rewrite(
        task_name="민원 처리",
        sentences=[_sentence(section=Section.EXCEPTIONS)],
        answer_transcripts=["고쳐 주세요"],
        instruction="고쳐 주세요",
    )

    assert result is not None
    assert result[0].section == Section.EXCEPTIONS.value


async def test_rewrite_empty_after_returns_none() -> None:
    """AI가 after를 빈 배열로 돌려주면 None을 돌려준다."""
    stub = StubClaude({"after": []})
    editor = ClaudeVoiceEditor(stub, model="m")  # type: ignore[arg-type]

    result = await editor.rewrite(
        task_name="민원 처리",
        sentences=[_sentence()],
        answer_transcripts=["고쳐 주세요"],
        instruction="고쳐 주세요",
    )

    assert result is None


async def test_rewrite_uses_model_param() -> None:
    stub = StubClaude({"after": [{"section": "procedure", "text": "고침"}]})
    editor = ClaudeVoiceEditor(stub, model="claude-haiku-5-5")  # type: ignore[arg-type]

    await editor.rewrite(
        task_name="민원 처리",
        sentences=[_sentence()],
        answer_transcripts=[],
        instruction="고쳐 주세요",
    )

    assert stub.calls[0]["model"] == "claude-haiku-5-5"


async def test_fallback_voice_editor_grounding_fail_falls_back_to_scripted() -> None:
    """문서에 없는 숫자가 든 AI 결과 → 근거 검사 실패 → 다시 시도 → ScriptedVoiceEditor 대역.

    AI가 두 번 모두 근거 없는 숫자 42를 포함하면: Claude를 2번 호출하고, 최종 결과에 42가 없어야 한다.
    """
    bad_result = {"after": [{"section": "procedure", "text": "소관부서 42번으로 이관한다."}]}
    stub = StubClaude(bad_result, bad_result)
    claude_editor = ClaudeVoiceEditor(stub, model="m")  # type: ignore[arg-type]
    fallback = FallbackVoiceEditor(
        claude_editor,
        ScriptedVoiceEditor(),
        timeout_sec=10.0,
        validate=voice_edit_problems,
    )

    sentence = _sentence(text="소관부서로 이관한다.")
    instruction = "소관이 아니라 관할로 바꿔"
    result = await fallback.rewrite(
        task_name="민원 처리",
        sentences=[sentence],
        answer_transcripts=[instruction],
        instruction=instruction,
    )

    # Claude는 2번 호출됐어야 한다(1번 실패 → 재시도 → 또 실패 → ScriptedVoiceEditor)
    assert len(stub.calls) == 2

    # 최종 결과에 AI의 근거 없는 숫자 "42"가 없어야 한다
    if result is not None:
        for draft in result:
            assert "42" not in draft.text, "AI의 근거 없는 숫자가 최종 결과에 포함되면 안 된다"


SUBST_TEXT = (
    "소관이 애매한 민원은 공문부터 보내지 말고 상대 부서 건설과 담당자에게 먼저 전화로 묻는다."
)


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        ("소관이 아니라 관할로 바꿔 줘", SUBST_TEXT.replace("소관", "관할", 1)),
        ("소관 아니라 관할로", SUBST_TEXT.replace("소관", "관할", 1)),
        ("건설과가 아니라 도로관리팀이야", SUBST_TEXT.replace("건설과", "도로관리팀", 1)),
        ("공문 말고 협조문", SUBST_TEXT.replace("공문", "협조문", 1)),
        ("공문을 협조문으로 바꿔 줘", SUBST_TEXT.replace("공문", "협조문", 1)),
        (
            "건설과가 아니라 도로관리팀이고, 두 문장을 하나로 합쳐 줘",
            SUBST_TEXT.replace("건설과", "도로관리팀", 1),
        ),
        ("좀 더 짧게 정리해 줘", None),
    ],
)
def test_simple_substitute_only_swaps_the_word(instruction: str, expected: str | None) -> None:
    """대본 치환은 A 낱말만 B 낱말로 바꾸고, 말의 나머지("바꿔 줘" 등)를 문장에 넣지 않는다."""
    assert _simple_substitute(SUBST_TEXT, instruction) == expected


async def test_scripted_editor_ignores_basis_transcripts() -> None:
    """근거 답 글은 치환 패턴에 섞지 않는다(섞으면 B가 답 글까지 넘어간다)."""
    editor = ScriptedVoiceEditor()
    sentence = _sentence(text=SUBST_TEXT)
    result = await editor.rewrite(
        task_name="업무",
        sentences=[sentence],
        answer_transcripts=["소관이 애매하면 공문 말고 전화부터 해요. 건설과 담당자가 잘 받아요."],
        instruction="소관이 아니라 관할로 바꿔 줘",
    )
    assert result is not None
    assert result[0].text == SUBST_TEXT.replace("소관", "관할", 1)


@pytest.mark.parametrize(
    ("text", "instruction", "expected"),
    [
        ("소관이 애매한 민원", "소관이 아니라 테스트과로 바꿔 줘", "테스트과가 애매한 민원"),
        ("공문을 먼저 보낸다.", "공문 말고 전화", "전화를 먼저 보낸다."),
        ("세무과와 협의한다.", "세무과가 아니라 징수팀이야", "징수팀과 협의한다."),
        ("건설과로 이관한다.", "건설과가 아니라 도로관리팀이야", "도로관리팀으로 이관한다."),
        ("건설과로 이관한다.", "건설과가 아니라 교통과야", "교통과로 이관한다."),
        ("민원이다.", "민원 말고 진정", "진정이다."),
    ],
)
def test_simple_substitute_fixes_particle(text: str, instruction: str, expected: str) -> None:
    """바꾼 낱말 뒤 조사(이/가·을/를·은/는·과/와·으로/로)를 새 낱말에 맞춘다. '~이다'는 건드리지 않는다."""
    assert _simple_substitute(text, instruction) == expected
