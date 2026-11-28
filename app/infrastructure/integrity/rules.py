"""규칙 기반 확인 신호 분석기.

원칙
- 관찰 가능한 사실만 쓴다(침묵 시간, 쉼 비율, 문체 표지, 화면 이탈, 탭 결과, 재녹음, 질문 낭독,
  끼어들기 뒤 멈춤, 그리고 클라이언트가 기기에서 감지해 보낸 관찰).
- 가능하면 '같은 학생의 다른 턴'과 비교한다. 원래 천천히 말하거나 한국어가 모국어가 아닌
  학생이 절대 기준 때문에 불리해지지 않도록, 느린 시작은 본인의 평소보다 확연히 느릴 때만 잡는다.
- 신호 하나로는 아무것도 권하지 않는다. 서로 다른 신호가 2개 이상 겹칠 때만
  '대면 확인 권장'이 된다(`IntegrityReport.needs_check`).
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from statistics import median

from app.application.ports import (
    IntegrityContext,
    StyleAssessment,
    WrittenStyleDetector,
)
from app.domain.answer import Attempt, ClientTelemetry, Turn, TurnKind
from app.domain.assessment import QuestionAssessment, Verdict
from app.domain.exam import ChannelKind, Observation, ObservationKind
from app.domain.integrity import IntegrityReport, IntegritySignal, QuestionSignals, SignalCode
from app.domain.session import QuestionProgress
from app.domain.tap import TapResult
from app.infrastructure.ai.korean import compact, is_vague

SLOW_ONSET_MS = 8_000
SLOW_ONSET_RELATIVE = 1.5
SLOW_ONSET_MARGIN_MS = 3_000
FLUENT_SILENCE_MS = 5_000
FLUENT_MIN_SPEECH_MS = 8_000
FLUENT_PAUSE_RATIO = 0.08
FLUENT_RELATIVE = 0.5
WRITTEN_STYLE_SCORE = 0.5
WRITTEN_STYLE_MARGIN = 0.25
STRONG_COVERAGE = 0.6
ECHO_THRESHOLD = 0.7
ECHO_MIN_PROMPT_CHARS = 10
ECHO_CHARS_PER_SEC = 7.0  # 한국어 낭독 속도 어림(공백 제외 글자 수)
STALL_MS = 8_000
STALL_RELATIVE = 3.0
STALL_FLUENT_WINDOW_MS = 8_000
STALL_FLUENT_SHARE = 0.5
OBSERVATION_SLACK_MS = 2_000

OBSERVATION_SIGNALS: dict[ObservationKind, SignalCode] = {
    ObservationKind.SECOND_DEVICE: SignalCode.SECOND_DEVICE,
    ObservationKind.EXTRA_PERSON: SignalCode.EXTRA_PERSON,
    ObservationKind.FACE_MISSING: SignalCode.FACE_MISSING,
    ObservationKind.GAZE_OFF_WHILE_SPEAKING: SignalCode.GAZE_OFF_WHILE_SPEAKING,
    ObservationKind.WINDOW_SWITCH: SignalCode.WINDOW_SWITCH,
    ObservationKind.OVERLAY_SUSPECT: SignalCode.OVERLAY_SUSPECT,
}
CHANNEL_LABELS: dict[ChannelKind, str] = {
    ChannelKind.SCREEN: "화면 공유",
    ChannelKind.WEBCAM: "웹캠",
    ChannelKind.SIDE_CAMERA: "측면 카메라",
}

WEIGHTS: dict[SignalCode, float] = {
    SignalCode.SLOW_ONSET: 1.0,
    SignalCode.FLUENT_AFTER_SILENCE: 1.5,
    SignalCode.WRITTEN_STYLE: 1.5,
    SignalCode.FOLLOWUP_DROP: 2.0,
    SignalCode.LEFT_APP: 1.5,
    SignalCode.TAP_MISS: 2.0,
    SignalCode.RERECORDED: 0.5,
    SignalCode.QUESTION_ECHO: 1.5,
    SignalCode.STALL_AFTER_INTERJECTION: 1.5,
    SignalCode.SECOND_DEVICE: 2.0,
    SignalCode.EXTRA_PERSON: 2.0,
    SignalCode.FACE_MISSING: 1.0,
    SignalCode.GAZE_OFF_WHILE_SPEAKING: 1.0,
    SignalCode.WINDOW_SWITCH: 1.5,
    SignalCode.OVERLAY_SUSPECT: 1.5,
}


def _sec(ms: float) -> str:
    return f"{ms / 1000:.1f}초"


def _clock(ms: float) -> str:
    total = max(0, int(ms // 1000))
    return f"{total // 60}:{total % 60:02d}"


def _turn_label(item: QuestionProgress, turn: Turn) -> str:
    if turn.kind is TurnKind.MAIN:
        return "본 답변"
    return f"꼬리 답변 {item.turns.index(turn)}"


@dataclass(frozen=True, slots=True)
class _TurnView:
    item: QuestionProgress
    turn: Turn
    attempt: Attempt
    style: StyleAssessment
    label: str

    @property
    def question_id(self) -> str:
        return self.item.question.id

    @property
    def telemetry(self) -> ClientTelemetry:
        return self.attempt.telemetry

    @property
    def key(self) -> str:
        return self.turn.id

    @property
    def origin(self) -> int | None:
        return self.telemetry.origin_ms

    @property
    def end(self) -> int | None:
        """이 시도가 끝난 시각(클라이언트 시계)."""
        t = self.telemetry
        if t.record_started_ms is not None:
            return t.record_started_ms + int(self.attempt.duration_sec * 1000)
        return t.end_ms

    @property
    def onset_at(self) -> int | None:
        latency = self.telemetry.onset_latency_ms
        return None if latency is None or self.origin is None else self.origin + latency

    def contains(self, at_ms: int) -> bool:
        if self.origin is None or self.end is None:
            return False
        return self.origin - OBSERVATION_SLACK_MS <= at_ms <= self.end + OBSERVATION_SLACK_MS


# ── 질문 낭독 감지 ───────────────────────────────────────────────────────


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    """공백·문장 부호를 없앤 문자열과, 각 글자의 원문 위치."""
    chars: list[str] = []
    positions: list[int] = []
    for index, ch in enumerate(text.lower()):
        if ch.isalnum():
            chars.append(ch)
            positions.append(index)
    return "".join(chars), positions


@dataclass(frozen=True, slots=True)
class EchoMatch:
    ratio: float
    start_fraction: float  # 정규화된 전사본에서 일치 구간이 시작하는 상대 위치(0~1)
    end_fraction: float


def find_question_echo(
    transcript: str, prompt: str, threshold: float = ECHO_THRESHOLD
) -> EchoMatch | None:
    """전사본에 질문 문장을 거의 그대로 읽은 구간이 있는지 찾는다.

    질문 길이만큼의 창을 전사본 위로 밀며 difflib 유사도를 잰다. 질문이 짧거나(10자 미만)
    핵심어 몇 개만 겹치는 경우("딕셔너리를 쓴 이유는…")는 창 전체 유사도가 낮아 걸리지 않는다.
    """
    target, _ = _normalize_with_map(prompt)
    text, _ = _normalize_with_map(transcript)
    size = len(target)
    if size < ECHO_MIN_PROMPT_CHARS or len(text) < size * 0.8:
        return None
    best: EchoMatch | None = None
    matcher = difflib.SequenceMatcher(autojunk=False)
    matcher.set_seq2(target)
    for width in {size, int(size * 0.9), int(size * 1.1)}:
        if width <= 0:
            continue
        for start in range(0, max(1, len(text) - width + 1)):
            window = text[start : start + width]
            matcher.set_seq1(window)
            if matcher.real_quick_ratio() < threshold or matcher.quick_ratio() < threshold:
                continue
            ratio = matcher.ratio()
            if ratio >= threshold and (best is None or ratio > best.ratio):
                best = EchoMatch(
                    ratio=ratio,
                    start_fraction=start / len(text),
                    end_fraction=min(1.0, (start + width) / len(text)),
                )
    return best


def _speech_time_at(telemetry: ClientTelemetry, fraction: float, duration_ms: int) -> float | None:
    """전사본의 상대 위치를 질문 표시 시점 기준 시각(ms)으로 어림한다."""
    origin = telemetry.origin_ms
    if origin is None:
        return None
    segments = telemetry.speech_segments
    if segments:
        total = telemetry.speech_ms
        target = fraction * total
        elapsed = 0
        for start, end in segments:
            length = end - start
            if elapsed + length >= target:
                return start + (target - elapsed) - origin
            elapsed += length
        return segments[-1][1] - origin
    if telemetry.record_started_ms is not None:
        return telemetry.record_started_ms + fraction * duration_ms - origin
    return None


def _echo_end(telemetry: ClientTelemetry, start: float | None, chars: int) -> float | None:
    """질문을 읽는 데 걸린 시간을 말 빠르기로 어림해 끝 시각을 정한다(같은 발화 구간 안으로 제한)."""
    origin = telemetry.origin_ms
    if start is None or origin is None:
        return None
    end = start + chars / ECHO_CHARS_PER_SEC * 1000
    absolute = origin + start
    for seg_start, seg_end in telemetry.speech_segments:
        if seg_start <= absolute <= seg_end:
            end = min(end, seg_end - origin)
            break
    return end


# ── 분석기 ───────────────────────────────────────────────────────────────


class RuleBasedIntegrityAnalyzer:
    """`IntegritySignalAnalyzer` 구현. 문체 판별은 주입받는다(규칙 또는 LLM)."""

    def __init__(self, style_detector: WrittenStyleDetector) -> None:
        self._style = style_detector

    async def analyze(self, context: IntegrityContext) -> IntegrityReport:
        views: list[_TurnView] = []
        for item in context.session.questions:
            for turn in item.turns:
                if turn.latest is None:
                    continue
                style = await self._style.assess(turn.latest.transcript)
                views.append(_TurnView(item, turn, turn.latest, style, _turn_label(item, turn)))

        placed, unplaced = self._place_observations(views, context.observations)
        questions: list[QuestionSignals] = []
        for item in context.session.questions:
            assessment = context.assessments.get(item.question.id)
            mine = [v for v in views if v.question_id == item.question.id]
            signals: list[IntegritySignal] = []
            for view in mine:
                others = [v for v in views if v.key != view.key]
                signals += self._timing_signals(view, others)
                signals += self._style_signal(view, others)
                signals += self._left_app(view)
                signals += self._question_echo(view)
                signals += self._stall_after_interjection(view, others)
                signals += self._observation_signals(view, placed.get(view.key, []))
            signals += self._followup_drop(assessment, mine)
            signals += self._tap_miss(item.tap_result, assessment)
            signals += self._rerecorded(item)
            questions.append(QuestionSignals(question_id=item.question.id, signals=tuple(signals)))
        return IntegrityReport(
            questions=tuple(questions),
            session_signals=tuple(self._observation_signals(None, unplaced)),
        )

    # 클라이언트 관찰을 해당 턴에 붙인다
    @staticmethod
    def _place_observations(
        views: list[_TurnView], observations: tuple[Observation, ...]
    ) -> tuple[dict[str, list[Observation]], list[Observation]]:
        placed: dict[str, list[Observation]] = {}
        unplaced: list[Observation] = []
        for observation in observations:
            view = next((v for v in views if v.contains(observation.at_ms)), None)
            if view is None:
                unplaced.append(observation)
            else:
                placed.setdefault(view.key, []).append(observation)
        return placed, unplaced

    @staticmethod
    def _observation_signals(
        view: _TurnView | None, observations: list[Observation]
    ) -> list[IntegritySignal]:
        grouped: dict[ObservationKind, list[Observation]] = {}
        for observation in sorted(observations, key=lambda o: o.at_ms):
            grouped.setdefault(observation.kind, []).append(observation)
        signals: list[IntegritySignal] = []
        for kind, items in grouped.items():
            first = items[0]
            code = OBSERVATION_SIGNALS[kind]
            channel = CHANNEL_LABELS[first.channel]
            if view is not None and view.origin is not None:
                where = f"{view.label} {_clock(first.at_ms - view.origin)}"
            else:
                where = "답변 밖 시간"
            detail = f"{channel} · {where}"
            if len(items) > 1:
                detail += f" 외 {len(items) - 1}회"
            if first.detail:
                detail += f" — {first.detail}"
            signals.append(
                IntegritySignal(
                    code, detail, WEIGHTS[code], view.key if view else None, at_ms=first.at_ms
                )
            )
        return signals

    # 끼어들기 질문 뒤 멈춤
    @staticmethod
    def _stall_after_interjection(
        view: _TurnView, others: list[_TurnView]
    ) -> list[IntegritySignal]:
        telemetry = view.telemetry
        segments = telemetry.speech_segments
        if not telemetry.interjections_shown or not segments or view.origin is None:
            return []
        baseline_pauses = [p for v in others for p in v.telemetry.internal_pauses_ms]
        baseline_pauses += telemetry.internal_pauses_ms
        typical = median(baseline_pauses) if baseline_pauses else 0
        prompts = {i.id: i.prompt for i in view.item.question.interjections}
        signals: list[IntegritySignal] = []
        for shown in telemetry.interjections_shown:
            t = shown.at_ms
            window_start = max(segments[0][0], t - STALL_FLUENT_WINDOW_MS)
            spoken_before = sum(
                max(0, min(end, t) - max(start, window_start)) for start, end in segments
            )
            if t <= window_start or spoken_before < (t - window_start) * STALL_FLUENT_SHARE:
                continue  # 끼어들기 직전에 막힘없이 말하고 있던 경우만 본다
            resume = next((start for start, _ in segments if start >= t), None)
            current = next((end for start, end in segments if start < t < end), None)
            silence_from = current if current is not None else t
            silence_to = resume if resume is not None else view.end
            if silence_to is None:
                continue
            gap = silence_to - silence_from
            if gap < STALL_MS or gap < typical * STALL_RELATIVE:
                continue
            prompt = prompts.get(shown.id, "")
            quoted = f" '{prompt[:24]}…'" if prompt else ""
            detail = (
                f"{view.label}: 끼어들기 질문{quoted} 뒤 {_sec(gap)} 멈춤 "
                f"({_clock(t - view.origin)}부터, 그 전에는 막힘없이 말함)"
            )
            signals.append(
                IntegritySignal(
                    SignalCode.STALL_AFTER_INTERJECTION,
                    detail,
                    WEIGHTS[SignalCode.STALL_AFTER_INTERJECTION],
                    view.key,
                    at_ms=t,
                )
            )
        return signals

    # 시작 지연과 '침묵 뒤 막힘없는 낭독'
    @staticmethod
    def _timing_signals(view: _TurnView, others: list[_TurnView]) -> list[IntegritySignal]:
        signals: list[IntegritySignal] = []
        latency = view.telemetry.onset_latency_ms
        if latency is None:
            return signals
        baseline_latencies = [
            v.telemetry.onset_latency_ms for v in others if v.telemetry.onset_latency_ms is not None
        ]
        baseline = median(baseline_latencies) if baseline_latencies else None
        relatively_slow = baseline is None or latency >= max(
            baseline * SLOW_ONSET_RELATIVE, baseline + SLOW_ONSET_MARGIN_MS
        )
        if latency > SLOW_ONSET_MS and relatively_slow:
            detail = f"{view.label}: 질문 후 {_sec(latency)} 침묵"
            if baseline is not None:
                detail += f" (다른 답변 평균 {_sec(baseline)})"
            signals.append(
                IntegritySignal(
                    SignalCode.SLOW_ONSET,
                    detail,
                    WEIGHTS[SignalCode.SLOW_ONSET],
                    view.key,
                    at_ms=view.onset_at,
                )
            )

        pause_ratio = view.telemetry.pause_ratio
        if latency >= FLUENT_SILENCE_MS and pause_ratio is not None:
            if view.telemetry.speech_ms < FLUENT_MIN_SPEECH_MS:
                return signals
            baseline_pauses = [
                r for v in others if (r := v.telemetry.pause_ratio) is not None and r > 0
            ]
            pause_base = median(baseline_pauses) if baseline_pauses else None
            fluent = pause_ratio <= FLUENT_PAUSE_RATIO or (
                pause_base is not None and pause_ratio <= pause_base * FLUENT_RELATIVE
            )
            if fluent:
                detail = (
                    f"{view.label}: {_sec(latency)} 침묵 후 "
                    f"{_sec(view.telemetry.speech_ms)} 동안 쉼 {pause_ratio * 100:.0f}%로 이어 말함"
                )
                if pause_base is not None:
                    detail += f" (다른 답변 쉼 {pause_base * 100:.0f}%)"
                signals.append(
                    IntegritySignal(
                        SignalCode.FLUENT_AFTER_SILENCE,
                        detail,
                        WEIGHTS[SignalCode.FLUENT_AFTER_SILENCE],
                        view.key,
                        at_ms=view.onset_at,
                    )
                )
        return signals

    @staticmethod
    def _style_signal(view: _TurnView, others: list[_TurnView]) -> list[IntegritySignal]:
        score = view.style.score
        if score < WRITTEN_STYLE_SCORE:
            return []
        baseline_scores = [v.style.score for v in others]
        baseline = median(baseline_scores) if baseline_scores else None
        if baseline is not None and score < baseline + WRITTEN_STYLE_MARGIN:
            return []  # 이 학생은 원래 모든 답을 이렇게 말한다
        markers = ", ".join(view.style.markers) or "문어체 종결"
        detail = f"{view.label}: {markers}"
        return [
            IntegritySignal(
                SignalCode.WRITTEN_STYLE,
                detail,
                WEIGHTS[SignalCode.WRITTEN_STYLE],
                view.key,
                at_ms=view.onset_at or view.origin,
            )
        ]

    @staticmethod
    def _left_app(view: _TurnView) -> list[IntegritySignal]:
        telemetry = view.telemetry
        origin = telemetry.origin_ms
        end = None
        if telemetry.record_started_ms is not None:
            end = telemetry.record_started_ms + int(view.attempt.duration_sec * 1000)
        intervals = [
            (start, stop)
            for start, stop in telemetry.hidden_intervals(until_ms=end)
            if (origin is None or stop >= origin) and (end is None or start <= end)
        ]
        if not intervals:
            return []
        total = sum(stop - start for start, stop in intervals)
        detail = f"{view.label} 중 {len(intervals)}회 화면 이탈(총 {_sec(total)})"
        return [
            IntegritySignal(
                SignalCode.LEFT_APP,
                detail,
                WEIGHTS[SignalCode.LEFT_APP],
                view.key,
                at_ms=intervals[0][0],
            )
        ]

    @staticmethod
    def _question_echo(view: _TurnView) -> list[IntegritySignal]:
        match = find_question_echo(view.attempt.transcript, view.turn.prompt)
        if match is None:
            return []
        where = "답변 앞부분에서" if match.start_fraction < 0.3 else "답변 중에"
        duration_ms = int(view.attempt.duration_sec * 1000)
        start = _speech_time_at(view.telemetry, match.start_fraction, duration_ms)
        end = _echo_end(view.telemetry, start, len(_normalize_with_map(view.turn.prompt)[0]))
        span = f" ({_clock(start)}–{_clock(end)})" if start is not None and end is not None else ""
        kind = "질문" if view.turn.kind is TurnKind.MAIN else "꼬리질문"
        detail = f"{where} {kind} 문장을 그대로 읽음{span}"
        at_ms = None if start is None or view.origin is None else view.origin + int(start)
        return [
            IntegritySignal(
                SignalCode.QUESTION_ECHO,
                detail,
                WEIGHTS[SignalCode.QUESTION_ECHO],
                view.key,
                at_ms=at_ms,
            )
        ]

    @staticmethod
    def _followup_drop(
        assessment: QuestionAssessment | None, views: list[_TurnView]
    ) -> list[IntegritySignal]:
        """본 답변은 기대 개념을 잘 설명했는데, 이어 물으니 설명이 없다(짧거나 얼버무림).

        꼬리질문은 좁은 것 하나를 묻고 시간도 짧아, 답이 짧고 기대 개념을 덜 다루는 것은 정상이다.
        그래서 "덜 다뤘다"로는 잡지 않고, 꼬리 답변이 **하나같이** 기대 개념을 전혀 다루지 않으면서
        짧거나 얼버무린 말("잘 모르겠어요")뿐일 때만 잡는다.
        """
        if assessment is None or assessment.follow_up_coverage is None:
            return []
        follows = [v for v in views if v.turn.kind is TurnKind.FOLLOW_UP]
        main, follow = assessment.main_coverage, assessment.follow_up_coverage
        if main < STRONG_COVERAGE or follow > 0 or not follows:
            return []
        if not all(is_vague(v.attempt.transcript) for v in follows):
            return []
        length = max(len(compact(v.attempt.transcript)) for v in follows)
        detail = (
            f"본 답변은 기대 개념의 {main * 100:.0f}%를 설명했지만, 꼬리 답변은 기대 개념을 "
            f"설명하지 않고 짧거나 얼버무림({length}자 이내)"
        )
        first = follows[0]
        return [
            IntegritySignal(
                SignalCode.FOLLOWUP_DROP,
                detail,
                WEIGHTS[SignalCode.FOLLOWUP_DROP],
                first.key,
                at_ms=first.onset_at or first.origin,
            )
        ]

    @staticmethod
    def _tap_miss(
        tap: TapResult | None, assessment: QuestionAssessment | None
    ) -> list[IntegritySignal]:
        if tap is None or tap.is_correct or assessment is None:
            return []
        strong = (
            assessment.verdict is Verdict.UNDERSTOOD or assessment.main_coverage >= STRONG_COVERAGE
        )
        if not strong:
            return []
        what = "시간 초과" if tap.timed_out else "다른 위치를 고름"
        detail = f"말로는 잘 설명했지만 탭 과제 {what} ({_sec(tap.elapsed_ms)})"
        return [IntegritySignal(SignalCode.TAP_MISS, detail, WEIGHTS[SignalCode.TAP_MISS])]

    @staticmethod
    def _rerecorded(item: QuestionProgress) -> list[IntegritySignal]:
        signals = []
        for turn in item.turns:
            if len(turn.attempts) > 1:
                detail = f"{_turn_label(item, turn)} 재녹음 — 질문을 이미 본 뒤 다시 녹음(두 녹음 모두 보관)"
                latest = turn.latest
                signals.append(
                    IntegritySignal(
                        SignalCode.RERECORDED,
                        detail,
                        WEIGHTS[SignalCode.RERECORDED],
                        turn.id,
                        at_ms=latest.telemetry.origin_ms if latest else None,
                    )
                )
        return signals
