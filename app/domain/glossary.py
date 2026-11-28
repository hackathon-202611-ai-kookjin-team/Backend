"""용어집: 음성 인식이 코드 용어를 잘못 듣는 문제를 줄이기 위한 도구.

1) 제출물에서 식별자·핵심 용어를 뽑아 음성 인식 힌트로 넘기고,
2) 인식 결과에서 띄어 쓰거나 대소문자가 뭉개진 식별자를 원래 표기로 되돌린다.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from app.domain.submission import MaterialKind, Submission

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_KOREAN_WORD = re.compile(r"[가-힣]{2,}")
_CAMEL_SPLIT = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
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
_STOPWORDS = frozenset(
    {
        # 파이썬/JS 공통 예약어·흔한 단어 (힌트 가치가 낮다)
        "def", "return", "import", "from", "class", "for", "while", "if", "elif", "else",
        "try", "except", "finally", "with", "as", "pass", "break", "continue", "and", "or",
        "not", "None", "True", "False", "self", "in", "is", "lambda", "yield", "const",
        "let", "var", "function", "new", "this", "null", "undefined", "true", "false",
        "the", "int", "str", "print", "len", "range", "public", "private",
        "static", "void", "async", "await", "export", "default",
    }
)  # fmt: skip
_KOREAN_STOPWORDS = frozenset(
    {"그리고", "그러나", "하지만", "따라서", "이러한", "그러므로", "있다", "없다", "한다", "된다",
     "것이다", "있는", "하는", "되는", "위해", "대한", "통해", "또한", "때문"}
)  # fmt: skip

GLOSSARY_MAX_TERMS = 60


def strip_korean_particle(word: str) -> str:
    """'딕셔너리를' → '딕셔너리' 처럼 끝의 조사를 한 번 떼어 낸다."""
    for particle in _KOREAN_PARTICLES:
        if word.endswith(particle) and len(word) - len(particle) >= 2:
            return word[: -len(particle)]
    return word


def _identifier_parts(term: str) -> list[str]:
    parts: list[str] = []
    for piece in re.split(r"[_\-]+", term):
        parts.extend(p for p in _CAMEL_SPLIT.split(piece) if p)
    return parts


@dataclass(frozen=True, slots=True)
class Glossary:
    terms: tuple[str, ...]

    @classmethod
    def empty(cls) -> Glossary:
        return cls(terms=())

    @classmethod
    def from_submission(cls, submission: Submission, limit: int = GLOSSARY_MAX_TERMS) -> Glossary:
        counter: Counter[str] = Counter()
        if submission.material is MaterialKind.CODE:
            for chunk in submission.code_chunks:
                for line in chunk.lines:
                    for match in _IDENTIFIER.findall(line):
                        if match not in _STOPWORDS:
                            counter[match] += 1
                for part in re.split(r"[/.]", chunk.path):
                    if len(part) >= 3 and part not in _STOPWORDS:
                        counter[part] += 1
        else:
            texts = [doc.text for doc in submission.document_chunks]
            texts += [block.text for block in submission.page_blocks]
            for text in texts:
                for word in _KOREAN_WORD.findall(text):
                    stem = strip_korean_particle(word)
                    if stem not in _KOREAN_STOPWORDS:
                        counter[stem] += 1
                for match in _IDENTIFIER.findall(text):
                    counter[match] += 2  # 글 속 영문 용어는 잘못 들리기 쉬워 가중치를 준다
        ranked = [term for term, _ in counter.most_common() if counter[term] >= 1]
        return cls(terms=tuple(ranked[:limit]))

    def as_prompt(self, max_chars: int = 800) -> str:
        """음성 인식 API의 prompt 힌트 문자열."""
        text = ", ".join(self.terms)
        return text[:max_chars]

    def normalize(self, transcript: str) -> str:
        """전사본을 정리한다.

        - 연속 공백 정리
        - 'word count' / 'Word_Count' / 'wordcount' → 'word_count' 처럼
          용어집 식별자를 원래 표기로 복원 (여러 단어로 이루어진 식별자만 대상)
        """
        text = re.sub(r"\s+", " ", transcript).strip()
        for term in sorted(self.terms, key=len, reverse=True):
            parts = _identifier_parts(term)
            if len(parts) < 2 or not all(p.isascii() for p in parts):
                continue
            pattern = r"\b" + r"[\s_\-]*".join(re.escape(p) for p in parts) + r"\b"
            text = re.sub(pattern, term, text, flags=re.IGNORECASE)
        return text
