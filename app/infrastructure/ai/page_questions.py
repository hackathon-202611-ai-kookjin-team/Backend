"""쪽(pages) 제출물의 규칙 기반 질문.

과제 목적에 무게가 실린 상자(방법·핵심 표·그래프·결과 해석·결론·제안·한계, 손풀이의 핵심 단계)를
먼저 고르고, 제목·머리말·소제목·참고문헌 같은 쪽 장식은 짚지 않는다. 질문은 그 상자의 역할에 맞는
각도(근거·과정·바꿔 보기·연결·대안)로, 진짜 교수가 물을 만한 것 — 판단의 근거, 결과를 얻고 해석한
과정, 한계와 다시 한다면 바꿀 점, 부분 사이의 연결 — 을 묻는다. 쪽·문단 번호는 말하지 않고
"표시한 표"처럼 화면에 표시한 곳을 가리킨다.

환각 방지: 질문이 인용하는 구절과 근거 인용(`evidence`)은 모두 상자 글에서 그대로 따 온다.
만든 뒤 `check_question`·`check_tap`으로 스스로 확인하고, 걸리면 인용 없는 문장으로 바꾼다.

체험 모드에서 대본이 없는 업로드(학생이 직접 올린 파일)와, Claude 질문 생성이 실패했을 때의
대체 경로다. 탭 과제는 같은 쪽의 다른 상자들을 보기로 하는 "종이 위에서 짚기"다.
"""

from __future__ import annotations

import random
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import lru_cache

from app.application.ports import QuestionBrief
from app.domain.grounding import check_question, check_tap, contains
from app.domain.question import Concept, Lens, QuestionDraft, clamp_topic
from app.domain.question_quality import trivia_reasons
from app.domain.rubric import Focus, focus_block_kind
from app.domain.submission import BlockKind, PageBlock, RegionAnchor, Submission
from app.domain.tap import TapChoice, TapChoiceKind, TapTask
from app.infrastructure.ai.korean import josa
from app.infrastructure.ai.terms import noun_like_terms

TAP_TIME_LIMIT_SEC = 20  # 쪽을 넘기며 찾을 시간. 8초로는 여러 쪽에서 찾기 어려웠다
TAP_MAX_CHOICES = 12
MIN_TEXT_CHARS = 25
EVIDENCE_MAX_CHARS = 120
# 쪽 장식: 질문을 걸지 않고 탭 정답으로도 쓰지 않는다.
_SKIP_LABEL = re.compile(
    r"제목|머리말|꼬리말|참고문헌|출처|목차|표지|부제|팀원|과목과 팀|학번|제출 정보|과제 이름|^문제$"
)
_HEADING_TEXT = re.compile(r"^\s*(?:\d+[.)]|[ⅠⅡⅢⅣⅤ]+\.)?\s*\S{1,12}(?:\s\S{1,12}){0,2}\s*$")
_NUMBER = re.compile(r"\d+(?:\.\d+)?\s*(?:%|점|명|시간|배|퍼센트|mmHg|회|℃|L|mL|mg|원|개|M)")
_CAUSAL = re.compile(r"때문|이유는|원인|으로 인해|그래서|므로")
_LIMIT = re.compile(r"다만|한계|단정할 수|못했다|아쉬|부족했|오차|가능성이 있|가능성도")
_METHOD = re.compile(r"대상으로|수집하|측정하|실험하였|조사하였|설계하|선정하|적정하")
_PROPOSAL = re.compile(r"제안|필요하다|해야 한다|권고|추가하고|유지하되|하기로|도입")
_CONCLUSION = re.compile(r"결론|요약하면|종합하면|정리하면|정리 —")
_STOP = frozenset(
    {"그리고", "그러나", "하지만", "따라서", "이러한", "있다", "없다", "한다", "된다", "있는", "하는",
     "되는", "위해", "대한", "통해", "또한", "때문", "것이다", "이후", "이전", "경우", "결과", "다음",
     "모두", "같은", "다른", "항목", "내용", "구분", "비고", "합계"}
)  # fmt: skip

# 상자 이름표·글로 어림한 역할 → 가중치(과제 목적에 무게가 실린 곳이 높다)
_ROLE_RULES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("background", re.compile(r"소개|배경|목적|이론|시약|기구|소감|주관적|개요|부제"), 1.0),
    ("limitation", re.compile(r"한계|오차|위험"), 4.5),
    ("conclusion", re.compile(r"결론|시사점|정리"), 4.0),
    ("proposal", re.compile(r"제안|권고|계획 수정|수정|실행"), 4.2),
    ("result", re.compile(r"결과|해석|고찰|평가|분석|비교|요약"), 4.5),
    ("method", re.compile(r"방법|절차|과정|계산|중재|단계"), 4.3),
)


def _c(label: str, *keywords: str) -> Concept:
    return Concept(label=label, keywords=keywords)


