"""한국어 낱말 다듬기: 끝의 조사를 떼어 낱말 비교·음성 인식 용어 힌트에 쓴다."""

from __future__ import annotations

_KOREAN_PARTICLES = (
    "에서는",
    "으로는",
    "에서",
    "으로",
    "에게",
    "까지",
    "부터",
    "보다",
    "처럼",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "의",
    "에",
    "로",
    "과",
    "와",
    "도",
    "만",
)


def strip_korean_particle(word: str) -> str:
    """'딕셔너리를' → '딕셔너리' 처럼 끝의 조사를 한 번 떼어 낸다."""
    for particle in _KOREAN_PARTICLES:
        if word.endswith(particle) and len(word) - len(particle) >= 2:
            return word[: -len(particle)]
    return word
