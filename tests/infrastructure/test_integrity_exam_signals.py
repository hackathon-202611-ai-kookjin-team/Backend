"""끼어들기 뒤 멈춤과 클라이언트 관찰 신호."""

from __future__ import annotations

from app.application.ports import IntegrityContext
from app.domain.answer import ClientTelemetry, InterjectionShown
from app.domain.exam import ChannelKind, Observation, ObservationKind
from app.domain.integrity import IntegrityReport, SignalCode
from app.domain.session import Session
from app.infrastructure.integrity.rules import RuleBasedIntegrityAnalyzer
from app.infrastructure.integrity.style import RuleBasedStyleDetector
from tests.conftest import make_session
from tests.infrastructure.test_integrity_signals import (
    SPOKEN,
    SPOKEN_FOLLOW,
    Turnplan,
    analyze,
    assessment,
    codes,
    natural,
    play,
)


def _with_interjection(
    session: Session, segments: tuple[tuple[int, int], ...], shown_at: int
) -> Session:
    interjection = session.progress("q1").question.interjections[0]
    telemetry = ClientTelemetry(
        shown_at_ms=0,
        record_started_ms=20,
        speech_onset_ms=segments[0][0],
        speech_segments=segments,
        interjections_shown=(InterjectionShown(interjection.id, shown_at),),
    )
    return play(
        session,
        {"q1": (Turnplan(SPOKEN, telemetry, 40.0), Turnplan(SPOKEN_FOLLOW, natural(1_500)))},
    )


async def test_stall_after_interjection_when_fluent_speech_stops() -> None:
    session = _with_interjection(
        make_session(), ((2_000, 6_000), (6_150, 12_500), (22_000, 30_000)), shown_at=12_000
    )
    report = await analyze(session)
    stall = next(s for s in report.all_signals if s.code is SignalCode.STALL_AFTER_INTERJECTION)
    assert "9.5초 멈춤" in stall.detail_ko
    assert "0:12부터" in stall.detail_ko
    assert stall.at_ms == 12_000


async def test_no_stall_for_a_student_who_always_pauses_long() -> None:
    """원래 생각하며 길게 쉬는 학생(평소 쉼 4초)은 끼어들기 뒤 9초 쉬어도 신호가 없다(본인 기준)."""
    slow_thinker = natural(2_000, pauses=4_000, segments=4, seg_len=3_000)
    plan = {
        "q2": (Turnplan(SPOKEN, slow_thinker, 40.0), Turnplan(SPOKEN_FOLLOW, slow_thinker, 25.0)),
        "q3": (Turnplan(SPOKEN, slow_thinker, 40.0), Turnplan(SPOKEN_FOLLOW, slow_thinker, 25.0)),
    }
    session = _with_interjection(
        make_session(), ((2_000, 6_000), (6_150, 12_500), (21_500, 30_000)), shown_at=12_000
    )
    report = await analyze(play(session, plan))
    assert SignalCode.STALL_AFTER_INTERJECTION not in codes(report)


async def test_no_stall_when_student_was_not_speaking_fluently_before() -> None:
    session = _with_interjection(
        make_session(), ((2_000, 3_000), (22_000, 30_000)), shown_at=12_000
    )
    report = await analyze(session)
    assert SignalCode.STALL_AFTER_INTERJECTION not in codes(report)


async def _analyze_with(observations: tuple[Observation, ...]) -> IntegrityReport:
    plan = {
        q: (Turnplan(SPOKEN, natural(1_500)), Turnplan(SPOKEN_FOLLOW, natural(1_200)))
        for q in ("q1", "q2", "q3")
    }
    session = play(make_session(), plan)
    analyzer = RuleBasedIntegrityAnalyzer(RuleBasedStyleDetector())
    return await analyzer.analyze(
        IntegrityContext(
            session=session,
            assessments={q.question.id: assessment() for q in session.questions},
            observations=observations,
        )
    )


async def test_observations_attach_to_turns_and_unplaced_become_session_signals() -> None:
    report = await _analyze_with(
        (
            Observation(
                ChannelKind.SIDE_CAMERA, 11_000, ObservationKind.SECOND_DEVICE, "휴대폰 화면"
            ),
            Observation(ChannelKind.SIDE_CAMERA, 12_000, ObservationKind.SECOND_DEVICE),
            Observation(ChannelKind.WEBCAM, 900_000, ObservationKind.FACE_MISSING),  # 답변 밖
        )
    )
    device = next(s for s in report.all_signals if s.code is SignalCode.SECOND_DEVICE)
    assert device.detail_ko == "측면 카메라 · 본 답변 0:11 외 1회 — 휴대폰 화면"
    assert device.at_ms == 11_000
    assert [s.code for s in report.session_signals] == [SignalCode.FACE_MISSING]
    assert report.needs_check  # 서로 다른 관찰 2종
    assert all("부정" not in s.detail_ko for s in report.all_signals)


async def test_single_observation_kind_alone_does_not_need_check() -> None:
    report = await _analyze_with(
        (Observation(ChannelKind.WEBCAM, 5_000, ObservationKind.GAZE_OFF_WHILE_SPEAKING),)
    )
    assert codes(report) == {SignalCode.GAZE_OFF_WHILE_SPEAKING}
    assert not report.needs_check