LENS_CONCEPTS: dict[Lens, Concept] = {
    Lens.EVIDENCE: _c("판단의 근거", "근거", "왜냐하면", "때문", "보면", "수치", "자료", "기준"),
    Lens.PROCESS: _c("과정 설명", "먼저", "그다음", "그래서", "순서", "과정", "단계", "하고 나서"),
    Lens.WHAT_IF: _c("달라지는 결과", "달라", "바뀌", "만약", "그러면", "대신", "높아", "낮아"),
    Lens.CONNECTION: _c("다른 부분과의 연결", "이어", "연결", "앞에서", "그래서", "관련", "본문"),
    Lens.ALTERNATIVE: _c("대안과 비교", "대신", "다른 방법", "비교", "장점", "단점", "더 나은"),
}
LENS_INTENTS: dict[Lens, str] = {
    Lens.EVIDENCE: "적어 낸 판단의 근거를 자기 말로 댈 수 있는지",
    Lens.PROCESS: "그 결과에 이른 과정을 순서대로 설명할 수 있는지",
    Lens.WHAT_IF: "조건이 바뀌면 결론이 어떻게 달라지는지 추론할 수 있는지",
    Lens.CONNECTION: "이 부분이 과제의 다른 부분(자료·결론)과 어떻게 이어지는지 아는지",
    Lens.ALTERNATIVE: "다른 선택지와 비교해 지금 선택과 그 한계를 설명할 수 있는지",
}
LENS_TOPICS: dict[Lens, str] = {
    Lens.EVIDENCE: "근거",
    Lens.PROCESS: "과정",
    Lens.WHAT_IF: "바꿔 보면",
    Lens.CONNECTION: "연결",
    Lens.ALTERNATIVE: "다른 선택",
}

