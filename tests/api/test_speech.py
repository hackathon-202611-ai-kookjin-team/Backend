"""질문 읽어 주기(음성 합성): 주소·보관·보이는 규칙·실패해도 시험은 계속. 가짜 합성기로만 검증한다."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from fastapi.testclient import TestClient

from app.application.errors import SpeechSynthesisError
from app.application.ports import SpeechClip
from app.application.use_cases.speech import FIXED_LINES, QuestionSpeech
from app.infrastructure.ai.openai_tts import INSTRUCTIONS, OpenAISpeechSynthesizer
from app.infrastructure.ai.speech_text import for_speech, mp3_duration_ms
from app.infrastructure.persistence import InMemorySessionRepository, InMemorySpeechStore
from app.infrastructure.usage_ledger import InMemoryUsageLedger
from tests.api.test_flow import answer, make_client, start
from tests.api.test_professor_control import create, upload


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


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def with_voice(client: TestClient, **kw: Any) -> FakeSynthesizer:
    synthesizer = FakeSynthesizer(**kw)
    client.app.state.container.speech._synthesizer = synthesizer  # type: ignore[attr-defined]
    return synthesizer


def settle(synthesizer: FakeSynthesizer, count: int) -> None:
    for _ in range(200):
        if len(synthesizer.texts) >= count:
            return
        time.sleep(0.005)
    raise AssertionError(f"미리 만들기가 {count}개에 이르지 않았다: {synthesizer.texts}")


def test_without_a_synthesizer_there_is_no_speech_and_nothing_breaks(client: TestClient) -> None:
    assert client.get("/api/health").json()["ai"]["speech"] == "off"
    session = start(client, mode="demo")
    q = session["questions"][0]
    assert q["speech_url"] is None and q["turns"][0]["speech_url"] is None
    r = client.get(f"/api/sessions/{session['id']}/questions/{q['id']}/speech")
    assert r.status_code == 404 and r.json()["code"] == "SPEECH_NOT_AVAILABLE"
    lines = client.get("/api/speech/lines").json()
    assert [x["id"] for x in lines] == list(FIXED_LINES) and all(
        x["speech_url"] is None for x in lines
    )
    done = answer(
        client, session["id"], q["id"], q["turns"][0]["id"], text="단어를 정규화해서 세요."
    )
    assert done.status_code == 200 and done.json()["next_turn"]["speech_url"] is None


def test_question_speech_is_served_cached_and_prewarmed(client: TestClient) -> None:
    voice = with_voice(client)
    session = start(client, mode="demo")
    q = session["questions"][0]
    url = q["speech_url"]
    assert url == q["turns"][0]["speech_url"]
    assert url.startswith(
        f"/api/sessions/{session['id']}/questions/{q['id']}/turns/{q['id']}-t1/speech?v="
    )
    settle(voice, 3)  # 세 질문을 뒤에서 미리 만든다
    made = len(voice.texts)
    r = client.get(url)
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
    assert r.content == f"mp3:{q['prompt']}".encode()  # 읽는 말은 질문 문장 그대로
    assert int(r.headers["x-speech-duration-ms"]) == 1000 + len(q["prompt"])
    again = client.get(
        f"/api/sessions/{session['id']}/questions/{q['id']}/speech"
    )  # 질문 단위 주소
    assert again.content == r.content and len(voice.texts) == made  # 다시 만들지 않는다
    refreshed = client.get(f"/api/sessions/{session['id']}").json()["questions"][0]
    assert refreshed["speech_duration_ms"] == 1000 + len(q["prompt"])  # 만든 뒤에는 길이를 안다
    other = start(client, mode="demo", student_name="같은 과제를 낸 학생")
    time.sleep(0.05)
    assert len(voice.texts) == made  # 같은 문장은 학생이 달라도 한 번만
    assert client.get(other["questions"][0]["speech_url"]).content == r.content


def test_follow_up_speech_is_available_as_soon_as_the_follow_up_exists(client: TestClient) -> None:
    voice = with_voice(client)
    session = start(client, mode="demo")
    q = session["questions"][0]
    r = answer(client, session["id"], q["id"], q["turns"][0]["id"], text="단어를 정규화해서 세요.")
    follow = r.json()["next_turn"]
    assert follow["speech_url"] and follow["id"] in follow["speech_url"]
    audio = client.get(follow["speech_url"])
    assert audio.status_code == 200 and audio.content == f"mp3:{follow['prompt']}".encode()
    assert voice.texts.count(follow["prompt"]) == 1  # 미리 만들기와 요청이 겹쳐도 한 번만
    missing = client.get(f"/api/sessions/{session['id']}/questions/{q['id']}/turns/nope/speech")
    assert missing.status_code == 404 and missing.json()["code"] == "TURN_NOT_FOUND"


def test_students_cannot_hear_what_they_cannot_see_yet(client: TestClient) -> None:
    with_voice(client)
    session = start(client, mode="demo")
    first, second = session["questions"][:2]
    ahead = client.get(second["speech_url"])
    assert (
        ahead.status_code == 404 and ahead.json()["code"] == "SPEECH_NOT_AVAILABLE"
    )  # 아직 차례가 아니다
    turn = first["turns"][0]["id"]
    while turn:
        r = answer(client, session["id"], first["id"], turn, text="단어를 정규화해서 세요.")
        turn = (r.json()["next_turn"] or {}).get("id")
    assert client.get(second["speech_url"]).status_code == 200  # 앞 질문을 끝내면 들을 수 있다
    review = create(client, review_mode="review")
    waiting = upload(client, review["id"], "검수 대기 학생")
    assert waiting["status"] == "awaiting_review" and waiting["questions"] == []
    queue = client.get(f"/api/assignments/{review['id']}/review").json()
    item = queue["groups"][0]["items"][0]
    hidden = client.get(f"/api/sessions/{waiting['id']}/questions/{item['question_id']}/speech")
    assert hidden.status_code == 404  # 검수 대기 중에는 아무것도 들려주지 않는다
    client.post(f"/api/assignments/{review['id']}/review/approve")
    opened = client.get(f"/api/sessions/{waiting['id']}").json()
    assert client.get(opened["questions"][0]["speech_url"]).status_code == 200


def test_synthesis_failure_never_blocks_the_exam(client: TestClient) -> None:
    voice = with_voice(client, fail=True)
    session = start(client, mode="demo")  # 미리 만들기가 실패해도 세션은 열린다
    q = session["questions"][0]
    settle(voice, 3)
    tried = len(voice.texts)
    r = client.get(q["speech_url"])
    assert r.status_code == 404 and r.json()["code"] == "SPEECH_NOT_AVAILABLE"
    assert "글로 진행" in r.json()["message"]
    assert len(voice.texts) == tried  # 방금 실패한 문장은 잠깐 동안 다시 시도하지 않는다
    done = answer(
        client, session["id"], q["id"], q["turns"][0]["id"], text="단어를 정규화해서 세요."
    )
    assert done.status_code == 200 and done.json()["next_turn"] is not None  # 글로는 그대로 진행


def test_fixed_lines_are_listed_and_served(client: TestClient) -> None:
    voice = with_voice(client)
    lines = client.get("/api/speech/lines").json()
    practice = next(x for x in lines if x["id"] == "practice")
    assert practice["text"] == "오늘 아침에 무엇을 먹었는지, 생각나는 대로 말해 주세요."
    audio = client.get(practice["speech_url"])
    assert audio.status_code == 200 and audio.content == f"mp3:{practice['text']}".encode()
    client.get(practice["speech_url"])
    assert voice.texts.count(practice["text"]) == 1
    assert client.get("/api/speech/lines/nope").status_code == 404
    listed = client.get("/api/speech/lines").json()
    assert next(x for x in listed if x["id"] == "practice")["speech_duration_ms"] is not None


async def test_concurrent_requests_for_one_sentence_make_it_once() -> None:
    voice = FakeSynthesizer(delay=0.02)
    speech = QuestionSpeech(
        synthesizer=voice, store=InMemorySpeechStore(), sessions=InMemorySessionRepository()
    )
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
