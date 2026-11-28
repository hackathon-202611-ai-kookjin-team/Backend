"""질문 읽어 주기(음성 합성): 보관·미리 만들기·실패해도 인터뷰는 계속. 가짜 합성기로만 검증한다.

넘겨줘 경로(`…/turns/{turn_id}/speech`)는 `test_handover_speech.py`에서 본다.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest

from app.application.errors import SpeechSynthesisError
from app.application.ports import SpeechClip
from app.application.use_cases.speech import QuestionSpeech
from app.infrastructure.ai.openai_tts import INSTRUCTIONS, OpenAISpeechSynthesizer
from app.infrastructure.ai.speech_text import for_speech, mp3_duration_ms
from app.infrastructure.persistence import InMemorySpeechStore
from app.infrastructure.usage_ledger import InMemoryUsageLedger


class FakeSynthesizer:
    voice_key = "fake/voice"

    def __init__(self, *, fail: bool = False, delay: float = 0.0) -> None:
        self.fail, self.delay = fail, delay
        self.texts: list[str] = []

    async def synthesize(self, text: str) -> SpeechClip:
        self.texts.append(text)
        await asyncio.sleep(self.delay)
        if self.fail:
            raise SpeechSynthesisError("음성 합성 실패: APITimeoutError")
        return SpeechClip(content=f"mp3:{text}".encode(), duration_ms=1000 + len(text))


async def test_without_a_synthesizer_there_is_no_speech() -> None:
    speech = QuestionSpeech(synthesizer=None, store=InMemorySpeechStore())
    assert not speech.available
    assert await speech.clip("어느 부서로 보내나요?") is None
    speech.warm(["어느 부서로 보내나요?"])  # 아무 일도 하지 않는다


async def test_failed_sentences_are_not_retried_right_away_and_successes_are_kept() -> None:
    store = InMemorySpeechStore()
    failing = FakeSynthesizer(fail=True)
    speech = QuestionSpeech(synthesizer=failing, store=store)
    assert await speech.clip("이관 기준은요?") is None  # 실패해도 예외 없이 None(글로 계속)
    assert await speech.clip("이관 기준은요?") is None
    assert failing.texts == ["이관 기준은요?"]  # 방금 실패한 문장은 잠깐 동안 다시 시도하지 않는다

    voice = FakeSynthesizer()
    speech = QuestionSpeech(synthesizer=voice, store=store)
    speech.warm(["누구에게 넘기나요?", " "])  # 뒤에서 미리 만든다(빈 문장은 건너뛴다)
    for _ in range(100):
        if voice.texts:
            break
        await asyncio.sleep(0.005)
    clip = await speech.clip("누구에게 넘기나요?")
    assert clip is not None and clip.content == "mp3:누구에게 넘기나요?".encode()
    assert voice.texts == ["누구에게 넘기나요?"]  # 보관된 소리를 다시 쓴다


async def test_concurrent_requests_for_one_sentence_make_it_once() -> None:
    voice = FakeSynthesizer(delay=0.02)
    speech = QuestionSpeech(synthesizer=voice, store=InMemorySpeechStore())
    clips = await asyncio.gather(
        *(speech.clip("표시한 표에서  근거는 무엇인가요?") for _ in range(5))
    )
    assert len({c.content for c in clips if c}) == 1 and len(voice.texts) == 1
    assert (
        speech.key("a  b") == speech.key("a b") != speech.key("a c")
    )  # 공백만 다른 문장은 같은 소리
    assert await speech.clip("   ") is None


def test_speech_text_changes_only_how_symbols_are_read() -> None:
    assert (
        for_speech("xy와 y²를 미분할 때 dy/dx가 붙은 이유")
        == "xy와 y 제곱을 미분할 때 dy dx가 붙은 이유"
    )
    assert (
        for_speech("count_words가 normalize를 거치게 한 이유")
        == "count words가 normalize를 거치게 한 이유"
    )
    assert for_speech("정상 범위 36.5~37.5℃") == "정상 범위 36.5에서 37.5℃"
    plain = "표시한 표에서 체온 38.4℃와 SpO2 91%를 근거로 삼은 이유는 무엇인가요?"
    assert for_speech(plain) == plain  # 손댈 것이 없으면 그대로
    assert for_speech("and/or 조건") == "and/or 조건"


def test_mp3_duration_is_measured_from_frame_headers() -> None:
    frame = b"\xff\xfb\x90\x00" + b"\x00" * 413  # MPEG1 L3 128kbps 44.1kHz: 417바이트, 1152표본
    assert mp3_duration_ms(frame * 100) == round(100 * 1152 / 44100 * 1000)
    tagged = b"ID3\x04\x00\x00\x00\x00\x00\x0a" + b"\x00" * 10 + frame * 10
    assert mp3_duration_ms(tagged) == round(10 * 1152 / 44100 * 1000)
    low = b"\xff\xf3\x64\xc4" + b"\x00" * 140  # MPEG2 L3 48kbps 24kHz: 144바이트, 576표본
    assert mp3_duration_ms(low * 50) == round(50 * 576 / 24000 * 1000)
    assert mp3_duration_ms(b"not an mp3") is None


class FakeOpenAISpeech:
    def __init__(self, content: bytes = b"", error: Exception | None = None) -> None:
        self.content, self.error = content, error
        self.calls: list[dict[str, Any]] = []
        self.options: dict[str, Any] = {}
        self.audio = SimpleNamespace(speech=self)

    def with_options(self, **options: Any) -> FakeOpenAISpeech:
        self.options = options
        return self

    async def create(self, **params: Any) -> Any:
        self.calls.append(params)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(content=self.content)


async def test_openai_adapter_reads_the_sentence_as_is_and_logs_usage() -> None:
    mp3 = (b"\xff\xfb\x90\x00" + b"\x00" * 413) * 100
    sdk = FakeOpenAISpeech(mp3)
    ledger = InMemoryUsageLedger()
    tts = OpenAISpeechSynthesizer(sdk, ledger=ledger, timeout_sec=10)  # type: ignore[arg-type]
    clip = await tts.synthesize("이 줄에서 dy/dx가 붙은 이유를 설명해 주세요.")
    sent = sdk.calls[0]
    assert (
        sent["input"] == "이 줄에서 dy dx가 붙은 이유를 설명해 주세요."
    )  # 낱말은 그대로, 읽는 법만
    assert sent["voice"] == "marin" and sent["response_format"] == "mp3"
    assert sent["instructions"] == INSTRUCTIONS and sdk.options == {"timeout": 10, "max_retries": 0}
    assert clip.content == mp3 and clip.content_type == "audio/mpeg" and clip.duration_ms == 2612
    (entry,) = ledger.entries()
    assert (
        entry.provider == "openai" and entry.purpose == "음성 합성" and entry.audio_seconds == 2.612
    )
    assert entry.cost_usd == pytest.approx(2.612 / 60 * 0.015)
    old = FakeOpenAISpeech(mp3)
    await OpenAISpeechSynthesizer(old, model="tts-1", voice="nova").synthesize("안녕하세요")  # type: ignore[arg-type]
    assert "instructions" not in old.calls[0]  # tts-1은 말투 지시를 받지 않는다
    assert "tts-1/nova" in OpenAISpeechSynthesizer(old, model="tts-1", voice="nova").voice_key  # type: ignore[arg-type]
    down = FakeOpenAISpeech(error=openai.APITimeoutError(httpx.Request("POST", "https://x/y")))
    failing = OpenAISpeechSynthesizer(down, ledger=ledger)  # type: ignore[arg-type]
    with pytest.raises(SpeechSynthesisError, match="APITimeoutError"):
        await failing.synthesize("안녕하세요")
    assert ledger.entries()[-1].ok is False and ledger.entries()[-1].cost_usd == 0