# {where}=가리키는 말("표시한 표"), {i_ga}/{eul}=그 뒤 조사, {phrase}=상자 글에서 그대로 따 온 구절
TEMPLATES: dict[BlockKind, dict[Lens, str]] = {
    BlockKind.TABLE: {
        Lens.EVIDENCE: "{where}에 정리한 자료 가운데 결론을 내리는 데 가장 결정적이었던 것은 무엇이고, 왜 그 자료가 결정적이었나요?",
        Lens.PROCESS: "{where}의 내용을 어떤 자료에서 어떻게 얻어 정리했는지, 그리고 그걸 보고 어떤 판단을 내렸는지 순서대로 설명해 주세요.",
        Lens.WHAT_IF: "{where}에서 가장 중요하다고 본 값이 지금과 반대로 나왔다면, 결론이나 판단은 어떻게 달라졌을까요?",
        Lens.CONNECTION: "{where}{i_ga} 본문에서 내린 판단을 어떻게 뒷받침하는지, 둘을 이어서 설명해 주세요.",
        Lens.ALTERNATIVE: "{where}{eul} 보고 다른 결론을 낼 수도 있었을까요? 그 가능성을 지금 결론보다 약하다고 본 이유를 말해 주세요.",
    },
    BlockKind.FIGURE: {
        Lens.EVIDENCE: "{where}에서 가장 중요하다고 본 변화는 무엇이고, 그 변화가 이 과제의 결론에 어떤 근거가 되나요?",
        Lens.PROCESS: "{where}{eul} 어떤 자료로 만들었고, 거기서 결론에 쓴 내용을 어떻게 읽어 냈는지 순서대로 설명해 주세요.",
        Lens.WHAT_IF: "{where}의 흐름이 지금과 반대로 나왔다면 해석과 결론이 어떻게 달라졌을까요?",
        Lens.CONNECTION: "{where}{i_ga} 보여 주는 내용이 본문의 해석이나 결론과 어떻게 이어지는지 설명해 주세요.",
        Lens.ALTERNATIVE: "{where}{eul} 지금과 다르게 해석할 여지는 없을까요? 지금 해석을 고른 이유를 말해 주세요.",
    },
    BlockKind.TEXT: {
        Lens.EVIDENCE: "{where}에서 '{phrase}'라고 쓰셨는데, 이렇게 판단하거나 정리한 근거가 된 자료는 무엇인가요?",
        Lens.PROCESS: "{where}에서 '{phrase}'라고 쓰셨는데, 이 내용을 얻거나 판단하기까지 어떤 순서로 작업하고 생각했는지 설명해 주세요.",
        Lens.WHAT_IF: "{where}에서 '{phrase}'라고 쓰셨는데, 이 내용이 지금과 다르게 나왔다면 과제의 결론이나 계획은 어떻게 달라졌을까요?",
        Lens.CONNECTION: "{where}의 '{phrase}'라는 내용이 앞에서 정리한 자료나 결과와 어떻게 이어지는지 설명해 주세요.",
        Lens.ALTERNATIVE: "{where}에서 '{phrase}'라고 쓰셨는데, 같은 목적을 이룰 다른 방법도 검토해 봤나요? 지금 방법을 고른 이유와 그 한계를 말해 주세요.",
    },
    BlockKind.HANDWRITING: {
        Lens.PROCESS: "{where}에서 앞의 식을 이렇게 바꾼 이유가 무엇인지, 어떤 규칙을 썼는지 설명해 주세요.",
        Lens.EVIDENCE: "{where}로 넘어가도 되는 근거가 무엇인지, 바로 앞 단계와 비교해서 설명해 주세요.",
        Lens.WHAT_IF: "{where}의 계산이 성립하지 않는 경우가 있을까요? 있다면 그때 풀이나 답이 어떻게 달라지는지 설명해 주세요.",
        Lens.CONNECTION: "{where}의 결과가 최종 답을 구하는 데 어떻게 쓰이는지, 앞뒤 단계와 이어서 설명해 주세요.",
        Lens.ALTERNATIVE: "{where}의 단계를 다른 방법으로 풀 수도 있었을까요? 지금 방법을 고른 이유와 두 방법의 차이를 말해 주세요.",
    },
}  # fmt: skip
# 인용하기 어려운 글(수식·숫자 위주)이거나 자기 확인에 걸렸을 때의 인용 없는 문장
TEXT_PLAIN: dict[Lens, str] = {
    Lens.EVIDENCE: "{where}에 쓴 내용 가운데 결론에 가장 중요한 것은 무엇이고, 무엇을 근거로 그렇게 썼는지 설명해 주세요.",
    Lens.PROCESS: "{where}의 내용을 어떤 순서로 얻었는지, 단계마다 왜 그렇게 했는지 설명해 주세요.",
    Lens.WHAT_IF: "{where}의 내용 가운데 하나가 지금과 달랐다면 결론이 어떻게 달라졌을지 설명해 주세요.",
    Lens.CONNECTION: "{where}의 내용이 과제의 다른 부분(자료·결과·결론)과 어떻게 이어지는지 설명해 주세요.",
    Lens.ALTERNATIVE: "{where}에서 택한 방법 말고 다른 방법도 검토해 봤나요? 지금 방법을 고른 이유와 그 한계를 말해 주세요.",
}  # fmt: skip
# 글 상자의 역할에 꼭 맞는 문장(그 역할의 각도로 물을 때 TEMPLATES 대신 쓴다)
ROLE_TEMPLATES: dict[str, tuple[Lens, str]] = {
    "causal": (
        Lens.PROCESS,
        "{where}에서 '{phrase}'라고 했는데, 원인에서 결과까지 어떤 과정을 거쳐 이어지는지, "
        "그렇게 볼 수 있는 근거와 함께 설명해 주세요.",
    ),
    "numeric": (
        Lens.EVIDENCE,
        "{where}에 쓴 '{phrase}'라는 결과는 무엇과 무엇을 비교해 얻은 것이고, "
        "이 결과를 어떻게 해석하셨나요?",
    ),
    "limitation": (
        Lens.WHAT_IF,
        "{where}에서 '{phrase}'라고 한계를 밝히셨는데, 이 한계가 결론을 얼마나 흔드나요? "
        "다시 한다면 무엇을 바꿔서 보완하시겠어요?",
    ),
    "proposal": (
        Lens.CONNECTION,
        "{where}에서 '{phrase}'라고 제안하셨는데, 이 제안이 앞에서 확인한 문제나 결과에서 "
        "어떻게 나온 것인지, 그리고 이 제안의 한계는 무엇인지 설명해 주세요.",
    ),
    "conclusion": (
        Lens.CONNECTION,
        "{where}의 '{phrase}'라는 결론이 앞의 결과에서 어떻게 이어지는지, "
        "결론을 받치는 근거 가운데 가장 약한 것은 무엇인지 말해 주세요.",
    ),
    "result": (
        Lens.EVIDENCE,
        "{where}에서 '{phrase}'라고 판단하셨는데, 이 판단의 근거가 된 자료는 무엇이고, "
        "같은 자료를 다르게 볼 여지는 없었나요?",
    ),
    "method": (
        Lens.PROCESS,
        "{where}에서 '{phrase}'라고 한 방법을 고른 이유는 무엇이고, "
        "이 방법이 결과에 어떤 영향을 줄 수 있는지 설명해 주세요.",
    ),
}
# 손풀이 첫 단계: "앞의 식"이 없다.
FIRST_STEP_TEMPLATE = (
    "{where}처럼 풀이를 시작한 이유가 무엇인지, 이 방법이 이 문제에 맞는 이유와 함께 설명해 주세요."
)
FOLLOW_UP_HINTS: dict[Lens, str] = {
    Lens.EVIDENCE: "그 근거가 맞다고 볼 수 있는 이유를 하나만 더 구체적으로 말해 주세요.",
    Lens.PROCESS: "그 과정을 한 단계씩, 과제에 쓴 내용을 짚어 가며 다시 말해 주세요.",
    Lens.WHAT_IF: "그렇게 달라진다면 다음 판단이나 계획은 어떻게 바꿔야 할까요?",
    Lens.CONNECTION: "그 연결이 끊긴다면 결론의 어떤 부분이 약해지는지 말해 주세요.",
    Lens.ALTERNATIVE: "다른 방법을 쓰면 잃는 것은 무엇인지도 말해 주세요.",
}
# 상자 종류마다 어울리는 각도(앞쪽일수록 먼저)
KIND_LENSES: dict[BlockKind, tuple[Lens, ...]] = {
    BlockKind.TABLE: (Lens.EVIDENCE, Lens.WHAT_IF, Lens.CONNECTION, Lens.PROCESS, Lens.ALTERNATIVE),
    BlockKind.FIGURE: (
        Lens.EVIDENCE,
        Lens.CONNECTION,
        Lens.WHAT_IF,
        Lens.PROCESS,
        Lens.ALTERNATIVE,
    ),
    BlockKind.TEXT: (Lens.PROCESS, Lens.EVIDENCE, Lens.ALTERNATIVE, Lens.CONNECTION, Lens.WHAT_IF),
    BlockKind.HANDWRITING: (
        Lens.PROCESS,
        Lens.EVIDENCE,
        Lens.WHAT_IF,
        Lens.CONNECTION,
        Lens.ALTERNATIVE,
    ),
}
_ROLE_TOPICS = {
    "causal": "인과의 과정",
    "numeric": "결과의 해석",
    "limitation": "한계와 보완",
    "proposal": "제안의 근거",
    "conclusion": "결론의 연결",
    "method": "방법의 선택",
    "result": "판단의 근거",
}
POSITION_REF = re.compile(r"(?:그림|표|도표)\s*\d|\d+\s*(?:쪽|페이지|번째\s*문단|번\s*슬라이드)")
_CHOICE_ROLES = frozenset({"method", "proposal", "general"})  # "다른 방법"을 물어도 되는 글
_HANDWRITING_STEP = re.compile(r"미분|대입|적분|정리|치환|∴|검산|메모|=")


