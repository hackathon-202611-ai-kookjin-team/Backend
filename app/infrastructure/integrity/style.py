"""규칙 기반 문어체(낭독체) 판별기.

말할 때는 '~요/~죠/~거든요'로 끝나고 '음, 그러니까' 같은 군말이 섞인다.
글을 읽을 때는 '~입니다/~이다'로 끝나는 문장이 이어지고, '따라서·이므로·첫째' 같은
문어 접속 표현과 번호 나열이 나온다. 그 차이를 센다.
"""

from __future__ import annotations

import re

from app.application.ports import StyleAssessment
from app.infrastructure.ai.korean import split_sentences

_CONNECTIVES = re.compile(
    r"따라서|그러므로|이므로|하므로|므로|즉,|또한|이로 인해|이를 통해|반면에|결론적으로|요약하면|측면에서|관점에서"
)
_ENUMERATION = re.compile(r"첫째|둘째|셋째|첫 번째로|두 번째로|①|②|(?:^|\s)[1-3]\.\s")
_FORMAL_END = re.compile(r"(?:니다|이다|한다|된다|있다|없다|했다|였다|것이다)[.!]?$")
_SPOKEN_END = re.compile(r"(?:요|죠|거든|는데|잖아|어|지|네)[.!?…]?$")
_FILLERS = re.compile(r"(?:^|\s)(?:음+|어+|아+|뭐|좀|약간|그러니까|막|이제|그냥)(?=[\s,.…]|$)")


class RuleBasedStyleDetector:
    """`WrittenStyleDetector` 구현(네트워크 불필요)."""

    async def assess(self, transcript: str) -> StyleAssessment:
        return self.assess_sync(transcript)

    @staticmethod
    def assess_sync(transcript: str) -> StyleAssessment:
        sentences = split_sentences(transcript)
        if not sentences:
            return StyleAssessment(score=0.0, markers=())
        formal_flags = [bool(_FORMAL_END.search(s)) for s in sentences]
        spoken = sum(1 for s in sentences if _SPOKEN_END.search(s))
        formal = sum(formal_flags)
        longest_run = run = 0
        for flag in formal_flags:
            run = run + 1 if flag else 0
            longest_run = max(longest_run, run)
        connectives = _CONNECTIVES.findall(transcript)
        enumerations = _ENUMERATION.findall(transcript)
        fillers = _FILLERS.findall(transcript)

        formal_ratio = formal / len(sentences)
        score = (
            0.5 * formal_ratio
            + 0.1 * min(len(connectives), 3)
            + 0.1 * min(len(enumerations), 2)
            + (0.15 if longest_run >= 3 else 0.0)
            - 0.06 * min(len(fillers), 6)
            - 0.1 * min(spoken, 3) / max(1, len(sentences)) * 3
        )
        markers: list[str] = []
        for word in dict.fromkeys(c.strip(",") for c in connectives):
            markers.append(f"'{word}'")
        if enumerations:
            markers.append("번호 나열(첫째·둘째)")
        if longest_run >= 2:
            markers.append(f"'~니다/~다' 문장 {longest_run}개 연속")
        return StyleAssessment(score=round(max(0.0, min(1.0, score)), 2), markers=tuple(markers))
