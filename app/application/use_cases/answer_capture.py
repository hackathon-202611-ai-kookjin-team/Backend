"""답변 입력(음성 또는 타이핑)을 정리된 전사본으로 바꾸는 공용 단계."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.application.errors import (
    InvalidAnswerInputError,
    TranscriptionError,
    TypedAnswerNotAllowedError,
)
from app.application.ports import (
    AiToolkit,
    AudioClip,
    TelemetrySimulation,
    TranscriptionRequest,
    TurnRecord,
)
from app.domain.answer import AnswerChannel, ClientTelemetry, Turn
from app.domain.demo_script import DemoProfile
from app.domain.errors import EmptyAnswerError
from app.domain.glossary import Glossary
from app.domain.question import Question
from app.domain.session import DemoScenario, QuestionProgress
from app.domain.submission import Submission

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AnswerInput:
    """오디오와 타이핑 텍스트 중 정확히 하나만 채워져야 한다."""

    duration_sec: float
    audio: AudioClip | None = None
    typed_transcript: str | None = None
    telemetry: ClientTelemetry = field(default_factory=ClientTelemetry)
    device_transcript: str | None = None
    """녹음과 함께 보낸 브라우저 받아쓰기. 서버에 음성 인식이 없을 때만 쓴다(녹음은 그대로 보관)."""

    def validate_shape(self) -> None:
        has_audio = self.audio is not None and len(self.audio.content) > 0
        has_text = self.typed_transcript is not None
        if has_audio == has_text:
            raise InvalidAnswerInputError("audio와 transcript 중 정확히 하나를 보내야 합니다")


@dataclass(frozen=True, slots=True)
class CapturedAnswer:
    transcript: str
    channel: AnswerChannel
    telemetry: ClientTelemetry
    from_device_transcript: bool = False  # 서버 음성 인식 대신 브라우저 받아쓰기를 썼다


async def capture_answer(
    *,
    toolkit: AiToolkit,
    submission: Submission,
    question: Question,
    turn: Turn,
    answer: AnswerInput,
    scenario: DemoScenario | None,
    now_ms: int,
    turn_index: int = 0,
    profile: DemoProfile | None = None,
) -> CapturedAnswer:
    answer.validate_shape()
    glossary = Glossary.from_submission(submission)
    from_device = False
    if answer.typed_transcript is not None:
        if not toolkit.typed_answers_allowed:
            raise TypedAnswerNotAllowedError("이 모드에서는 음성으로만 답할 수 있습니다")
        raw = answer.typed_transcript
        channel = AnswerChannel.TYPED
    else:
        assert answer.audio is not None  # validate_shape가 보장
        device = (answer.device_transcript or "").strip()
        if toolkit.trusts_device_transcript and scenario is None:
            # 서버에 음성 인식이 없으면 브라우저 받아쓰기가 유일한 글자다. 없으면 지어내지 않고 다시 녹음하게 한다.
            if not device:
                raise EmptyAnswerError(
                    "말한 내용을 글자로 바꾸지 못했어요. 크롬에서 마이크 가까이 다시 말해 주세요."
                )
            raw, from_device = device, True
        else:
            try:
                raw = await toolkit.transcriber.transcribe(
                    TranscriptionRequest(
                        audio=answer.audio,
                        glossary=glossary,
                        question=question,
                        turn_kind=turn.kind,
                        turn_prompt=turn.prompt,
                        attempt_number=len(turn.attempts) + 1,
                        scenario=scenario,
                        turn_index=turn_index,
                        profile=profile,
                        duration_sec=answer.duration_sec,
                    )
                )
            except TranscriptionError:
                # 서버 음성 인식이 실패·시간 초과: 브라우저가 들은 말이 있으면 그것으로 이어 간다
                # (녹음은 그대로 보관하고, 리포트에 "기기 받아쓰기 사용"으로 표시한다). 없으면 다시 보내게 한다.
                if not device or scenario is not None:
                    raise
                logger.warning("음성 인식 실패 → 기기 받아쓰기로 대신합니다(%d자)", len(device))
                raw, from_device = device, True
        channel = AnswerChannel.VOICE
    transcript = glossary.normalize(raw)
    if not transcript:
        raise EmptyAnswerError("답변에서 인식된 내용이 없습니다")

    telemetry = answer.telemetry
    if scenario is not None and toolkit.telemetry_simulator is not None:
        # 시연 타이밍의 0점: 클라이언트가 보낸 질문 표시 시각, 없으면 지금에서 거꾸로 잡는다.
        base_ms = telemetry.shown_at_ms
        if base_ms is None:
            base_ms = now_ms - int(answer.duration_sec * 1000) - 1_500
        simulated = toolkit.telemetry_simulator.simulate(
            TelemetrySimulation(
                scenario=scenario,
                question=question,
                turn_kind=turn.kind,
                duration_sec=answer.duration_sec,
                transcript=transcript,
                base_ms=base_ms,
            )
        )
        # relayed 시연은 항상 흉내 낸 타이밍을, honest는 발화 타이밍이 없을 때만 채운다.
        if simulated is not None and (
            scenario is DemoScenario.RELAYED or not telemetry.has_speech_timing
        ):
            telemetry = simulated
    return CapturedAnswer(
        transcript=transcript,
        channel=channel,
        telemetry=telemetry,
        from_device_transcript=from_device,
    )


def shown_interjections(question: Question, telemetry: ClientTelemetry) -> tuple[str, ...]:
    """답하는 도중 화면에 실제로 뜬 끼어들기 질문 문장들(뜬 순서대로)."""
    prompts = {i.id: i.prompt for i in question.interjections}
    shown = sorted(telemetry.interjections_shown, key=lambda s: s.at_ms)
    return tuple(dict.fromkeys(prompts[s.id] for s in shown if s.id in prompts))


def answered_turns(item: QuestionProgress) -> tuple[TurnRecord, ...]:
    """답한 턴들을 유효한(마지막) 시도 기준으로 요약한다."""
    return tuple(
        TurnRecord(
            kind=turn.kind,
            prompt=turn.prompt,
            transcript=turn.latest.transcript,
            interjections=shown_interjections(item.question, turn.latest.telemetry),
        )
        for turn in item.turns
        if turn.latest is not None
    )
