"""사용량 장부: Claude 응답의 usage 기록, 단가 계산, JSONL 왕복, 터미널 보고서. API로는 내보내지 않는다."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.domain.usage import UsageEntry, UsageSummary, price_for
from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient
from app.infrastructure.usage_ledger import InMemoryUsageLedger, JsonlUsageLedger
from tests.api.client import make_client
from tools.usage_report import report

AT = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)


def _entry(**kw: Any) -> UsageEntry:
    base: dict[str, Any] = {
        "at": AT, "model": "claude-opus-5-5", "purpose": "질문 생성#1",
        "input_tokens": 1_000_000, "output_tokens": 100_000,
    }  # fmt: skip
    base.update(kw)
    return UsageEntry(**base)


def test_prices_follow_the_model_table() -> None:
    # Opus 5.5: 입력 $4 + 출력 0.1M × $20 = $6
    assert _entry().cost_usd == pytest.approx(6.0)
    cached = _entry(
        input_tokens=0,
        output_tokens=0,
        cache_read_input_tokens=1_000_000,
        cache_creation_input_tokens=1_000_000,
    )
    assert cached.cost_usd == pytest.approx(0.20 + 4.0 * 1.25)
    assert price_for("claude-sonnet-5-5").input == 2.0
    assert price_for("claude-haiku-5-5").output == 0.50


def test_summary_groups_retries_and_subtracts_from_the_start_balance() -> None:
    entries = [
        _entry(),
        _entry(purpose="질문 생성#2"),
        _entry(purpose="꼬리질문", model="claude-haiku-5-5"),
    ]
    summary = UsageSummary.of(entries, credit_start_usd=200)
    assert summary.calls == 3
    groups = {t.purpose: t.calls for t in summary.by_purpose}
    assert groups == {"질문 생성": 2, "꼬리질문": 1}
    assert summary.estimated_remaining_usd == pytest.approx(200 - summary.estimated_spend_usd)


def test_jsonl_ledger_round_trips_and_skips_broken_lines(tmp_path: Path) -> None:
    ledger = JsonlUsageLedger(tmp_path / "u" / "ledger.jsonl")
    ledger.record(_entry())
    with ledger.path.open("a", encoding="utf-8") as fh:
        fh.write("{broken\n")
    ledger.record(_entry(purpose="답변 평가", ok=False))
    entries = ledger.entries()
    assert [e.purpose for e in entries] == ["질문 생성#1", "답변 평가"]
    assert entries[1].ok is False and entries[0].at == AT


class _FakeMessages:
    def __init__(self, response: Any) -> None:
        self.response = response

    async def create(self, **_: Any) -> Any:
        return self.response


class _FakeAnthropic:
    def __init__(self, response: Any) -> None:
        self.messages = _FakeMessages(response)
        self.beta = SimpleNamespace(messages=_FakeMessages(response))

    def with_options(self, **_: Any) -> _FakeAnthropic:
        return self


def _response(stop: str, text: str = '{"a": 1}') -> Any:
    return SimpleNamespace(
        model="claude-opus-5-5",
        stop_reason=stop,
        content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(
            input_tokens=1200,
            output_tokens=300,
            cache_creation_input_tokens=None,
            cache_read_input_tokens=50,
        ),
    )


async def test_client_records_usage_even_for_unusable_responses() -> None:
    ledger = InMemoryUsageLedger()
    ok = ClaudeJsonClient(_FakeAnthropic(_response("end_turn")), ledger=ledger)  # type: ignore[arg-type]
    data = await ok.complete_json(
        model="claude-opus-5-5", system="s", user="u", schema={}, max_tokens=10,
        effort="low", purpose="꼬리질문",
    )  # fmt: skip
    assert data == {"a": 1}
    cut = ClaudeJsonClient(_FakeAnthropic(_response("max_tokens")), ledger=ledger)  # type: ignore[arg-type]
    with pytest.raises(ClaudeCallError):
        await cut.complete_json(
            model="claude-opus-5-5", system="s", user="u", schema={}, max_tokens=10,
            effort="low", purpose="답변 평가",
        )  # fmt: skip
    first, second = ledger.entries()
    assert (first.input_tokens, first.output_tokens, first.cache_read_input_tokens) == (
        1200,
        300,
        50,
    )
    assert first.ok and not second.ok and second.purpose == "답변 평가"


def test_summary_counts_speech_separately_from_anthropic(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = JsonlUsageLedger(path)
    ledger.record(_entry())
    ledger.record(
        UsageEntry(at=AT, model="gpt-transcribe", purpose="음성 인식", input_tokens=0,
                   output_tokens=0, provider="openai", audio_seconds=120.0)
    )  # fmt: skip
    ledger.record(
        UsageEntry(at=AT, model="gpt-4o-mini-tts", purpose="음성 합성", input_tokens=0,
                   output_tokens=0, provider="openai", audio_seconds=60.0, characters=300)
    )  # fmt: skip
    again = ledger.entries()
    assert [e.provider for e in again] == ["anthropic", "openai", "openai"]  # 왕복해도 남는다
    summary = UsageSummary.of(again, credit_start_usd=50.0)
    assert summary.calls == 1 and summary.estimated_spend_usd == pytest.approx(6.0)  # Anthropic만
    assert summary.estimated_remaining_usd == pytest.approx(44.0)
    assert summary.speech_totals.calls == 2 and summary.speech_totals.audio_seconds == 180.0
    assert summary.speech_totals.cost_usd == pytest.approx(2 * 0.0045 + 0.015, abs=1e-4)
    assert {p.purpose for p in summary.speech_by_purpose} == {"음성 인식", "음성 합성"}


def test_usage_is_not_exposed_over_the_api(tmp_path: Path) -> None:
    """AI 사용량(호출 수·비용·남은 금액)은 밖에 보이지 않는다: 경로가 없고, 다른 응답에도 실리지 않는다."""
    path = tmp_path / "ledger.jsonl"
    JsonlUsageLedger(path).record(_entry())
    with make_client(usage_ledger_path=str(path)) as client:
        hidden = client.get("/api/usage")
        assert hidden.status_code == 404 and hidden.json()["code"] == "NOT_FOUND"
        health = client.get("/api/health").text
        seeded = client.post("/api/demo/handover-seed").text
        assert not any(w in health + seeded for w in ("cost_usd", "spend", "credit", "estimated_"))


def test_usage_report_cli_prints_totals_from_the_ledger(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    ledger = JsonlUsageLedger(path)
    ledger.record(_entry())
    ledger.record(
        UsageEntry(at=AT, model="gpt-transcribe", purpose="음성 인식", input_tokens=0,
                   output_tokens=0, provider="openai", audio_seconds=120.0)
    )  # fmt: skip
    text = report(path, credit_start_usd=200.0)
    assert "Anthropic: 1회" in text and "$6.0000" in text and "질문 생성" in text
    assert "OpenAI 음성: 1회" in text and "음성 인식" in text and "120초" in text
