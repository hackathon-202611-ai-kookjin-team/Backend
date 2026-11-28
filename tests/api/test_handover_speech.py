"""넘겨줘 음성: 녹음 답 받아쓰기(서버 인식 → 기기 받아쓰기 → 503, 침묵 422)와 질문 읽어 주기(API.md §8-4).

네트워크 없이 대역 받아쓰기·대역 합성기로만 검증한다. 시연 시드(오늘 3일차)의 live 질문에 녹음으로 답한다.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.application.errors import SpeechSynthesisError, TranscriptionError
from app.application.ports import AudioClip, SpeechClip
from app.application.use_cases import handover as handover_module
from app.application.use_cases.speech import QuestionSpeech
from app.config import Settings
from app.container import build_container, build_handover, handover_transcriber
from app.infrastructure.ai.openai_stt import OpenAISpeechTranscriber
from app.infrastructure.ai.openai_tts import OpenAISpeechSynthesizer
from app.infrastructure.persistence import InMemorySessionRepository, InMemorySpeechStore
from app.main import create_app
from tests.api.test_handover_api import auth, error, seed
from tests.handover_fixture import LIVE_ANSWER, LIVE_PROMPT, TASK_1, HandoverClock, write_demo
from tests.infrastructure.test_openai_stt import FakeOpenAI

CLIP = {"audio": ("a.webm", b"webm-bytes", "audio/webm")}
DEVICE = "브라우저가 들은 말이에요."


class StubTranscriber:
    """`AnswerTranscriber` 대역: 정해 둔 글을 돌려주거나 실패한다. 받은 것을 기록한다."""

    def __init__(self, text: str = LIVE_ANSWER, *, fail: bool = False, delay: float = 0.0) -> None:
        self.text, self.fail, self.delay = text, fail, delay
        self.calls: list[tuple[AudioClip, tuple[str, ...], float | None]] = []

    async def transcribe_audio(
        self, audio: AudioClip, terms: Sequence[str], duration_sec: float | None
    ) -> str:
        self.calls.append((audio, tuple(terms), duration_sec))
        await asyncio.sleep(self.delay)
        if self.fail:
            raise TranscriptionError("음성 인식 실패: APITimeoutError")
        return self.text


class StubSynthesizer:
    voice_key = "stub/voice"

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.texts: list[str] = []

    async def synthesize(self, text: str) -> SpeechClip:
        self.texts.append(text)
        if self.fail:
            raise SpeechSynthesisError("음성 합성 실패: APITimeoutError")
        return SpeechClip(content=f"mp3:{text}".encode(), duration_ms=1000 + len(text))


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    """`make(transcriber=..., synthesizer=...)` → 그 대역을 끼운 TestClient."""
    clients: list[TestClient] = []

    def factory(
        *,
        transcriber: StubTranscriber | None = None,
        synthesizer: StubSynthesizer | None = None,
        stt_timeout_sec: float = 8.0,
    ) -> TestClient:
        settings = Settings(
            ai_mode="fake",  # type: ignore[arg-type]
            anthropic_api_key=None,
            openai_api_key=None,
            log_level="WARNING",
            usage_ledger_path="",
            store="memory",
        )
        app = create_app(settings)
        voice = (
            QuestionSpeech(
                synthesizer=synthesizer,
                store=InMemorySpeechStore(),
                sessions=InMemorySessionRepository(),
            )
            if synthesizer is not None
            else None
        )
        app.state.container.handover = build_handover(
            HandoverClock(),
            write_demo(tmp_path / f"demo{len(clients)}"),
            transcriber=transcriber,
            voice=voice,
            stt_timeout_sec=stt_timeout_sec,
        )
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


def live_turn(client: TestClient) -> tuple[str, str, str, str]:
    """(인수인계 id, 전임자 토큰, 오늘 첫 질문 id, 그 본 턴 id)."""
    handover = seed(client)
    hid, owner = handover["id"], handover["owner_token"]
    question = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()["questions"][0]
    assert question["turns"][0]["prompt"] == LIVE_PROMPT
    return hid, owner, question["id"], question["turns"][0]["id"]


def post_audio(client: TestClient, hid: str, owner: str, qid: str, tid: str, **data: Any) -> Any:
    return client.post(
        f"/api/handovers/{hid}/questions/{qid}/turns/{tid}/answer",
        data={"duration_sec": "4.2"} | data,
        files=CLIP,
        headers=auth(owner),
    )


# ── 받아쓰기 ──────────────────────────────────────────────────────────────


def test_audio_only_is_transcribed_by_the_server(make: Any) -> None:
    stt = StubTranscriber()
    client = make(transcriber=stt)
    hid, owner, qid, tid = live_turn(client)

    # 서버가 들은 말이 답이다(브라우저 받아쓰기와 달라도)
    response = post_audio(client, hid, owner, qid, tid, device_transcript=DEVICE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["transcript"] == LIVE_ANSWER
    assert body["next_turn"]["quote"] == "보통은"  # 서버 글자에서 인용한 꼬리질문

    ((audio, terms, duration),) = stt.calls
    assert audio.content == b"webm-bytes" and audio.content_type == "audio/webm"
    assert duration == 4.2
    # 용어 힌트: 업무 이름과 질문이 짚은 문장의 낱말(조사를 뗀 것)
    assert "위반건축물" in terms and "민원" in terms and "소관" in terms and "부서" in terms
    assert all(t in TASK_1 or t in "접수 후 3일 이내 소관 부서로 이관한다." for t in terms)

    # 녹음은 보관되고, 근거 위치는 녹음 전체(0~길이)다
    played = client.get(f"/api/handovers/{hid}/answers/{body['answer_id']}/audio?token={owner}")
    assert played.status_code == 200 and played.content == b"webm-bytes"
    document = client.get(f"/api/handovers/{hid}/document", headers=auth(owner)).json()
    basis = [
        b
        for task in document["tasks"]
        for cell in task["sections"].values()
        for sentence in cell
        for b in sentence["basis"]
        if b["answer_id"] == body["answer_id"]
    ]
    assert basis and all((b["start_ms"], b["end_ms"]) == (0, 4200) for b in basis)


def test_failed_recognition_falls_back_to_the_device_transcript(make: Any) -> None:
    client = make(transcriber=StubTranscriber(fail=True))
    hid, owner, qid, tid = live_turn(client)
    response = post_audio(client, hid, owner, qid, tid, device_transcript=f"  {DEVICE} ")
    assert response.status_code == 200, response.text
    assert response.json()["transcript"] == DEVICE


def test_slow_recognition_falls_back_to_the_device_transcript(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handover_module, "STT_GRACE_SEC", 0.0)
    client = make(transcriber=StubTranscriber(delay=1.0), stt_timeout_sec=0.05)
    hid, owner, qid, tid = live_turn(client)
    response = post_audio(client, hid, owner, qid, tid, device_transcript=DEVICE)
    assert response.status_code == 200, response.text
    assert response.json()["transcript"] == DEVICE


def test_failed_recognition_without_device_transcript_is_503_and_records_nothing(
    make: Any,
) -> None:
    stt = StubTranscriber(fail=True)
    client = make(transcriber=stt)
    hid, owner, qid, tid = live_turn(client)
    error(post_audio(client, hid, owner, qid, tid), 503, "TRANSCRIPTION_FAILED")
    error(
        post_audio(client, hid, owner, qid, tid, device_transcript=" "), 503, "TRANSCRIPTION_FAILED"
    )

    # 답이 기록되지 않았으니 같은 녹음을 다시 보내면 된다
    stt.fail = False
    again = post_audio(client, hid, owner, qid, tid)
    assert again.status_code == 200, again.text
    assert again.json()["transcript"] == LIVE_ANSWER


def test_silence_is_422_even_with_a_device_transcript(make: Any) -> None:
    client = make(transcriber=StubTranscriber(text="  "))
    hid, owner, qid, tid = live_turn(client)
    error(post_audio(client, hid, owner, qid, tid, device_transcript=DEVICE), 422, "EMPTY_ANSWER")
    error(post_audio(client, hid, owner, qid, tid), 422, "EMPTY_ANSWER")


def test_typed_answer_does_not_call_the_transcriber(make: Any) -> None:
    stt = StubTranscriber()
    client = make(transcriber=stt)
    hid, owner, qid, tid = live_turn(client)
    response = client.post(
        f"/api/handovers/{hid}/questions/{qid}/turns/{tid}/answer",
        data={"transcript": "타자로 답해요."},
        headers=auth(owner),
    )
    assert response.status_code == 200, response.text
    assert response.json()["transcript"] == "타자로 답해요." and stt.calls == []


def test_same_client_attempt_id_is_not_transcribed_again(make: Any) -> None:
    stt = StubTranscriber()
    client = make(transcriber=stt)
    hid, owner, qid, tid = live_turn(client)
    first = post_audio(client, hid, owner, qid, tid, client_attempt_id="rec-1")
    second = post_audio(client, hid, owner, qid, tid, client_attempt_id="rec-1")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(stt.calls) == 1


# ── 읽어 주기 ─────────────────────────────────────────────────────────────


def test_question_speech_is_mp3_with_duration_and_made_once(make: Any) -> None:
    synthesizer = StubSynthesizer()
    client = make(synthesizer=synthesizer)
    hid, owner, qid, tid = live_turn(client)
    url = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()["questions"][0][
        "turns"
    ][0]["speech_url"]
    assert url.startswith(f"/api/handovers/{hid}/questions/{qid}/turns/{tid}/speech?v=")

    first = client.get(f"{url}&token={owner}")  # <audio>는 헤더를 못 실어 ?token=
    assert first.status_code == 200, first.text
    assert first.headers["content-type"] == "audio/mpeg"
    assert first.content == f"mp3:{LIVE_PROMPT}".encode()  # 문장 그대로 읽는다
    assert first.headers["x-speech-duration-ms"] == str(1000 + len(LIVE_PROMPT))
    assert first.headers["cache-control"] == "private, max-age=86400"

    second = client.get(url, headers=auth(owner))
    assert second.status_code == 200 and second.content == first.content
    assert synthesizer.texts.count(LIVE_PROMPT) == 1  # 같은 글은 한 번만 만든다


def test_speech_url_changes_with_the_sentence(make: Any) -> None:
    client = make(transcriber=StubTranscriber(), synthesizer=StubSynthesizer())
    hid, owner, qid, tid = live_turn(client)
    body = post_audio(client, hid, owner, qid, tid).json()
    main_url = client.get(f"/api/handovers/{hid}/today", headers=auth(owner)).json()["questions"][
        0
    ]["turns"][0]["speech_url"]
    follow_url = body["next_turn"]["speech_url"]
    assert main_url.split("?v=")[1] != follow_url.split("?v=")[1]
    spoken = client.get(follow_url, headers=auth(owner))
    assert spoken.status_code == 200 and spoken.content.decode().endswith(
        body["next_turn"]["prompt"]
    )


def test_speech_is_404_when_synthesis_is_off_or_fails(make: Any) -> None:
    off = make()
    hid, owner, qid, tid = live_turn(off)
    url = f"/api/handovers/{hid}/questions/{qid}/turns/{tid}/speech"
    error(off.get(url, headers=auth(owner)), 404, "SPEECH_NOT_AVAILABLE")

    failing = make(synthesizer=StubSynthesizer(fail=True))
    hid, owner, qid, tid = live_turn(failing)
    url = f"/api/handovers/{hid}/questions/{qid}/turns/{tid}/speech"
    error(failing.get(url, headers=auth(owner)), 404, "SPEECH_NOT_AVAILABLE")


def test_speech_waits_for_the_questions_day_and_checks_ids(make: Any) -> None:
    client = make(synthesizer=StubSynthesizer())
    hid, owner, qid, _ = live_turn(client)
    handover = client.app.state.container.handover.owner(hid, owner)  # type: ignore[attr-defined]
    today = client.app.state.container.handover.today(handover)  # type: ignore[attr-defined]
    later = next(q for q in handover.questions if q.scheduled_date and q.scheduled_date > today)
    error(
        client.get(
            f"/api/handovers/{hid}/questions/{later.id}/turns/{later.turns[0].id}/speech",
            headers=auth(owner),
        ),
        404,
        "SPEECH_NOT_AVAILABLE",
    )
    # 지난날 질문은 들을 수 있다
    earlier = next(q for q in handover.questions if q.scheduled_date and q.scheduled_date < today)
    past = client.get(
        f"/api/handovers/{hid}/questions/{earlier.id}/turns/{earlier.turns[0].id}/speech",
        headers=auth(owner),
    )
    assert past.status_code == 200
    error(
        client.get(f"/api/handovers/{hid}/questions/{qid}/turns/nope/speech", headers=auth(owner)),
        404,
        "TURN_NOT_FOUND",
    )
    error(
        client.get(f"/api/handovers/{hid}/questions/nope/turns/x/speech", headers=auth(owner)),
        404,
        "QUESTION_NOT_FOUND",
    )


# ── 조립 ──────────────────────────────────────────────────────────────────


def test_only_a_real_transcriber_is_handed_to_handover() -> None:
    real = OpenAISpeechTranscriber(FakeOpenAI())  # type: ignore[arg-type]
    assert handover_transcriber(SimpleNamespace(transcriber=real)) is real  # type: ignore[arg-type]
    fake = SimpleNamespace(transcriber=object())
    assert handover_transcriber(fake) is None  # type: ignore[arg-type]


def test_container_shares_live_speech_with_handover_only_when_configured() -> None:
    base: dict[str, Any] = {
        "anthropic_api_key": None,
        "log_level": "WARNING",
        "usage_ledger_path": "",
        "store": "memory",
    }
    fake = build_container(Settings(ai_mode="fake", openai_api_key=None, **base))  # type: ignore[arg-type]
    assert fake.handover._transcriber is None and fake.handover._voice is None

    live = build_container(Settings(ai_mode="live", openai_api_key="sk-test", **base))  # type: ignore[arg-type]
    assert isinstance(live.handover._transcriber, OpenAISpeechTranscriber)
    assert live.handover._voice is live.speech
    assert isinstance(live.speech._synthesizer, OpenAISpeechSynthesizer)
    assert live.ai_status.transcriber == "live" and live.ai_status.speech == "live"


async def test_adapter_sends_handover_terms_as_keywords_only() -> None:
    sdk = FakeOpenAI("도로를 점용하면 건설과로 넘겨요.")
    stt = OpenAISpeechTranscriber(sdk, model="gpt-transcribe")  # type: ignore[arg-type]
    clip = AudioClip(b"x", "a.webm", "audio/webm")
    text = await stt.transcribe_audio(clip, ("위반건축물", "민원", "a<b", "x"), 4.0)
    assert text == "도로를 점용하면 건설과로 넘겨요."
    sent = sdk.calls[0]
    assert sent["keywords"] == ["위반건축물", "민원"] and "prompt" not in sent
