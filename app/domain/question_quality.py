"""질문 품질: 진짜 교수가 물을 만한가(지엽적인가).

물을 것 — 과제 목적에 무게가 실린 것: 핵심 설계·접근과 그 이유, 핵심 가정, 결과를 어떻게 얻고
해석했나, 트레이드오프와 한계, 부분 사이의 연결, 다시 한다면 무엇을 바꿀지, 학생 자신의 기여.
묻지 않을 것 — 이름·서식·오타·버전·한 줄 문법·맥락 없는 자료구조 하나의 선택, 진짜 저자도
기억 못 할 사소한 것.

여기의 규칙 검사는 생성기의 자기 평가(중요도·저자만 답할 수 있음·지엽 여부)를 보완하는
안전망이다. 걸리면 후보에서 빼거나, 남길 수밖에 없으면 "지엽적일 수 있음" 표시를 붙인다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TRIVIA_FLAG = "지엽적일 수 있음"
# 검증 단계가 "탭 과제가 질문이 묻는 것과 상관없는 자리를 짚게 한다"고 본 경우. 질문에 붙는 표시가 아니다 —
# 생성기가 이 표시를 받으면 탭 과제를 질문이 짚은 곳을 다시 찾는 과제로 바꾸고 표시는 지운다.
TAP_UNRELATED = "탭 과제가 질문과 무관"
# 질문 문장이 학생이 스스로 말해야 할 것(그 자리가 하는 일, 관찰, 방향, 원인, 결론)을 먼저 말한다.
# 결정적 검사나 검증 단계가 붙인다 — 생성기는 같은 자리의 다른 후보로 바꿔 보고, 없으면 표시를 단 채 둔다.
LEAK_FLAG = "답을 미리 말할 수 있음"
MIN_IMPORTANCE = 3  # 1~5 자기 평가에서 이보다 낮으면 약한 후보
MIN_AUTHORSHIP = 3

# 자료구조 이름(영어는 낱말째로만: "dataset"의 set은 아니다)
_DS = (
    r"(?:리스트|배열|딕셔너리|사전형|(?<![가-힣])맵|해시맵|해시\s*테이블|집합|튜플|큐|스택|데크|"
    r"(?<![A-Za-z_])(?:list|array|dict|dictionary|map|hashmap|set|tuple|counter|defaultdict|"
    r"ordereddict|deque|queue|stack|arraylist|vector)(?![A-Za-z_]))"
)
# "리스트 대신 딕셔너리", "Counter 대신 dict", "리스트 같은 구조 대신 딕셔너리", "배열이 아니라 맵"
_DS_SWAP = re.compile(
    rf"{_DS}(?:\s*같은\s*(?:다른\s*)?(?:구조|방법|방식|자료구조|것))?\s*(?:을|를|이|가)?\s*"
    rf"(?:대신|말고|아니라|아닌)\s*(?:에\s*)?{_DS}",
    re.IGNORECASE,
)

_TRIVIA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("이름 짓기", re.compile(r"(변수|함수|파일|클래스|메서드)\s*(이름|명)|이름을\s*(왜|어떻게)|네이밍")),
    (
        "서식·표기",
        re.compile(
            r"글꼴|폰트|들여쓰기|띄어쓰기|줄\s*바꿈|색깔|색상|서식|맞춤법|오타|"
            # "표의 단위를 왜 이렇게 썼나요?" — 단위·기호를 어떻게 적었는지(환산·계산을 묻는 것은 아니다)
            r"(?:단위|기호|약어|표기)\s*(?:을|를|은|는)?\s*(?:왜|어떻게)\s*(?:이렇게\s*)?"
            r"(?:썼|쓰셨|적었|적으셨|표기|표시했|달았)"
        ),
    ),
    ("버전", re.compile(r"버전을|버전은|몇\s*버전")),
    (
        "한 줄 문법",
        re.compile(
            r"세미콜론|괄호를|따옴표를|문법\s*(이|은|을)|f-?string|import\s*문|"
            # "18번째 줄의 strip(string.punctuation)은 어떤 입력을 처리하나요?" — 호출 하나가 하는 일
            r"\d+\s*번째\s*줄의?\s*[A-Za-z_][\w.]*\([^)]*\)\s*(?:은|는|이|가)\s*(?:무엇|뭐|어떤|무슨)"
        ),
    ),
    ("맥락 없는 자료구조 선택", _DS_SWAP),
    ("기억력 시험", re.compile(r"몇\s*번째\s*줄|몇\s*줄|몇\s*쪽|정확한\s*(숫자|값)을\s*기억")),
)  # fmt: skip


def trivia_reasons(prompt: str) -> tuple[str, ...]:
    """질문 문장이 지엽적인 유형에 걸리면 그 이유들."""
    return tuple(name for name, pattern in _TRIVIA_PATTERNS if pattern.search(prompt))


def unmandated_trivia(prompt: str, mandate: str = "") -> tuple[str, ...]:
    """교수가 시키지 않았는데 질문이 스스로 지엽적인 것을 묻는 경우만.

    `mandate`(루브릭 기준 제목·ask·고정 질문)가 같은 유형을 묻게 했다면 그 유형은 교수의 선택이다.
    """
    asked = set(trivia_reasons(mandate)) if mandate else set()
    return tuple(reason for reason in trivia_reasons(prompt) if reason not in asked)


@dataclass(frozen=True, slots=True)
class SelfRating:
    """생성기가 후보마다 매긴 자기 평가(1~5)."""

    importance: int = 3  # 과제 목적에 얼마나 중요한가
    authorship: int = 3  # 진짜 저자만 답할 수 있는가
    trivia: bool = False

    @property
    def score(self) -> int:
        return self.importance + self.authorship

    @property
    def weak(self) -> bool:
        return self.importance < MIN_IMPORTANCE or self.authorship < MIN_AUTHORSHIP
