"""ClaudeVoiceEditor 스텁 클라이언트 테스트 (Issue #18, 네트워크 없음)."""

from __future__ import annotations

from typing import Any

from app.domain.handover import HandoverSentence, Section, SentenceBasis
from app.infrastructure.ai.claude_handover import ClaudeVoiceEditor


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


def _sentence(sid: str = "s1", text: str = "원래 문장입니다.", section: Section = Section.PROCEDURE) -> HandoverSentence:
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

    try:
        await editor.rewrite(
            task_name="민원 처리",
            sentences=[_sentence()],
            answer_transcripts=["고쳐 주세요"],
            instruction="고쳐 주세요",
        )
        assert False, "예외가 발생해야 합니다"
    except RuntimeError:
        pass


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
