"""규칙 기반 "확인하고 싶은 것" 초안(체험 모드·Claude 실패 시 대체).

안내문을 문장·연결 어미로 쪼개 "설명·분석·근거·비교·평가·계획·계산" 같은 요구 동사를 찾고,
그 앞의 목적어("~을/를")로 "…을 자기 말로 설명할 수 있다" 꼴의 문장을 만든다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.domain.assignment import MAX_GOALS, MIN_GOALS
from app.infrastructure.ai.korean import josa


@dataclass(frozen=True, slots=True)
class _Verb:
    pattern: re.Pattern[str]
    template: str  # {obj}, {eul}


VERBS: tuple[_Verb, ...] = (
    _Verb(re.compile(r"비교"), "{obj}{eul} 비교해 차이를 설명할 수 있다"),
    _Verb(re.compile(r"분석|해석"), "{obj}{eul} 분석한 과정을 자기 말로 설명할 수 있다"),
    _Verb(re.compile(r"근거|제시|뒷받침"), "{obj}의 근거를 자기 말로 댈 수 있다"),
    _Verb(re.compile(r"평가|판단"), "{obj}{eul} 판단한 기준을 설명할 수 있다"),
    _Verb(re.compile(r"정하|선정|결정"), "{obj}{eul} 정한 기준을 설명할 수 있다"),
    _Verb(re.compile(r"수정"), "{obj}{eul} 고친 이유를 설명할 수 있다"),
    _Verb(re.compile(r"계획|제안|설계"), "{obj}{eul} 그렇게 세운 이유를 설명할 수 있다"),
    _Verb(re.compile(r"계산|구하|도출|증명"), "{obj}{eul} 구한 과정을 설명할 수 있다"),
    _Verb(re.compile(r"설명|서술|기술|정리|작성|논의|요약"), "{obj}{eul} 자기 말로 설명할 수 있다"),
)
# 동사로 쓰인 경우만(뒤에 "하·해·할·한·합"이 붙거나 그 자체가 동사 어간): "계획, 평가 순서로"의
# 명사 "계획"은 요구 동사가 아니다.
_VERB_ANY = re.compile(
    r"(?:(비교|분석|해석|근거|제시|뒷받침|평가|판단|선정|결정|계획|제안|수정|설계|계산|도출|"
    r"증명|설명|서술|기술|정리|작성|논의|요약)(?=하|해|할|한|합)|(정하|구하))"
    r"[가-힣]*"
)
_SENTENCE = re.compile(r"(?<=[.!?。])\s+|\n+|(?<=시오)\s*|(?<=세요)\s*|(?<=한다)\s+")
_LIST_MARK = re.compile(r"^\s*(?:[-•·*]|\(?\d+[.)]|[①-⑩]|[가-하][.)])\s*")
_DEMONSTRATIVE = re.compile(r"^(그|이|해당|각|위의|위|다음|아래)\s+")
_REASON_WORDS = frozenset({"근거", "이유", "까닭", "타당성"})
GENERIC_GOALS = (
    "과제의 핵심 내용을 자기 말로 설명할 수 있다",
    "자료를 근거로 내린 판단의 이유를 설명할 수 있다",
    "다른 방법과 비교해 지금 선택을 설명할 수 있다",
)


def _object_before(segment: str) -> str | None:
    """요구 동사 앞에서 "~을/를"로 끝나는 목적어(앞의 "~의" 수식어 포함)를 찾는다."""
    tokens = segment.split()
    index = next(
        (
            i
            for i in range(len(tokens) - 1, -1, -1)
            if re.search(r"[가-힣A-Za-z0-9][을를]$", tokens[i])
        ),
        None,
    )
    if index is None:
        return None
    words = [tokens[index][:-1]]
    j = index - 1
    while j >= 0 and len(words) < 4:
        token = tokens[j]
        linking = re.search(r"(의|적인|와|과|및)$", token)
        bare_noun = re.fullmatch(r"[가-힣A-Za-z0-9]+", token) and not re.search(
            r"[은는이가을를에로서고며면도만]$", token
        )
        if not (linking or bare_noun):
            break
        words.insert(0, token)
        j -= 1
    obj = _DEMONSTRATIVE.sub("", " ".join(words)).strip(" ,")
    return obj or None


def draft_goals(instructions: str) -> list[str]:
    goals: list[str] = []
    for raw in _SENTENCE.split(instructions):
        sentence = _LIST_MARK.sub("", raw or "").strip()
        if not sentence:
            continue
        cursor = 0
        previous: str | None = None
        for match in _VERB_ANY.finditer(sentence):
            segment = sentence[cursor : match.start()]
            cursor = match.end()
            obj = _object_before(segment)
            if obj is None:
                continue
            if obj in _REASON_WORDS and previous is not None:
                goal = f"{previous}의 근거를 자기 말로 댈 수 있다"
                if goals and goals[-1].startswith(previous):
                    goals[-1] = goal  # "…을 정하고 그 근거를" → 하나로
                else:
                    goals.append(goal)
                continue
            word = next(g for g in match.groups() if g)
            verb = next(v for v in VERBS if v.pattern.match(word))
            goals.append(verb.template.format(obj=obj, eul=josa(obj, "을", "를")))
            previous = obj
    unique = list(dict.fromkeys(goals))
    for generic in GENERIC_GOALS:
        if len(unique) >= MIN_GOALS:
            break
        unique.append(generic)
    return unique[:MAX_GOALS]


class RuleBasedGoalDrafter:
    """`GoalDrafter` 구현."""

    async def draft(self, instructions: str) -> list[str]:
        return draft_goals(instructions)
