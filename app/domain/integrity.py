"""확인 신호: 교수가 '대면으로 한 번 더 물어볼지' 판단할 때 참고하는 관찰 근거.

이것은 부정행위 판정이 아니다. 신호는 관찰된 사실(침묵 시간, 문체, 화면 이탈 등)만
담고, 서로 다른 신호가 2개 이상 겹칠 때에만 '대면 확인 권장'으로 표시한다.
학생 화면에는 절대 노출하지 않는다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

CHECK_RECOMMENDED_LABEL = "대면 확인 권장"
MIN_DISTINCT_SIGNALS_FOR_CHECK = 2


class SignalCode(StrEnum):
    SLOW_ONSET = "slow_onset"
    FLUENT_AFTER_SILENCE = "fluent_after_silence"
    WRITTEN_STYLE = "written_style"
    FOLLOWUP_DROP = "followup_drop"
    LEFT_APP = "left_app"
    TAP_MISS = "tap_miss"
    RERECORDED = "rerecorded"
    QUESTION_ECHO = "question_echo"
    STALL_AFTER_INTERJECTION = "stall_after_interjection"
    SECOND_DEVICE = "second_device"
    EXTRA_PERSON = "extra_person"
    FACE_MISSING = "face_missing"
    GAZE_OFF_WHILE_SPEAKING = "gaze_off_while_speaking"
    WINDOW_SWITCH = "window_switch"
    OVERLAY_SUSPECT = "overlay_suspect"


SIGNAL_LABELS: dict[SignalCode, str] = {
    SignalCode.SLOW_ONSET: "답변 시작까지 긴 침묵",
    SignalCode.FLUENT_AFTER_SILENCE: "긴 침묵 뒤 막힘없는 답변",
    SignalCode.WRITTEN_STYLE: "글을 읽는 듯한 문어체",
    SignalCode.FOLLOWUP_DROP: "꼬리질문에서 설명이 급격히 줄어듦",
    SignalCode.LEFT_APP: "답변 중 화면 이탈",
    SignalCode.TAP_MISS: "말한 위치를 화면에서 짚지 못함",
    SignalCode.RERECORDED: "재녹음 사용",
    SignalCode.QUESTION_ECHO: "질문 문장을 소리 내어 그대로 읽음",
    SignalCode.STALL_AFTER_INTERJECTION: "끼어들기 질문 뒤 긴 멈춤",
    SignalCode.SECOND_DEVICE: "다른 기기 화면이 보임",
    SignalCode.EXTRA_PERSON: "다른 사람이 보임",
    SignalCode.FACE_MISSING: "얼굴이 카메라에서 벗어남",
    SignalCode.GAZE_OFF_WHILE_SPEAKING: "말하는 동안 시선이 화면 밖",
    SignalCode.WINDOW_SWITCH: "다른 창으로 전환",
    SignalCode.OVERLAY_SUSPECT: "화면 위에 겹친 창이 있는 듯함",
}

# 재녹음은 기술 문제로도 흔히 생기므로 참고용으로만 보여 주고,
# '대면 확인 권장' 판단(서로 다른 신호 2개 이상)에는 세지 않는다.
INFORMATIONAL_SIGNALS = frozenset({SignalCode.RERECORDED})


@dataclass(frozen=True, slots=True)
class IntegritySignal:
    code: SignalCode
    detail_ko: str
    weight: float
    turn_id: str | None = None
    at_ms: int | None = None  # 근거 시각(클라이언트 시계 epoch ms). 증거 구간을 찾는 데 쓴다

    @property
    def label_ko(self) -> str:
        return SIGNAL_LABELS[self.code]


@dataclass(frozen=True, slots=True)
class QuestionSignals:
    question_id: str
    signals: tuple[IntegritySignal, ...]


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    questions: tuple[QuestionSignals, ...]
    session_signals: tuple[IntegritySignal, ...] = ()  # 어느 턴에도 속하지 않는 관찰

    @property
    def all_signals(self) -> tuple[IntegritySignal, ...]:
        return (*(signal for q in self.questions for signal in q.signals), *self.session_signals)

    @property
    def counted_codes(self) -> tuple[SignalCode, ...]:
        """확인 권장 판단에 세는 서로 다른 신호 코드(등장 순서 유지)."""
        seen: dict[SignalCode, None] = {}
        for signal in self.all_signals:
            if signal.code not in INFORMATIONAL_SIGNALS:
                seen.setdefault(signal.code, None)
        return tuple(seen)

    @property
    def needs_check(self) -> bool:
        return len(self.counted_codes) >= MIN_DISTINCT_SIGNALS_FOR_CHECK

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(SIGNAL_LABELS[code] for code in self.counted_codes)

    def for_question(self, question_id: str) -> tuple[IntegritySignal, ...]:
        for q in self.questions:
            if q.question_id == question_id:
                return q.signals
        return ()


class FaceCheckStatus(StrEnum):
    SCHEDULED = "scheduled"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class FaceCheck:
    """교수가 남기는 3분 대면 확인 기록."""

    status: FaceCheckStatus
    note: str
    updated_at: datetime
