"""증거 구간: 확인 신호가 있는 순간 앞뒤 10초의 화면·웹캠·측면 프레임만 모아 준다.

교수는 전체 녹화를 볼 필요 없이 이 구간들만 보면 된다.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.application.ports import FrameStore, SessionRepository
from app.domain.exam import ChannelKind, Frame
from app.domain.integrity import IntegritySignal, SignalCode

WINDOW_PADDING_MS = 10_000
# 가까운 신호끼리는 한 구간으로 묶되, 구간이 이보다 길어지면 새 구간을 연다. 답이 몇 초 간격으로 이어지는
# 응시에서 세션 전체가 구간 하나(신호 8종)로 뭉치면 "이 장면이 어느 신호의 근거인지" 알 수 없다.
MAX_WINDOW_MS = 30_000
MAX_FRAMES_PER_CHANNEL = 8


@dataclass(frozen=True, slots=True)
class FrameRef:
    id: str
    at_ms: int


@dataclass(frozen=True, slots=True)
class EvidenceWindow:
    start_ms: int
    end_ms: int
    reason_codes: tuple[SignalCode, ...]
    frames: dict[ChannelKind, tuple[FrameRef, ...]]


def _sample(frames: list[Frame], limit: int) -> list[Frame]:
    """구간 안에서 고르게 최대 `limit`장."""
    if len(frames) <= limit:
        return frames
    step = (len(frames) - 1) / (limit - 1)
    return [frames[round(i * step)] for i in range(limit)]


def merge_windows(signals: list[IntegritySignal]) -> list[tuple[int, int, list[SignalCode]]]:
    """신호 시각 ±10초를 구간으로. 겹치면 합치되 한 구간은 `MAX_WINDOW_MS`를 넘지 않는다
    (넘으면 그 신호부터 새 구간 — 앞 구간과 조금 겹칠 수 있다)."""
    timed = sorted((s for s in signals if s.at_ms is not None), key=lambda s: s.at_ms or 0)
    windows: list[tuple[int, int, list[SignalCode]]] = []
    for signal in timed:
        assert signal.at_ms is not None
        start, end = signal.at_ms - WINDOW_PADDING_MS, signal.at_ms + WINDOW_PADDING_MS
        if windows and start <= windows[-1][1] and end - windows[-1][0] <= MAX_WINDOW_MS:
            prev_start, prev_end, codes = windows[-1]
            if signal.code not in codes:
                codes.append(signal.code)
            windows[-1] = (prev_start, max(prev_end, end), codes)
        else:
            windows.append((max(0, start), end, [signal.code]))
    return windows


class GetEvidence:
    def __init__(self, *, repository: SessionRepository, frames: FrameStore) -> None:
        self._repository = repository
        self._frames = frames

    def execute(self, session_id: str, question_id: str | None = None) -> list[EvidenceWindow]:
        session = self._repository.get(session_id)
        integrity = session.require_report().integrity
        if question_id is not None:
            session.progress(question_id)  # 없는 질문이면 QuestionNotFoundError
            signals = list(integrity.for_question(question_id))
        else:
            signals = list(integrity.all_signals)
        windows: list[EvidenceWindow] = []
        for start, end, codes in merge_windows(signals):
            frames = {
                channel: tuple(
                    FrameRef(id=f.id, at_ms=f.captured_at_ms)
                    for f in _sample(
                        self._frames.between(session_id, channel, start, end),
                        MAX_FRAMES_PER_CHANNEL,
                    )
                )
                for channel in ChannelKind
            }
            windows.append(
                EvidenceWindow(start_ms=start, end_ms=end, reason_codes=tuple(codes), frames=frames)
            )
        return windows
