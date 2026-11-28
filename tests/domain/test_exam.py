from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.domain.answer import ClientTelemetry, InterjectionShown
from app.domain.errors import (
    InvalidObservationError,
    InvalidTelemetryError,
    PairingTokenInvalidError,
)
from app.domain.exam import (
    ChannelKind,
    ChannelPresence,
    ChannelStatus,
    ExamMode,
    Observation,
    ObservationKind,
    PairToken,
    ScreenSurface,
)
from app.domain.question import InterjectionDraft, Question
from tests.conftest import load_sample, seeded_generator

NOW = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


def test_channel_states_follow_freshness_and_required_channels() -> None:
    presence = ChannelPresence(
        last_seen={
            ChannelKind.SCREEN: NOW - timedelta(seconds=3),
            ChannelKind.WEBCAM: NOW - timedelta(seconds=30),
        },
        screen_surface=ScreenSurface.MONITOR,
    )
    states = presence.states(ExamMode.PC_SIDE_CAMERA, NOW)
    assert states[ChannelKind.SCREEN].status is ChannelStatus.CONNECTED
    assert states[ChannelKind.WEBCAM].status is ChannelStatus.MISSING  # 오래됨
    assert states[ChannelKind.SIDE_CAMERA].status is ChannelStatus.MISSING  # 한 번도 안 옴
    assert all(s.required for s in states.values())
    assert not any(s.required for s in presence.states(ExamMode.VOICE_ONLY, NOW).values())


def test_sharing_only_a_window_counts_as_missing_screen() -> None:
    presence = ChannelPresence(
        last_seen={ChannelKind.SCREEN: NOW}, screen_surface=ScreenSurface.WINDOW
    )
    assert presence.states(ExamMode.PC_SIDE_CAMERA, NOW)[ChannelKind.SCREEN].status is (
        ChannelStatus.MISSING
    )


def test_pair_token_expires() -> None:
    token = PairToken(token="t", session_id="s", expires_at=NOW)
    token.ensure_usable(NOW)
    with pytest.raises(PairingTokenInvalidError):
        token.ensure_usable(NOW + timedelta(seconds=1))


def test_observation_validation() -> None:
    Observation(ChannelKind.SIDE_CAMERA, 10, ObservationKind.SECOND_DEVICE, "휴대폰")
    with pytest.raises(InvalidObservationError):
        Observation(ChannelKind.WEBCAM, -1, ObservationKind.FACE_MISSING)
    with pytest.raises(InvalidObservationError):
        Observation(ChannelKind.WEBCAM, 1, ObservationKind.FACE_MISSING, "x" * 201)


def test_interjection_ids_are_derived_from_question() -> None:
    draft = seeded_generator().generate_sync(load_sample("word-count"), 3)[0]
    question = Question.from_draft(draft, question_id="q9", order=1)
    assert [i.id for i in question.interjections][:2] == ["q9-i1", "q9-i2"]
    assert 2 <= len(question.interjections) <= 4
    assert isinstance(draft.interjections[0], InterjectionDraft)


def test_interjection_telemetry_is_validated() -> None:
    ClientTelemetry(interjections_shown=(InterjectionShown("q1-i1", 5),))
    with pytest.raises(InvalidTelemetryError):
        ClientTelemetry(interjections_shown=(InterjectionShown("", 5),))