@dataclass(frozen=True, slots=True)
class _Pick:
    block: PageBlock
    score: float
    lens_hint: Lens | None = None


def _terms(text: str) -> list[str]:
    return list(_cached_terms(text))


@lru_cache(maxsize=4096)
def _cached_terms(text: str) -> tuple[str, ...]:
    """상자 글은 질문마다 여러 번 훑으므로 낱말 뽑기 결과를 기억해 둔다."""
    return tuple(t for t in noun_like_terms(text) if t not in _STOP and len(t) >= 2)


def is_furniture(block: PageBlock) -> bool:
    """제목·머리말·소제목·참고문헌처럼 질문을 걸 곳이 아닌 상자."""
    tail = block.label.split(" · ", maxsplit=1)[-1]
    if _SKIP_LABEL.search(block.label) or _SKIP_LABEL.search(tail):
        return True
    if block.kind is BlockKind.TEXT:
        return len(block.text) < MIN_TEXT_CHARS or bool(_HEADING_TEXT.fullmatch(block.text))
    if block.kind is BlockKind.HANDWRITING:
        return block.text.strip().startswith("답") or "최종 답" in block.label
    return False


def candidate_blocks(submission: Submission) -> list[PageBlock]:
    """질문을 걸 만한 상자: 쪽 장식(제목·머리말·소제목·참고문헌)과 너무 짧은 글은 뺀다."""
    found = [b for b in submission.page_blocks if not is_furniture(b)]
    return found or [b for b in submission.page_blocks if b.text] or list(submission.page_blocks)


def _label_role(block: PageBlock) -> tuple[str, float] | None:
    tail = block.label.split(" · ", maxsplit=1)[-1]
    for role, pattern, weight in _ROLE_RULES:
        if pattern.search(tail):
            return role, weight
    return None


def text_role(text: str) -> str:
    """글의 역할(질문 각도를 고르는 데 쓴다). 앞의 단서가 먼저다."""
    cues = (
        ("limitation", _LIMIT),
        ("conclusion", _CONCLUSION),
        ("proposal", _PROPOSAL),
        ("causal", _CAUSAL),
        ("method", _METHOD),
        ("numeric", _NUMBER),
    )
    return next((role for role, cue in cues if cue.search(text)), "general")


def _block_role(block: PageBlock) -> str:
    labelled = _label_role(block)
    by_text = text_role(block.text)
    if labelled is None:
        return by_text
    role = labelled[0]
    if role == "background":
        return by_text
    if role == "result" and by_text in ("limitation", "conclusion", "causal"):
        return by_text
    return role


def _block_score(block: PageBlock, rng: random.Random) -> tuple[float, Lens | None]:
    labelled = _label_role(block)
    role = _block_role(block)
    lens = ROLE_TEMPLATES[role][0] if role in ROLE_TEMPLATES else None
    if block.kind is BlockKind.TEXT:
        base = {"general": 1.5}.get(role, 3.5)
        base += min(len(block.text), 400) / 400
    elif block.kind is BlockKind.TABLE:
        base, lens = 4.0 + min(len(block.text), 600) / 600, None
    elif block.kind is BlockKind.FIGURE:
        base, lens = 3.5, None
    else:
        base = 2.5 + (1.5 if _HANDWRITING_STEP.search(f"{block.text} {block.label}") else 0.0)
        lens = None
    if labelled is not None:
        base = (base + labelled[1]) / 2 if labelled[0] != "background" else min(base, 1.2)
    return base + rng.random() * 0.8, lens


def _pick_blocks(blocks: Sequence[PageBlock], count: int, rng: random.Random) -> list[_Pick]:
    """무게가 실린 상자를 먼저: 표·그림·글·손풀이를 되도록 한 종류씩, 모자라면 점수 순."""
    by_kind: dict[BlockKind, list[_Pick]] = {}
    for block in blocks:
        score, lens = _block_score(block, rng)
        by_kind.setdefault(block.kind, []).append(_Pick(block, score, lens))
    for picks in by_kind.values():
        picks.sort(key=lambda p: -p.score)

    chosen: list[_Pick] = []
    kinds = sorted(by_kind, key=lambda k: -by_kind[k][0].score)
    for kind in kinds:
        if len(chosen) < count and by_kind[kind][0].score >= 2.0:
            chosen.append(by_kind[kind].pop(0))
    rest = sorted((p for picks in by_kind.values() for p in picks), key=lambda p: -p.score)
    for pick in rest:
        if len(chosen) >= count:
            break
        chosen.append(pick)
    chosen.sort(key=lambda p: (p.block.page, p.block.block))
    return chosen


