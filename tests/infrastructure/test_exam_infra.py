"""원격 시험 저장소·끼어들기 생성·증거 구간 병합."""

from __future__ import annotations

from datetime import UTC, datetime

from app.application.use_cases.evidence import merge_windows
from app.domain.exam import ChannelKind, Frame, PairToken
from app.domain.glossary import Glossary
from app.domain.integrity import IntegritySignal, SignalCode
from app.domain.question import Concept
from app.infrastructure.ai.interjections import build_interjections
from app.infrastructure.exam_stores import InMemoryFrameStore, InMemoryPairingStore
from tests.conftest import load_sample

NOW = datetime(2026, 11, 24, tzinfo=UTC)


def frame(i: int, at: int, channel: ChannelKind = ChannelKind.SCREEN) -> Frame:
    return Frame(f"f{i}", "s1", channel, at, NOW, "image/jpeg", b"jpg")


def test_frame_ring_buffer_evicts_oldest() -> None:
    store = InMemoryFrameStore(capacity_per_channel=3)
    for i in range(5):
        store.put(frame(i, i * 1000))
    store.put(frame(99, 500, ChannelKind.WEBCAM))
    assert store.get("f0") is None and store.get("f1") is None
    assert [f.id for f in store.between("s1", ChannelKind.SCREEN, 0, 10_000)] == ["f2", "f3", "f4"]
    assert [f.id for f in store.between("s1", ChannelKind.WEBCAM, 0, 1_000)] == ["f99"]
    assert store.between("s1", ChannelKind.SCREEN, 2_500, 3_500)[0].id == "f3"


def test_pair_token_can_be_taken_only_once() -> None:
    store = InMemoryPairingStore()
    store.save_token(PairToken("tok", "s1", NOW))
    assert store.take_token("tok") is not None
    assert store.take_token("tok") is None


def test_interjections_use_aliases_and_anchor_identifiers() -> None:
    submission = load_sample("word-count")
    anchor = submission.resolve_code_anchor("word_count.py", 23, 23)
    concepts = (
        Concept("해시 조회", ("해시", "바로 찾")),
        Concept("리스트 비교", ("리스트", "하나씩")),
    )
    drafts = build_interjections(anchor, concepts, Glossary.from_submission(submission))
    assert 2 <= len(drafts) <= 4
    assert drafts[0].trigger_terms[:2] == ("해시", "hash")
    assert "'해시'가 23행에서" in drafts[0].prompt
    assert any("counts" in d.trigger_terms for d in drafts)
    assert all("바로 찾" not in d.trigger_terms for d in drafts)


def test_interjections_for_documents_use_document_wording() -> None:
    submission = load_sample("sleep-report")
    anchor = submission.resolve_document_anchor(1, 3)
    drafts = build_interjections(
        anchor,
        (Concept("기억", ("기억",)), Concept("해마", ("해마",))),
        Glossary.from_submission(submission),
    )
    assert len(drafts) >= 2
    assert "표시한 문단" in drafts[0].prompt and "1쪽 3문단" not in drafts[0].prompt
    assert "동작" not in " ".join(d.prompt for d in drafts)


def test_evidence_windows_merge_overlapping_moments() -> None:
    signals = [
        IntegritySignal(SignalCode.SECOND_DEVICE, "", 2.0, at_ms=100_000),
        IntegritySignal(SignalCode.GAZE_OFF_WHILE_SPEAKING, "", 1.0, at_ms=105_000),
        IntegritySignal(SignalCode.SLOW_ONSET, "", 1.0, at_ms=160_000),
        IntegritySignal(SignalCode.TAP_MISS, "", 2.0),  # 시각 없음 → 구간 없음
    ]
    windows = merge_windows(signals)
    assert windows == [
        (90_000, 115_000, [SignalCode.SECOND_DEVICE, SignalCode.GAZE_OFF_WHILE_SPEAKING]),
        (150_000, 170_000, [SignalCode.SLOW_ONSET]),
    ]
