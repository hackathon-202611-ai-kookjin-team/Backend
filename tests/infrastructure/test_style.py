from __future__ import annotations

from app.infrastructure.integrity.style import RuleBasedStyleDetector

detector = RuleBasedStyleDetector()


def test_written_register_scores_high_with_markers() -> None:
    text = (
        "딕셔너리는 해시 테이블 기반이므로 평균 O(1)에 조회할 수 있습니다. "
        "첫째, 키를 통해 값에 직접 접근할 수 있습니다. 둘째, 리스트는 순차 탐색이 필요합니다. "
        "따라서 단어 빈도 계산에는 딕셔너리가 적절합니다."
    )
    result = detector.assess_sync(text)
    assert result.score >= 0.8
    assert "'따라서'" in result.markers
    assert "번호 나열(첫째·둘째)" in result.markers


def test_spoken_register_scores_low() -> None:
    text = "음, 딕셔너리는 해시라서요, 바로 찾을 수 있어요. 그러니까 리스트면 하나씩 봐야 하거든요."
    assert detector.assess_sync(text).score < 0.2


def test_empty_text() -> None:
    assert detector.assess_sync("").score == 0.0