def _choose_lenses(picks: list[_Pick]) -> list[Lens]:
    used: set[Lens] = set()
    lenses: list[Lens] = []
    for pick in picks:
        order = list(KIND_LENSES[pick.block.kind])
        if pick.block.kind is BlockKind.TEXT and _block_role(pick.block) not in _CHOICE_ROLES:
            order.remove(Lens.ALTERNATIVE)  # 관찰·결과·결론 글에 "다른 방법"을 묻지 않는다
        if pick.lens_hint is not None:
            order.remove(pick.lens_hint)
            order.insert(0, pick.lens_hint)
        lens = next((x for x in order if x not in used), order[0])
        used.add(lens)
        lenses.append(lens)
    return lenses


def sentences(text: str) -> list[str]:
    """글을 문장(또는 줄)으로 나눈다. 각 문장은 띄어쓰기만 정리한 원문이다."""
    parts = re.split(r"(?<=[.?!])\s+|(?<=다\.)\s*|\n+", text)
    return [" ".join(p.split()) for p in parts if p and p.strip()]


def key_sentence(text: str, role: str = "general") -> str:
    """역할을 가장 잘 드러내는 원문 문장(그대로)."""
    found = sentences(text)
    if not found:
        return ""
    cue = {
        "causal": _CAUSAL,
        "numeric": _NUMBER,
        "limitation": _LIMIT,
        "proposal": _PROPOSAL,
        "conclusion": _CONCLUSION,
        "method": _METHOD,
    }.get(role)
    long_enough = [s for s in found if len(s) >= 12] or found
    if cue is not None:
        hit = next((s for s in long_enough if cue.search(s)), None)
        if hit:
            return hit
    return long_enough[0]


