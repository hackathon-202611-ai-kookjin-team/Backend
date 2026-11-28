"""형태소 분석 없이 명사처럼 보이는 낱말을 뽑는 거친 도구(탭 과제·꼬리질문 소재용)."""

from __future__ import annotations

import re

from app.domain.glossary import strip_korean_particle

_KOREAN_TERM = re.compile(r"[가-힣A-Za-z]{2,}")
_DOC_STOPWORDS = frozenset(
    {"그리고", "그러나", "하지만", "따라서", "이러한", "그러므로", "있다", "없다", "한다", "된다",
     "있는", "하는", "되는", "위해", "대한", "통해", "또한", "때문", "때문이다", "것이다", "수",
     "본", "이", "그", "더", "다른", "같은", "결과", "가능성", "필요", "경우", "보고서", "우리",
     "특히", "다만", "즉", "결론적으로", "동안", "함께", "대상", "이상", "미만", "평균", "만으로"}
)  # fmt: skip
# 명사가 아닐 가능성이 높은 어미(동사·형용사·부사형). 거친 근사지만 탭 과제 단서로는 충분하다.
_VERBAL_ENDINGS = ("다", "고", "지", "게", "서", "며", "는", "은", "던", "었", "였", "한", "된",
                   "할", "될", "까", "니", "요", "데", "듯", "도록", "려", "러", "자", "운", "인",
                   "록", "히", "이", "와", "과", "나", "야", "하면", "되면", "으면", "기", "적",
                   "일", "난", "린", "진", "간", "친", "킨", "했", "될까")  # fmt: skip
_EXTRA_PARTICLES = ("이나", "이라는", "라는", "에는", "에도", "으로도", "만으로", "만")


def noun_like_terms(text: str) -> list[str]:
    """형태소 분석 없이 명사처럼 보이는 낱말을 거칠게 뽑는다(조사·용언 어미 제거)."""
    terms: list[str] = []
    for word in _KOREAN_TERM.findall(text):
        stem = strip_korean_particle(word)
        for particle in _EXTRA_PARTICLES:
            if stem.endswith(particle) and len(stem) - len(particle) >= 2:
                stem = stem[: -len(particle)]
                break
        if len(stem) < 2 or stem in _DOC_STOPWORDS:
            continue
        if stem.isascii() or not stem.endswith(_VERBAL_ENDINGS):
            terms.append(stem)
    return terms
