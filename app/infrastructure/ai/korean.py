"""한국어 문장 다루기 도우미(조사 선택, 문장 분리, 키워드 매칭)."""

from __future__ import annotations

import re

_DIGIT_HAS_BATCHIM = {"0": True, "1": True, "2": False, "3": True, "4": False, "5": False,
                      "6": True, "7": True, "8": True, "9": False}  # fmt: skip
_LATIN_HAS_BATCHIM = frozenset("lmnpk")  # 영어 끝소리를 한글로 읽었을 때 받침이 생기는 글자


def _has_batchim(word: str) -> bool:
    for ch in reversed(word):
        if "가" <= ch <= "힣":
            return (ord(ch) - ord("가")) % 28 != 0
        if ch.isdigit():
            return _DIGIT_HAS_BATCHIM[ch]
        if ch.isalpha():
            if word.lower().endswith("ng"):
                return True
            return ch.lower() in _LATIN_HAS_BATCHIM
    return False


def josa(word: str, with_batchim: str, without_batchim: str) -> str:
    """word 뒤에 붙일 조사를 고른다. josa("해시", "이", "가") → "가"."""
    return with_batchim if _has_batchim(word) else without_batchim


_SENTENCE_SPLIT = re.compile(r"(?<=[.?!…])\s+|(?<=요)\s+|(?<=다)\s+|(?<=죠)\s+")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s.strip()]


def compact(text: str) -> str:
    """공백·문장 부호를 없애고 소문자로 — 띄어쓰기가 달라도 맞춰 보기 위해."""
    return re.sub(r"[\s\W_]+", "", text.lower())


def mentions(text: str, keyword: str) -> bool:
    return compact(keyword) in compact(text) if compact(keyword) else False


HEDGES = ("그냥", "빨라서", "잘 모르", "모르겠", "아마", "그런 것 같", "글쎄", "대충", "뭐랄까")


def is_vague(text: str, min_chars: int = 25) -> bool:
    """짧거나 얼버무리는 답인가."""
    stripped = text.strip()
    if len(compact(stripped)) < min_chars:
        return True
    return any(h in stripped for h in HEDGES) and len(compact(stripped)) < min_chars * 2


_KIND_WORDS = re.compile(r"표|그림|문단|줄|제목|그래프|풀이|메모|답")


def spoken_label(label: str) -> str:
    """문장에 넣을 위치 이름: "1쪽 표 2 · 간호진단" → "1쪽 표 2",
    "2번 슬라이드 · 매출 그래프" → "2번 슬라이드의 매출 그래프"(앞부분만으로는 어딘지 모를 때)."""
    head, _, tail = label.partition(" · ")
    head, tail = head.strip(), tail.strip()
    if not tail or _KIND_WORDS.search(head):
        return head or label
    return f"{head}의 {tail}"
