"""확인 신호 분석기 — 특히 공정성(느리게 말하는 학생이 불리해지지 않는지)을 확인한다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from app.application.ports import IntegrityContext
from app.domain.answer import AnswerChannel, ClientTelemetry, VisibilityEvent
from app.domain.assessment import QuestionAssessment, Verdict
from app.domain.integrity import IntegrityReport, SignalCode
from app.domain.session import Session
from app.infrastructure.integrity.rules import RuleBasedIntegrityAnalyzer, find_question_echo
from app.infrastructure.integrity.style import RuleBasedStyleDetector
from tests.conftest import make_session

NOW = datetime(2026, 11, 24, tzinfo=UTC)

SPOKEN = "음, 딕셔너리는 해시라서요, 키로 바로 찾을 수 있어요. 리스트면 하나씩 봐야 하거든요."
SPOKEN_FOLLOW = (
    "어… 그러니까 단어를 넣으면 해시값으로 위치를 바로 계산해서요, 처음부터 안 봐도 돼요."
)
WRITTEN = (
    "딕셔너리는 해시 테이블 기반이므로 평균 O(1)에 조회할 수 있습니다. "
    "첫째, 키를 통해 값에 직접 접근할 수 있습니다. 둘째, 리스트는 순차 탐색이 필요합니다. "
    "따라서 단어 빈도 계산에는 딕셔너리가 적절합니다."
)


def natural(
    onset: int, *, pauses: int = 900, segments: int = 5, seg_len: int = 2_000
) -> ClientTelemetry:
    """말하다 쉬다 하는 발화: 질문 표시 0ms, onset 이후 segments개 구간."""
    spans = []
    cursor = onset
    for _ in range(segments):
        spans.append((cursor, cursor + seg_len))
        cursor += seg_len + pauses
    return ClientTelemetry(
        shown_at_ms=0, record_started_ms=30, speech_onset_ms=onset, speech_segments=tuple(spans)
    )


def read_aloud(onset: int) -> ClientTelemetry:
    """긴 침묵 뒤 거의 쉬지 않고 읽어 내려감."""
    spans = []
    cursor = onset
    for _ in range(5):
        spans.append((cursor, cursor + 4_000))
        cursor += 4_100
    return ClientTelemetry(
        shown_at_ms=0, record_started_ms=30, speech_onset_ms=onset, speech_segments=tuple(spans)
    )


@dataclass
class Turnplan:
    text: str
    telemetry: ClientTelemetry
    duration: float = 20.0


def play(session: Session, plan: dict[str, tuple[Turnplan, Turnplan]]) -> Session:
    for qid, (main, follow) in plan.items():
        _, f = session.record_turn_answer(
            qid,
            f"{qid}-t1",
            transcript=main.text,
            duration_sec=main.duration,
            channel=AnswerChannel.VOICE,
            recorded_at=NOW,
            telemetry=main.telemetry,
            next_follow_up_prompt="방금 말씀하신 '해시'가 이 코드에서는 무엇을 뜻하나요?",
        )
        assert f is not None
        session.record_turn_answer(
            qid,
            f.id,
            transcript=follow.text,
            duration_sec=follow.duration,
            channel=AnswerChannel.VOICE,
            recorded_at=NOW,
            telemetry=follow.telemetry,
        )
    return session


def assessment(main: float = 1.0, follow: float = 1.0) -> QuestionAssessment:
    return QuestionAssessment(
        verdict=Verdict.UNDERSTOOD if main >= 0.99 and follow >= 0.99 else Verdict.PARTIAL,
        summary="",
        evidence_quotes=(),
        concepts_explained=(),
        concepts_missing=(),
        main_coverage=main,
        follow_up_coverage=follow,
    )


async def analyze(session: Session, **coverage: tuple[float, float]) -> IntegrityReport:
    assessments = {
        q.question.id: assessment(*coverage.get(q.question.id, (1.0, 1.0)))
        for q in session.questions
    }
    analyzer = RuleBasedIntegrityAnalyzer(RuleBasedStyleDetector())
    return await analyzer.analyze(IntegrityContext(session=session, assessments=assessments))


def codes(report: IntegrityReport, qid: str | None = None) -> set[SignalCode]:
    signals = report.for_question(qid) if qid else report.all_signals
    return {s.code for s in signals}


async def test_honest_student_has_no_signals() -> None:
    session = play(
        make_session(),
        {
            q: (Turnplan(SPOKEN, natural(1_500)), Turnplan(SPOKEN_FOLLOW, natural(1_200)))
            for q in ("q1", "q2", "q3")
        },
    )
    report = await analyze(session)
    assert report.all_signals == ()
    assert not report.needs_check


async def test_relayed_pattern_needs_check() -> None:
    plan = {
        q: (
            Turnplan(WRITTEN, read_aloud(11_400), 30.0),
            Turnplan("아… 그건 잘 모르겠어요.", natural(2_000, segments=2)),
        )
        for q in ("q1", "q2", "q3")
    }
    session = play(make_session(), plan)
    report = await analyze(session, q1=(1.0, 0.0), q2=(1.0, 0.0), q3=(1.0, 0.0))
    found = codes(report, "q1")
    assert {
        SignalCode.SLOW_ONSET,
        SignalCode.FLUENT_AFTER_SILENCE,
        SignalCode.WRITTEN_STYLE,
        SignalCode.FOLLOWUP_DROP,
    } <= found
    assert report.needs_check
    slow = next(s for s in report.for_question("q1") if s.code is SignalCode.SLOW_ONSET)
    assert "질문 후 11.4초 침묵" in slow.detail_ko
    assert all("부정" not in s.detail_ko and "cheat" not in s.detail_ko for s in report.all_signals)


async def test_a_narrower_follow_up_answer_is_normal_not_a_signal() -> None:
    """꼬리질문은 좁은 것 하나를 묻는다: 기대 개념을 덜 다뤘다고 신호가 되지 않는다."""
    honest = {
        q: (Turnplan(SPOKEN, natural(1_500)), Turnplan(SPOKEN_FOLLOW, natural(1_200)))
        for q in ("q1", "q2", "q3")
    }
    session = play(make_session(), honest)
    # 본 답변 100% → 꼬리 답변 33%·0%: 답은 제대로 했다(얼버무리지 않았다)
    report = await analyze(session, q1=(1.0, 0.33), q2=(1.0, 0.0), q3=(0.67, 0.0))
    assert SignalCode.FOLLOWUP_DROP not in codes(report) and report.all_signals == ()


async def test_follow_up_drop_needs_an_empty_answer_after_a_strong_one() -> None:
    def plan(follow: str) -> dict[str, tuple[Turnplan, Turnplan]]:
        return {
            q: (Turnplan(SPOKEN, natural(1_500)), Turnplan(follow, natural(1_200)))
            for q in ("q1", "q2", "q3")
        }

    vague = await analyze(play(make_session(), plan("음… 그건 잘 모르겠어요.")), q1=(1.0, 0.0))
    (signal,) = [s for s in vague.for_question("q1") if s.code is SignalCode.FOLLOWUP_DROP]
    assert "100%" in signal.detail_ko and "얼버무림" in signal.detail_ko
    assert SignalCode.FOLLOWUP_DROP not in codes(vague, "q2")  # 꼬리 답변이 개념을 다뤘으면 아니다
    weak_main = await analyze(play(make_session(), plan("몰라요.")), q1=(0.33, 0.0))
    assert SignalCode.FOLLOWUP_DROP not in codes(
        weak_main, "q1"
    )  # 본 답변도 약했으면 '줄어든' 게 아니다
    assert not vague.needs_check  # 신호 하나로는 아무것도 권하지 않는다


async def test_fairness_slow_but_disfluent_speaker_is_not_flagged() -> None:
    """한 번 오래 생각하고 더듬더듬 말한 학생: slow_onset 하나뿐 → 확인 권장 아님."""
    plan = {
        "q1": (
            Turnplan(SPOKEN, natural(12_000, pauses=2_500, segments=4, seg_len=1_500)),
            Turnplan(SPOKEN_FOLLOW, natural(2_500, pauses=1_800)),
        ),
        "q2": (
            Turnplan(SPOKEN, natural(3_000, pauses=1_500)),
            Turnplan(SPOKEN_FOLLOW, natural(2_800, pauses=1_600)),
        ),
        "q3": (
            Turnplan(SPOKEN, natural(3_200, pauses=1_700)),
            Turnplan(SPOKEN_FOLLOW, natural(2_600, pauses=1_500)),
        ),
    }
    report = await analyze(play(make_session(), plan))
    assert codes(report) == {SignalCode.SLOW_ONSET}
    assert not report.needs_check


async def test_fairness_consistently_slow_speaker_gets_no_slow_onset() -> None:
    """원래 모든 답을 10초 넘게 생각하고 시작하는 학생은 본인 평소와 같으므로 신호가 없다."""
    plan = {
        q: (
            Turnplan(SPOKEN, natural(10_500, pauses=2_000)),
            Turnplan(SPOKEN_FOLLOW, natural(9_800, pauses=2_200)),
        )
        for q in ("q1", "q2", "q3")
    }
    report = await analyze(play(make_session(), plan))
    assert SignalCode.SLOW_ONSET not in codes(report)
    assert not report.needs_check


async def test_left_app_and_tap_miss_and_rerecord() -> None:
    session = make_session()
    hidden = ClientTelemetry(
        shown_at_ms=0,
        record_started_ms=20,
        speech_onset_ms=1_500,
        speech_segments=((1_500, 4_000), (5_000, 8_000)),
        visibility_events=(VisibilityEvent("hidden", 2_000), VisibilityEvent("visible", 4_500)),
    )
    # q1: 본 답변 재녹음 1회
    session.record_turn_answer(
        "q1", "q1-t1", transcript="잡음", duration_sec=5, channel=AnswerChannel.VOICE,
        recorded_at=NOW, next_follow_up_prompt="f",
    )  # fmt: skip
    play(
        session,
        {
            "q1": (Turnplan(SPOKEN, natural(1_500)), Turnplan(SPOKEN_FOLLOW, hidden)),
        },
    )
    tap_task = session.progress("q1").question.tap_task
    wrong = next(c.id for c in tap_task.choices if c.id not in tap_task.correct)
    session.record_tap("q1", (wrong,), 3_000)
    report = await analyze(session)
    found = codes(report, "q1")
    assert {SignalCode.LEFT_APP, SignalCode.TAP_MISS, SignalCode.RERECORDED} <= found
    left = next(s for s in report.all_signals if s.code is SignalCode.LEFT_APP)
    assert "1회 화면 이탈(총 2.5초)" in left.detail_ko


async def test_rerecord_alone_with_one_other_signal_does_not_need_check() -> None:
    """재녹음은 기술 문제로도 흔해 참고용이다: 재녹음 + 신호 1개 → 확인 권장 아님."""
    session = make_session()
    session.record_turn_answer(
        "q1", "q1-t1", transcript="잡음", duration_sec=5, channel=AnswerChannel.VOICE,
        recorded_at=NOW, next_follow_up_prompt="f",
    )  # fmt: skip
    plan = {
        "q1": (
            Turnplan(SPOKEN, natural(12_000, pauses=2_500, segments=4, seg_len=1_500)),
            Turnplan(SPOKEN_FOLLOW, natural(2_000)),
        ),
        "q2": (Turnplan(SPOKEN, natural(2_000)), Turnplan(SPOKEN_FOLLOW, natural(2_000))),
        "q3": (Turnplan(SPOKEN, natural(2_000)), Turnplan(SPOKEN_FOLLOW, natural(2_000))),
    }
    report = await analyze(play(session, plan))
    assert codes(report) == {SignalCode.SLOW_ONSET, SignalCode.RERECORDED}
    assert not report.needs_check


class TestQuestionEcho:
    PROMPT = "23번째 줄에서 리스트 대신 딕셔너리를 쓴 이유는 무엇인가요?"

    def test_reading_the_question_aloud_is_detected(self) -> None:
        transcript = (
            "23번째 줄에서 리스트 대신 딕셔너리를 쓴 이유는 무엇인가요. "
            "딕셔너리는 해시 테이블 기반이므로 평균 상수 시간에 조회할 수 있습니다."
        )
        match = find_question_echo(transcript, self.PROMPT)
        assert match is not None
        assert match.ratio >= 0.9
        assert match.start_fraction < 0.1

    @pytest.mark.parametrize(
        "transcript",
        [
            "딕셔너리를 쓴 이유는요, 단어를 찾을 때 해시로 바로 찾을 수 있어서예요.",
            "음 리스트 대신 쓴 건데요, 리스트는 처음부터 하나씩 봐야 해서 느려요.",
            "23번째 줄은요 그냥 빨라서요",
        ],
    )
    def test_repeating_a_short_keyword_is_not_an_echo(self, transcript: str) -> None:
        assert find_question_echo(transcript, self.PROMPT) is None

    async def test_echo_signal_carries_time_span(self) -> None:
        session = make_session()
        prompt = session.progress("q1").question.prompt
        transcript = f"{prompt} 음 그건요 해시로 바로 찾을 수 있어서 그렇게 했어요 리스트는 하나씩 봐야 하니까요"
        telemetry = ClientTelemetry(
            shown_at_ms=0,
            record_started_ms=10,
            speech_onset_ms=2_000,
            speech_segments=((2_000, 7_000), (8_000, 14_000)),
        )
        play(
            session,
            {"q1": (Turnplan(transcript, telemetry), Turnplan(SPOKEN_FOLLOW, natural(1_500)))},
        )
        report = await analyze(session)
        echo = next(s for s in report.all_signals if s.code is SignalCode.QUESTION_ECHO)
        assert echo.detail_ko.startswith("답변 앞부분에서 질문 문장을 그대로 읽음 (0:02–0:0")
