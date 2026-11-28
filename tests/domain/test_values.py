from __future__ import annotations

import pytest

from app.domain.answer import ClientTelemetry, VisibilityEvent
from app.domain.errors import AnchorNotFoundError, InvalidTelemetryError
from app.domain.glossary import Glossary
from app.domain.question import clamp_topic
from tests.conftest import load_sample


class TestTelemetry:
    def test_derived_measures(self) -> None:
        t = ClientTelemetry(
            shown_at_ms=1_000,
            record_started_ms=1_050,
            speech_onset_ms=4_000,
            speech_segments=((4_000, 6_000), (7_000, 9_000)),
            visibility_events=(
                VisibilityEvent("hidden", 5_000),
                VisibilityEvent("visible", 6_500),
            ),
        )
        assert t.onset_latency_ms == 3_000
        assert t.speech_ms == 4_000
        assert t.internal_pauses_ms == [1_000]
        assert t.pause_ratio == pytest.approx(0.2)
        assert t.hidden_intervals() == [(5_000, 6_500)]

    def test_onset_falls_back_to_first_segment(self) -> None:
        t = ClientTelemetry(shown_at_ms=0, speech_segments=((2_500, 3_000),))
        assert t.onset_latency_ms == 2_500

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"shown_at_ms": -1},
            {"speech_segments": ((5, 1),)},
            {"speech_segments": ((0, 10), (5, 20))},
            {"visibility_events": (VisibilityEvent("blur", 1),)},
        ],
    )
    def test_invalid_values_are_rejected(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(InvalidTelemetryError):
            ClientTelemetry(**kwargs)  # type: ignore[arg-type]


class TestSubmissionAnchors:
    def test_code_anchor_snippet_has_context(self) -> None:
        submission = load_sample("word-count")
        anchor = submission.resolve_code_anchor("word_count.py", 23, 23)
        assert anchor.short_label() == "23행"
        assert [line.number for line in anchor.snippet] == list(range(15, 32))
        top = submission.resolve_code_anchor("word_count.py", 2, 2)
        assert top.snippet[0].number == 1  # 파일 시작에서 잘림
        last = submission.code_chunks[0].last_line
        bottom = submission.resolve_code_anchor("word_count.py", last, last)
        assert bottom.snippet[-1].number == last  # 파일 끝에서 잘림
        assert bottom.highlight_line == last
        assert "counts = {}" in next(x.text for x in anchor.snippet if x.number == 23)

    def test_nonexistent_locations_are_rejected(self) -> None:
        submission = load_sample("word-count")
        with pytest.raises(AnchorNotFoundError):
            submission.resolve_code_anchor("word_count.py", 999, 1000)
        with pytest.raises(AnchorNotFoundError):
            submission.resolve_code_anchor("other.py", 1, 1)
        document = load_sample("sleep-report")
        assert document.resolve_document_anchor(1, 3).short_label() == "1쪽 3문단"
        with pytest.raises(AnchorNotFoundError):
            document.resolve_document_anchor(9, 1)


class TestGlossary:
    def test_extracts_identifiers_from_code(self) -> None:
        glossary = Glossary.from_submission(load_sample("word-count"))
        assert "counts" in glossary.terms
        assert "count_words" in glossary.terms
        assert "def" not in glossary.terms

    def test_normalizes_spoken_identifiers(self) -> None:
        glossary = Glossary(terms=("count_words", "top_n"))
        text = "음  Count Words 함수에서   top n 을 불러요"
        assert glossary.normalize(text) == "음 count_words 함수에서 top_n 을 불러요"


def test_topic_is_clamped_to_fifteen_chars() -> None:
    assert clamp_topic("딕셔너리를 쓴 이유") == "딕셔너리를 쓴 이유"
    assert len(clamp_topic("아주 아주 길고 긴 질문 주제 문장입니다")) <= 15
