"""읽어 주기(음성 합성)에 넘기기 전의 글 다듬기와, 만든 MP3의 길이 재기.

읽는 말은 질문 문장 그대로다 — 낱말을 더하거나 빼지 않는다. 다만 몇몇 기호는 합성기가 엉뚱하게 읽어
(실측: "dy/dx"를 "dy분의 dx"로 — 뜻이 뒤집힌다) 소리 내는 방식만 정해 준다. 화면의 글은 바뀌지 않는다.
"""

from __future__ import annotations

import re

NORMALIZER_VERSION = "1"

_DERIVATIVE = re.compile(r"(?<![A-Za-z])d([A-Za-z])\s*/\s*d([A-Za-z])(?![A-Za-z])")
_RANGE = re.compile(r"(?<=\d)\s*[~～]\s*(?=\d)")
_IDENTIFIER_UNDERSCORE = re.compile(r"(?<=[A-Za-z0-9])_+(?=[A-Za-z0-9])")
_POWER = re.compile(r"([²³])(를|가|는|와|로)?")
_POWER_WORDS = {"²": "제곱", "³": "세제곱"}
# "제곱"은 받침으로 끝나므로 뒤의 조사를 맞춘다("y²를" → "y 제곱을")
_AFTER_CONSONANT = {"를": "을", "가": "이", "는": "은", "와": "과", "로": "으로"}
_SYMBOLS = {"→": "에서 ", "×": " 곱하기 ", "÷": " 나누기 ", "−": "-"}


def _power(match: re.Match[str]) -> str:
    particle = match.group(2) or ""
    return f" {_POWER_WORDS[match.group(1)]}{_AFTER_CONSONANT.get(particle, particle)}"


def for_speech(text: str) -> str:
    """소리 내어 읽을 글. 뜻은 그대로 두고 기호의 읽는 법만 정한다."""
    spoken = _DERIVATIVE.sub(r"d\1 d\2", text)  # dy/dx → "dy dx"(디와이 디엑스)
    spoken = _RANGE.sub("에서 ", spoken)  # 36.5~37.5 → "36.5에서 37.5"
    spoken = _IDENTIFIER_UNDERSCORE.sub(" ", spoken)  # count_words → "count words"
    spoken = _POWER.sub(_power, spoken)  # y²를 → "y 제곱을"
    for mark, word in _SYMBOLS.items():
        spoken = spoken.replace(mark, word)
    return " ".join(spoken.split())


# ── MP3 길이 ─────────────────────────────────────────────────────────────
_BITRATES = {
    # (MPEG 버전 묶음, 레이어) → kbps 표(인덱스 1~14)
    (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def mp3_duration_ms(data: bytes) -> int | None:
    """MP3(레이어 3) 프레임 머리를 따라가며 길이를 잰다. 알아볼 수 없으면 None(길이는 꼭 필요하지 않다)."""
    pos = 0
    if data[:3] == b"ID3" and len(data) > 10:  # ID3v2 꼬리표 건너뛰기(크기는 7비트씩)
        size = (data[6] << 21) | (data[7] << 14) | (data[8] << 7) | data[9]
        pos = 10 + size
    total = 0.0
    frames = 0
    end = len(data) - 4
    while pos < end:
        if data[pos] != 0xFF or (data[pos + 1] & 0xE0) != 0xE0:
            pos += 1
            continue
        version_bits = (data[pos + 1] >> 3) & 0x3  # 3 = MPEG1, 2 = MPEG2, 0 = MPEG2.5
        layer_bits = (data[pos + 1] >> 1) & 0x3  # 1 = 레이어 3
        bitrate_index = (data[pos + 2] >> 4) & 0xF
        rate_index = (data[pos + 2] >> 2) & 0x3
        padding = (data[pos + 2] >> 1) & 0x1
        if version_bits == 1 or layer_bits != 1 or bitrate_index in (0, 15) or rate_index == 3:
            pos += 1
            continue
        mpeg1 = version_bits == 3
        bitrate = _BITRATES[(1 if mpeg1 else 2, 3)][bitrate_index] * 1000
        sample_rate = _SAMPLE_RATES[version_bits][rate_index]
        samples = 1152 if mpeg1 else 576
        length = (144 if mpeg1 else 72) * bitrate // sample_rate + padding
        if length < 4:
            pos += 1
            continue
        total += samples / sample_rate
        frames += 1
        pos += length
    return round(total * 1000) if frames else None
