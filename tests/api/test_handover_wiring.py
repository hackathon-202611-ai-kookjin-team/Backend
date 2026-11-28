"""넘겨줘 조립: Anthropic 키가 없으면 대본 대역만, 있으면 실제 Claude + 대역 전환 감싸기(호출은 하지 않는다)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.application.handover_ports import HandoverAi
from app.application.use_cases.handover import HandoverService
from app.config import Settings
from app.container import build_handover
from app.domain.grounding import handover_follow_up_problems, handover_sentence_problems
from app.infrastructure.ai.handover_fallback import (
    FallbackHandoverSummarizer,
    FallbackInterviewFollowUp,
    FallbackQuestionWriter,
    FallbackSuccessorAnswerer,
    FallbackTaskExtractor,
)
from app.infrastructure.ai.scripted_handover import (
    ScriptedHandoverSummarizer,
    ScriptedInterviewFollowUp,
    ScriptedQuestionWriter,
    ScriptedSuccessorAnswerer,
    ScriptedTaskExtractor,
)
from app.main import create_app
from tests.handover_fixture import HandoverClock, write_demo


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "ai_mode": "live",
        "anthropic_api_key": None,
        "openai_api_key": None,
        "tts_enabled": False,
        "usage_ledger_path": "",
        "store": "memory",
        "log_level": "WARNING",
    }
    return Settings(**(base | overrides))


def _ai(service: HandoverService) -> HandoverAi:
    ai = service._ai
    assert isinstance(ai, HandoverAi)
    return ai


def test_without_key_handover_is_scripted(tmp_path: Path) -> None:
    for settings in (None, _settings(), _settings(ai_mode="fake", anthropic_api_key="k")):
        ai = _ai(build_handover(HandoverClock(), write_demo(tmp_path / "demo"), settings=settings))
        assert isinstance(ai.tasks, ScriptedTaskExtractor)
        assert isinstance(ai.questions, ScriptedQuestionWriter)
        assert isinstance(ai.follow_up, ScriptedInterviewFollowUp)
        assert isinstance(ai.summarizer, ScriptedHandoverSummarizer)


def test_with_key_handover_is_live_with_scripted_fallback(tmp_path: Path) -> None:
    settings = _settings(anthropic_api_key="test-key", handover_summary_timeout_sec=9)
    ai = _ai(build_handover(HandoverClock(), write_demo(tmp_path / "demo"), settings=settings))
    assert isinstance(ai.tasks, FallbackTaskExtractor)
    assert isinstance(ai.questions, FallbackQuestionWriter)
    assert isinstance(ai.follow_up, FallbackInterviewFollowUp)
    assert isinstance(ai.summarizer, FallbackHandoverSummarizer)
    assert isinstance(ai.successor, FallbackSuccessorAnswerer)
    assert isinstance(ai.successor._fallback, ScriptedSuccessorAnswerer)
    assert isinstance(ai.summarizer._fallback, ScriptedHandoverSummarizer)
    assert ai.summarizer._timeout == 9
    assert ai.follow_up._validate is handover_follow_up_problems  # 근거 검사가 연결됨
    assert ai.summarizer._validate is handover_sentence_problems  # 근거 검사가 연결됨


def test_health_shows_handover_ai() -> None:
    with TestClient(create_app(_settings())) as client:
        assert client.get("/api/health").json()["ai"]["handover"] == "fake"
    with TestClient(create_app(_settings(anthropic_api_key="test-key"))) as client:
        assert client.get("/api/health").json()["ai"]["handover"] == "live"
        handover = client.app.state.container.handover  # type: ignore[attr-defined]
        assert isinstance(_ai(handover).tasks, FallbackTaskExtractor)