def short_phrase(sentence: str, width: int = 34) -> str:
    """질문에 넣을 짧은 인용: 문장 앞부분을 낱말 경계에서 자른다(원문 그대로의 앞부분)."""
    chosen = sentence.rstrip(".")
    # 문장 앞의 짧은 머리표("산도의 오차.", "제안 1")는 떼어 낸다
    chosen = re.sub(r"^[^\s.]{1,8}\.\s+", "", chosen)
    # "그림 1에서 …"처럼 위치 번호로 시작하면 그 머리를 떼어 낸다(질문은 위치 번호를 말하지 않는다)
    chosen = re.sub(r"^(?:그림|표|도표)\s*\d+\s*(?:에서|에|의|을|를|은|는|과|와)?\s*", "", chosen)
    if len(chosen) <= width:
        return chosen
    cut = chosen[:width]
    space = cut.rfind(" ")
    return (cut[:space] if space > width // 2 else cut).rstrip(" ,(") + "…"


def clip(text: str, width: int = EVIDENCE_MAX_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def block_evidence(block: PageBlock, role: str = "general") -> tuple[str, ...]:
    """상자 글에서 그대로 따 온 근거 인용(1~2개). 글이 없으면 이름표 꼬리."""
    if block.kind in (BlockKind.TABLE, BlockKind.FIGURE):
        rows = [" ".join(r.split()) for r in block.text.splitlines() if r.strip()]
        data = [r for r in rows[2:] if re.search(r"\d", r)] or rows[1:]
        quotes = [r for r in (rows[:1] + data[:1]) if r]
        if quotes:
            return tuple(clip(q) for q in quotes)
    elif block.text.strip():
        return (clip(key_sentence(block.text, role) or block.text),)
    tail = block.label.split(" · ", maxsplit=1)[-1].strip()
    return (tail,) if tail else ()


def _is_graph(block: PageBlock) -> bool:
    return bool(re.search(r"그래프|곡선|차트|추이|막대|선 그림", f"{block.label} {block.text}"))


def pointer(block: PageBlock) -> str:
    """질문 문장에서 상자를 가리키는 말. 학생은 쪽·문단 번호를 기억하지 못하므로 번호 대신
    화면에 표시한 곳을 가리킨다("표시한 표")."""
    if block.kind is BlockKind.FIGURE:
        return "표시한 그래프" if _is_graph(block) else "표시한 그림"
    return {
        BlockKind.TABLE: "표시한 표",
        BlockKind.TEXT: "표시한 문단",
        BlockKind.HANDWRITING: "표시한 줄",
    }[block.kind]


def tap_pool(submission: Submission, anchor: PageBlock, target: PageBlock) -> list[PageBlock]:
    """탭 과제의 보기가 되는 상자들: 같은 쪽(상자가 넷보다 적으면 옆 쪽까지), 쪽·상자 순."""
    same_page = [b for b in submission.page_blocks if b.page == anchor.page]
    pool = same_page
    if len(pool) < 4:
        nearby = [b for b in submission.page_blocks if abs(b.page - anchor.page) == 1]
        pool = [*same_page, *nearby]
    pool = pool[:TAP_MAX_CHOICES]
    for must in (anchor, target):
        if must not in pool:
            pool = [*pool[: TAP_MAX_CHOICES - 1], must]
    pool.sort(key=lambda b: (b.page, b.block))
    return pool


def region_tap_task(
    submission: Submission, anchor: PageBlock, target: PageBlock, prompt: str
) -> TapTask:
    """같은 쪽(모자라면 옆 쪽)의 상자들을 보기로, `target`을 정답으로 하는 탭 과제."""
    pool = tap_pool(submission, anchor, target)
    choices = tuple(
        TapChoice(
            id=b.block_id,
            label=b.label,
            text=(b.text[:60] + ("…" if len(b.text) > 60 else "")) if b.text else b.label,
            page=b.page,
            box=b.box,
        )
        for b in pool
    )
    return TapTask(
        prompt=prompt,
        time_limit_sec=TAP_TIME_LIMIT_SEC,
        choice_kind=TapChoiceKind.REGION,
        choices=choices,
        correct=frozenset({target.block_id}),
    )


_TAP_TERM = re.compile(r"[가-힣]{2,}")
# 명사가 아닐 가능성이 높은 끝 글자(동사 활용·조사·부사형)
_TAP_TERM_ENDINGS = (
    "어", "아", "가", "면", "라", "서", "고", "며", "게", "지", "요", "다", "므", "드", "하", "되", "해",
    "여", "에", "신", "짐", "함", "됨", "음", "임", "돼", "워", "져", "쳐", "운", "인", "한", "된", "던",
    "은", "는", "을", "를", "의", "와", "과", "로", "도", "만", "까", "니", "듯", "히", "적", "린", "진",
    "혀", "큼", "겨", "켜", "춰", "녀", "려", "써",
)  # fmt: skip
_TAP_FOLLOWERS = r"(?:은|는|이|가|을|를|의|에|에서|와|과|로|으로|만|까지|부터|처럼)?"
TAP_TERM_MAX_CHARS = 7


def standalone(term: str, text: str) -> bool:
    """term이 낱말째로(뒤에 조사 하나쯤) 나오나 — '산소포화도'에서 뽑힌 '산소포화'는 아니다."""
    pattern = rf"(?<![가-힣]){re.escape(term)}{_TAP_FOLLOWERS}(?![가-힣])"
    return re.search(pattern, text) is not None


def tap_terms(text: str) -> list[str]:
    """탭 과제 단서: 한글 명사처럼 보이고 낱말째로 나오는 것만(동사 활용형·잘린 낱말은 뺀다)."""
    return [
        t
        for t in dict.fromkeys(_terms(text))
        if _TAP_TERM.fullmatch(t)
        and not t.endswith(_TAP_TERM_ENDINGS)
        and 3 <= len(t) <= TAP_TERM_MAX_CHARS
        and standalone(t, text)
    ]


def own_terms(text: str, focus: Sequence[str], elsewhere: Sequence[str]) -> list[str]:
    """`text`에만 나오는(다른 보기 `elsewhere`에는 없는) 탭 단서 낱말. 질문이 인용한 구절(`focus`)에
    든 낱말을 앞에 둔다 — 질문이 묻는 바로 그 내용으로 자리를 찾게 하려고."""
    unique = [t for t in tap_terms(text) if not any(t in other for other in elsewhere)]
    quoted = " ".join(focus)
    unique.sort(key=lambda t: (t not in quoted, abs(len(t) - 4), t))
    return unique


def _tap_for(
    submission: Submission, anchor: PageBlock, rng: random.Random, focus: Sequence[str] = ()
) -> TapTask:
    """질문이 짚은 상자를, 그 상자에만 나오는 낱말로 다시 찾게 한다: "'…'을 적은 곳을 눌러 보세요".

    예전에는 같은 쪽의 **다른** 상자에만 나오는 낱말을 골랐다 — 질문과 상관없는 곳을 짚게 했다.
    질문이 묻는 것은 그 상자에 있으므로, 정답은 그 상자다(되도록 질문이 인용한 구절의 낱말로 가리킨다).
    """
    # 보기로 나갈 다른 상자 어디에도 없는 낱말이어야 그 낱말로 이 상자를 가려낼 수 있다
    others = [
        f"{b.text} {b.label}" for b in tap_pool(submission, anchor, anchor) if b is not anchor
    ]
    terms = own_terms(anchor.text, focus, others)
    in_focus = [t for t in terms if any(t in quote for quote in focus)]
    pool = in_focus or terms[:4]
    if pool:
        term = rng.choice(pool[:4])
        prompt = f"'{term}'{josa(term, '을', '를')} 적은 곳을 눌러 보세요"
        return region_tap_task(submission, anchor, anchor, prompt)
    return region_tap_task(
        submission, anchor, anchor, "방금 질문이 가리킨 곳을 종이에서 다시 찾아 눌러 보세요"
    )


def assign_goals(texts: Sequence[str], brief: QuestionBrief | None) -> list[int | None]:
    """질문마다 겨냥할 goal: 낱말이 가장 많이 겹치는 goal, 되도록 서로 다르게."""
    if brief is None or not brief.goals:
        return [None] * len(texts)
    goal_terms = [set(_terms(goal)) for goal in brief.goals]
    scores = [[len(set(_terms(text)) & terms) for terms in goal_terms] for text in texts]
    assigned: list[int | None] = [None] * len(texts)
    used: set[int] = set()
    # 겹침이 큰 짝부터 정한다
    pairs = sorted(
        ((score, qi, gi) for qi, row in enumerate(scores) for gi, score in enumerate(row)),
        key=lambda item: (-item[0], item[1], item[2]),
    )
    for _score, qi, gi in pairs:
        if assigned[qi] is None and gi not in used:
            assigned[qi] = gi
            used.add(gi)
    for qi in range(len(texts)):  # goal보다 질문이 많으면 겹침이 가장 큰 goal
        if assigned[qi] is None:
            row = scores[qi]
            assigned[qi] = max(range(len(row)), key=lambda gi: (row[gi], -gi))
    return assigned


_FOCUS_WORDS: tuple[tuple[re.Pattern[str], Focus], ...] = (
    (re.compile(r"손풀이|풀이"), Focus.HANDWRITING),
    (re.compile(r"그래프|그림|도표|차트|사진"), Focus.FIGURE),
    (re.compile(r"표"), Focus.TABLE),
    (re.compile(r"문단|본문|글"), Focus.TEXT),
)
_NOT_THIS = re.compile(r"^\s*(?:은|는|을|를|이|가)?\s*(?:말고|대신|빼고|말구|아닌|말곤)")


def instruction_focus(instruction: str | None) -> Focus | None:
    """'그래프 말고 표를 짚어 줘' → table. 다시 만들기 지시에서 짚을 곳의 종류를 읽는다."""
    if not instruction:
        return None
    found: list[tuple[int, int, Focus]] = []  # (시작, 끝, 종류) — 앞 패턴이 먼저 차지한다
    for pattern, focus in _FOCUS_WORDS:
        for match in pattern.finditer(instruction):
            if _NOT_THIS.match(instruction[match.end() :]):
                continue
            if any(start <= match.start() < end for start, end, _ in found):  # '도표' 속 '표'
                continue
            found.append((match.start(), match.end(), focus))
    return max(found)[2] if found else None


def _key_terms(submission: Submission, block: PageBlock) -> list[str]:
    counts = Counter(_terms(block.text))
    elsewhere: Counter[str] = Counter()
    for other in submission.page_blocks:
        if other is not block:
            elsewhere.update(set(_terms(other.text)))
    return sorted(counts, key=lambda t: (elsewhere[t] > 0, -len(t), -counts[t], t))


def _first_step(submission: Submission, block: PageBlock) -> bool:
    steps = [
        b
        for b in submission.page_blocks
        if b.page == block.page and b.kind is BlockKind.HANDWRITING and not is_furniture(b)
    ]
    return bool(steps) and steps[0] is block


def _page_prompt(submission: Submission, block: PageBlock, lens: Lens) -> tuple[str, str]:
    """(질문 문장, 주제). 글 상자는 역할에 맞는 문장을 먼저 쓴다."""
    where = pointer(block)
    fill = {"where": where, "i_ga": josa(where, "이", "가"), "eul": josa(where, "을", "를")}
    kind_name = {BlockKind.TABLE: "표", BlockKind.FIGURE: "그림", BlockKind.HANDWRITING: "풀이"}
    topic = f"{kind_name.get(block.kind, '이 부분')}의 {LENS_TOPICS[lens]}"
    if block.kind is BlockKind.TEXT and block.text.strip():
        role = _block_role(block)
        phrase = short_phrase(key_sentence(block.text, role))
        if len(re.findall(r"[가-힣]", phrase)) < 6 or POSITION_REF.search(phrase):
            # 수식·숫자 위주이거나 위치 번호("표 2")가 섞이면 인용하지 않는다
            return TEXT_PLAIN[lens].format(**fill), topic
        if role in ROLE_TEMPLATES and ROLE_TEMPLATES[role][0] is lens:
            return ROLE_TEMPLATES[role][1].format(phrase=phrase, **fill), _ROLE_TOPICS[role]
        return TEMPLATES[BlockKind.TEXT][lens].format(phrase=phrase, **fill), topic
    if block.kind is BlockKind.TEXT:  # 인용할 글이 없으면 인용 없는 문장으로
        return TEXT_PLAIN[lens].format(**fill), topic
    if (
        block.kind is BlockKind.HANDWRITING
        and lens is Lens.PROCESS
        and _first_step(submission, block)
    ):
        return FIRST_STEP_TEMPLATE.format(**fill), "풀이의 출발점"
    return TEMPLATES[block.kind][lens].format(phrase="", **fill), topic


def _grounded(submission: Submission, draft: QuestionDraft, target_text: str) -> bool:
    result = check_question(submission, draft.anchor, draft.prompt, draft.evidence)
    return (
        not result.hard
        and bool(result.evidence)
        and not check_tap(target_text, draft.tap_task.prompt)
        and not trivia_reasons(draft.prompt)
    )


def _tap_text(submission: Submission, task: TapTask) -> str:
    texts: list[str] = []
    for choice_id in task.correct:
        page, _, number = choice_id.partition("-")
        found = submission.page_block(int(page), int(number))
        texts.append(f"{found.text}\n{found.label}")
    return "\n".join(texts)


def _page_draft(
    submission: Submission,
    block: PageBlock,
    lens: Lens,
    goal: int | None,
    rng: random.Random,
) -> QuestionDraft:
    prompt, topic = _page_prompt(submission, block, lens)
    role = _block_role(block)
    terms = _key_terms(submission, block)[:2]
    concepts = (*(_c(t, t) for t in terms), LENS_CONCEPTS[lens])
    evidence = block_evidence(block, role)
    tap = _tap_for(submission, block, rng, evidence)
    draft = QuestionDraft(
        prompt=prompt,
        topic=clamp_topic(topic),
        intent=LENS_INTENTS[lens],
        anchor=submission.resolve_region_anchor(block.page, block.block),
        concepts=concepts,
        tap_task=tap,
        follow_up_hint=FOLLOW_UP_HINTS[lens],
        goal_index=goal,
        lens=lens,
        evidence=evidence,
    )
    if _grounded(submission, draft, _tap_text(submission, tap)):
        return draft
    return plain_draft(submission, draft)


def plain_draft(submission: Submission, draft: QuestionDraft) -> QuestionDraft:
    """같은 곳·같은 각도의 인용 없는 질문 + 그 상자를 다시 짚는 탭.

    자기 확인에 걸렸을 때, 그리고 근거가 확인되지 않은 질문을 학생에게 내보내지 않으려 할 때 쓴다.
    문장이 제출물의 값·용어를 하나도 말하지 않으므로 지어낼 것이 없다.
    """
    anchor = draft.anchor
    assert isinstance(anchor, RegionAnchor)
    block = submission.page_block(anchor.page, anchor.block)
    lens = draft.lens or KIND_LENSES[block.kind][0]
    where = pointer(block)
    plain = (
        TEXT_PLAIN[lens] if block.kind is BlockKind.TEXT else TEMPLATES[block.kind][lens]
    ).format(where=where, i_ga=josa(where, "이", "가"), eul=josa(where, "을", "를"), phrase="")
    tap = region_tap_task(
        submission, block, block, "방금 질문이 가리킨 곳을 종이에서 다시 찾아 눌러 보세요"
    )
    source = f"{block.text}\n{block.label}"
    evidence = block_evidence(block, _block_role(block))
    return replace(
        draft,
        prompt=plain,
        tap_task=tap,
        lens=lens,
        evidence=tuple(q for q in evidence if contains(source, q)) or (block.label,),
    )


def criteria_page_questions(
    submission: Submission, brief: QuestionBrief, rng: random.Random
) -> list[QuestionDraft]:
    """기준마다 하나: 출제 틀의 focus(다시 만들기 지시가 있으면 그것)에 맞는 상자를 고른다."""
    every = candidate_blocks(submission)
    blocks = [b for b in every if b.label not in brief.exclude] or every
    override = instruction_focus(brief.instruction)
    uses: Counter[tuple[int, int]] = Counter()
    used_kinds: set[BlockKind] = set()
    used_lenses: set[Lens] = set()
    drafts: list[QuestionDraft] = []
    for position, criterion in enumerate(brief.criteria):
        # 덜 쓴 상자부터. 상자가 기준보다 적으면(짧은 제출물) 이미 짚은 상자를 다른 기준·각도로 다시 쓴다.
        fewest = min((uses[(b.page, b.block)] for b in blocks), default=0)
        pool = [b for b in blocks if uses[(b.page, b.block)] == fewest]
        if not pool:
            break
        kind = focus_block_kind(override or criterion.blueprint.focus)
        if kind is not None:  # 그 종류가 지금 질문 자리뿐이면 그 자리라도(다른 각도로)
            pool = (
                [b for b in pool if b.kind is kind]
                or [b for b in every if b.kind is kind and not uses[(b.page, b.block)]]
                or pool
            )
        else:
            pool = [b for b in pool if b.kind not in used_kinds] or pool
        pick = _pick_blocks(pool, len(pool), rng)
        best = max(pick, key=lambda p: p.score)
        block = best.block
        lens = criterion.blueprint.lens
        if lens is None:
            order = list(KIND_LENSES[block.kind])
            if best.lens_hint is not None:
                order.remove(best.lens_hint)
                order.insert(0, best.lens_hint)
            lens = next((x for x in order if x not in used_lenses), order[0])
        uses[(block.page, block.block)] += 1
        used_kinds.add(block.kind)
        used_lenses.add(lens)
        draft = _page_draft(submission, block, lens, position, rng)
        if any(d.prompt == draft.prompt for d in drafts):  # 같은 상자·같은 각도(교수가 정한 lens)
            draft = plain_draft(submission, draft)
        drafts.append(draft)
    return drafts


def page_questions(
    submission: Submission, count: int, rng: random.Random, brief: QuestionBrief | None
) -> list[QuestionDraft]:
    if brief is not None and brief.criteria:
        return criteria_page_questions(submission, brief, rng)[:count]
    picks = _pick_blocks(candidate_blocks(submission), count, rng)
    if picks and len(picks) < count:  # 짧은 제출물: 같은 상자를 다른 각도로 다시 묻는다
        picks = [picks[i % len(picks)] for i in range(count)]
    lenses = _choose_lenses(picks)
    goals = assign_goals([p.block.text or p.block.label for p in picks], brief)
    return [
        _page_draft(submission, pick.block, lens, goal, rng)
        for pick, lens, goal in zip(picks, lenses, goals, strict=True)
    ]
