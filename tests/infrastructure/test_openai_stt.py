"""OpenAI 음성 인식 어댑터: 지어내지 않게 보내고(모델별 인자), 받은 글을 한 번 더 보고, 장부에 남긴다.
네트워크 없이 대역 클라이언트로만 검증한다(실측 결과는 어댑터 머리말에 적었다)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from app.application.errors import TranscriptionError
from app.application.ports import AudioClip, TranscriptionRequest
from app.domain.answer import TurnKind
from app.domain.glossary import Glossary
from app.domain.usage import UsageSummary
from app.infrastructure.ai.openai_stt import OpenAISpeechTranscriber, keywords, plausible
from app.infrastructure.usage_ledger import InMemoryUsageLedger
from tests.conftest import make_session

CLIP = AudioClip(content=b"\x1aE\xdf\xa3", filename="a.webm", content_type="audio/webm")
GLOSSARY = Glossary(terms=("SpO2", "객담", "수포음", "a<b", "x"))


class FakeOpenAI:
    def __init__(
        self, text: str = "", *, usage: Any = None, error: Exception | None = None
    ) -> None:
        self.text, self.usage, self.error = text, usage, error
        self.calls: list[dict[str, Any]] = []
        self.options: dict[str, Any] = {}
        self.audio = SimpleNamespace(transcriptions=self)

    def with_options(self, **options: Any) -> FakeOpenAI:
        self.options = options
        return self

    async def create(self, **params: Any) -> Any:
        self.calls.append(params)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(text=self.text, usage=self.usage)


def request(duration: float | None = 12.0) -> TranscriptionRequest:
    question = make_session().questions[0].question
    return TranscriptionRequest(
        audio=CLIP,
        glossary=GLOSSARY,
        question=question,
        turn_kind=TurnKind.MAIN,
        turn_prompt=question.prompt,
        attempt_number=1,
        duration_sec=duration,
    )


async def test_recommended_model_gets_language_and_keywords_but_no_free_text_prompt() -> None:
    sdk = FakeOpenAI("객담 때문에 기도 청결을 먼저 봤어요.", usage=SimpleNamespace(seconds=12.0))
    ledger = InMemoryUsageLedger()
    stt = OpenAISpeechTranscriber(sdk, model="gpt-transcribe", ledger=ledger, timeout_sec=8)  # type: ignore[arg-type]
    assert await stt.transcribe(request()) == "객담 때문에 기도 청결을 먼저 봤어요."
    sent = sdk.calls[0]
    assert sent["languages"] == ["ko"] and sent["keywords"] == ["SpO2", "객담", "수포음"]
    assert "prompt" not in sent and "language" not in sent
    assert sdk.options == {"timeout": 8, "max_retries": 0}  # 학생이 기다린다: 짧게, 재시도 없이
    (entry,) = ledger.entries()
    assert entry.provider == "openai" and entry.purpose == "음성 인식" and entry.ok
    assert entry.audio_seconds == 12.0 and entry.cost_usd == pytest.approx(12 / 60 * 0.0045)
    summary = UsageSummary.of(ledger.entries(), credit_start_usd=200)
    assert (
        summary.calls == 0 and summary.estimated_spend_usd == 0
    )  # Anthropic 쪽 합계에는 섞지 않는다
    assert summary.speech_totals.calls == 1 and summary.speech_totals.audio_seconds == 12.0


async def test_older_models_never_get_the_glossary_as_a_prompt() -> None:
    """gpt-4o-transcribe는 용어집을 prompt로 받으면 침묵에서 그 용어로 답을 지어낸다(실측)."""
    sdk = FakeOpenAI("객담 때문이에요.")
    stt = OpenAISpeechTranscriber(sdk, model="gpt-4o-transcribe")  # type: ignore[arg-type]
    await stt.transcribe(request())
    assert sdk.calls[0]["language"] == "ko"
    assert not {"prompt", "keywords", "languages"} & set(sdk.calls[0])


@pytest.mark.parametrize(
    ("text", "duration", "kept"),
    [
        ("객담 때문에 기도 청결을 먼저 봤어요.", 12.0, True),
        ("Hallo.", 6.0, False),  # 침묵·소음에서 나오는 엉뚱한 외국어
        ("Гретхен", 6.0, False),
        (
            "대상자는 입원 7일째로 체온과 호흡수를 보이며 " * 12,
            6.0,
            False,
        ),  # 6초에 300자: 지어낸 글
        (
            "대상자는 입원 7일째로 체온과 호흡수를 보이며 " * 12,
            80.0,
            True,
        ),  # 80초면 말할 수 있는 양
        ("네, 맞아요.", 1.0, True),  # 짧은 답은 길이로 의심하지 않는다
        ("", 6.0, True),
    ],
)
def test_implausible_transcripts_are_dropped(text: str, duration: float, kept: bool) -> None:
    assert plausible(text, duration) is kept


async def test_a_fabricated_transcript_becomes_empty_so_the_student_records_again() -> None:
    sdk = FakeOpenAI("Hallo.")
    stt = OpenAISpeechTranscriber(sdk, model="gpt-4o-transcribe")  # type: ignore[arg-type]
    assert await stt.transcribe(request(6.0)) == ""


async def test_failure_is_a_transcription_error_and_is_logged_in_the_ledger() -> None:
    timeout = openai.APITimeoutError(httpx.Request("POST", "https://api.openai.com/v1/audio"))
    sdk = FakeOpenAI(error=timeout)
    ledger = InMemoryUsageLedger()
    stt = OpenAISpeechTranscriber(sdk, ledger=ledger)  # type: ignore[arg-type]
    with pytest.raises(TranscriptionError, match="APITimeoutError"):
        await stt.transcribe(request())
    (entry,) = ledger.entries()
    assert not entry.ok and entry.error == "APITimeoutError" and entry.cost_usd == 0


def test_keywords_skip_what_the_api_rejects() -> None:
    assert keywords(GLOSSARY) == ["SpO2", "객담", "수포음"]
    assert len(keywords(Glossary(terms=tuple(f"용어{n}" for n in range(200))))) == 60
