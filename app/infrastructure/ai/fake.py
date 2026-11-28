"""네트워크 없이 동작하는 결정적 AI 어댑터들(체험 모드·테스트·장애 대비).

각 클래스는 대응하는 포트의 '진짜' 대체물이다(리스코프 치환): live 어댑터와 같은 계약을 지키며,
그럴듯한 한국어 결과를 낸다.
"""

from __future__ import annotations

import hashlib
import re

from app.application.ports import (
    EvaluationContext,
    FollowUpContext,
    FollowUpDraft,
    TelemetrySimulation,
    TranscriptionRequest,
    TurnRecord,
)
from app.domain.answer import ClientTelemetry, InterjectionShown, TurnKind, VisibilityEvent
from app.domain.assessment import QuestionAssessment, Verdict
from app.domain.glossary import Glossary
from app.domain.grounding import (
    anchor_source_text,
    check_follow_up,
    contains,
    submission_text,
)
from app.domain.question import Concept, Question
from app.domain.session import DemoScenario
from app.domain.submission import (
    Anchor,
    CodeAnchor,
    RegionAnchor,
    Submission,
    has_position_number,
)
from app.infrastructure.ai.heuristic_questions import HeuristicQuestionGenerator, noun_like_terms
from app.infrastructure.ai.korean import (
    HEDGES,
    compact,
    is_vague,
    josa,
    mentions,
    split_sentences,
    spoken_label,
)

FakeQuestionGenerator = HeuristicQuestionGenerator


def _stable_index(seed: str, size: int) -> int:
    return int(hashlib.sha256(seed.encode()).hexdigest(), 16) % size


def concept_coverage(text: str, concepts: tuple[Concept, ...]) -> tuple[list[Concept], float]:
    """답변이 설명한 개념들과 그 비율(키워드 단서 기준)."""
    if not concepts:
        return [], 0.0
    hit = [c for c in concepts if any(mentions(text, kw) for kw in c.keywords)]
    return hit, len(hit) / len(concepts)


# ── 꼬리질문 ─────────────────────────────────────────────────────────────
#
# 규칙 기반 꼬리질문은 실제 생성(Claude)이 실패하거나 근거 검사에 걸렸을 때, 그리고 실제 AI가 없는 서버에서
# 쓰인다. 낱말을 틀에 끼우는 방식이라, 무엇을 끼우는지가 전부다.
# - 학생의 말을 인용하는 것은 그 낱말이 **이 질문과 이어져 있을 때만**이다: 기대 개념의 단서이거나, 짚은 곳·
#   제출물에 실제로 있는 말. 질문과 상관없는 낱말(적정 그래프 질문에 '가래')이나 어디에나 붙는 말('수치',
#   '결과')은 인용하지 않는다 — "'수치'가 무엇을 가리키나요?"는 질문이 아니다.
# - 인용할 말이 없으면 질문 자신의 문장에서 만든다: 처음 질문이 물은 것 가운데 답에 아직 단서가 나오지 않은
#   물음을 그대로 다시 가리킨다. 질문에 이미 있는 말만 쓰므로 답을 알려 주지 않는다.
# - "잘 모르겠습니다"처럼 답이 비었으면 캐묻지 않고 범위를 좁혀 다시 권한다.

SAFE_FOLLOW_UP = "방금 설명하신 내용을 표시한 부분과 연결해 조금 더 구체적으로 말씀해 주세요."
# 학생의 말(이 질문과 이어진 낱말)을 인용해 더 묻는다.
CODE_TERM_FOLLOW_UP = (
    "방금 '{term}'{rago} 하셨는데, {where}에서 그게 실제로 어떻게 일어나는지 예를 들어 주세요."
)
MATERIAL_TERM_FOLLOW_UP = "방금 '{term}'{rago} 하셨는데, 그 말이 {where}의 어느 부분에서 드러나는지 짚어 가며 말해 주세요."
CODE_SECOND_FOLLOW_UP = (
    "조금 더 구체적으로요. '{term}'{i_ga} {where}에서 실제로 어떤 값으로 "
    "어떻게 쓰이는지 예를 들어 설명해 주세요."
)
MATERIAL_SECOND_FOLLOW_UP = (
    "조금 더 구체적으로요. '{term}'{i_ga} {where}의 어느 부분에서 드러나는지 "
    "예를 들어 설명해 주세요."
)
# 질문이 물은 것 가운데 아직 나오지 않은 물음으로 돌린다. `{topic}`은 처음 질문의 그 물음을 그대로 옮긴 말이다
# ("…어떤 모양을 보고 거기라고 정했는지") — 무엇이 답인지는 말하지 않는다.
TERM_STEER_FOLLOW_UP = (
    "방금 '{term}'{rago} 하셨는데, 그것만으로는 {topic}{t_ga} 잘 드러나지 않았어요. "
    "그 부분을 {where}에서 짚어 가며 말해 주세요."
)
STEER_FOLLOW_UP = "방금 답만으로는 {topic}{t_ga} 잘 드러나지 않았어요. 그 부분을 {where}에서 짚어 가며 말해 주세요."
STEER_AGAIN_FOLLOW_UP = (
    "아직 {topic}{t_ga} 나오지 않았어요. {where}에서 눈에 보이는 것 하나를 짚고, "
    "거기서부터 말해 주세요."
)
# 마지막 꼬리질문인데 질문이 물은 것 가운데 아직 단서가 나오지 않은 것이 있고, 그것을 물음 하나로 떼어
# 가리킬 수 없을 때(물음이 하나뿐인 질문): 무엇이 빠졌는지는 말하지 않고 그쪽으로 돌린다.
TERM_REST_FOLLOW_UP = (
    "방금 '{term}'{rago} 하셨는데, 처음 질문에서 아직 말하지 않은 부분을 "
    "{where}에서 짚어 가며 설명해 주세요."
)
REST_FOLLOW_UP = (
    "처음 질문에서 아직 말하지 않은 부분이 있어요. 그 부분을 {where}에서 짚어 가며 설명해 주세요."
)
# 물음을 문장에서 떼어 내지 못했을 때(질문의 꼴을 알 수 없을 때).
PLAIN_STEER_FOLLOW_UP = (
    "방금 답만으로는 처음 질문이 물은 것이 잘 드러나지 않았어요. "
    "{where}에서 짚어 가며 다시 말해 주세요."
)
DETAIL_FOLLOW_UP = (
    "방금 하신 말을 {where}의 내용과 이어서, 예를 하나 들어 조금 더 구체적으로 말해 주세요."
)
# 모르겠다고 했거나 답이 거의 비었을 때: 범위를 좁혀 다시 권한다.
ENCOURAGE_FOLLOW_UP = (
    "괜찮아요. 한 번에 다 말하지 않아도 돼요. {where_eul} 다시 보면서, {topic}부터 "
    "하나만 말해 볼까요?"
)
ENCOURAGE_PLAIN_FOLLOW_UP = (
    "괜찮아요. 한 번에 다 말하지 않아도 돼요. {where_eul} 다시 보면서, 떠오르는 것 하나만 "
    "먼저 말해 볼까요?"
)
ENCOURAGE_AGAIN_FOLLOW_UP = (
    "천천히 해도 괜찮아요. {where}에서 가장 먼저 눈에 들어오는 것이 무엇인지부터 말해 볼까요?"
)

# 어느 답에나 붙는 말. 인용해 "그게 무엇을 가리키나요"라고 물어도 물은 것이 없다.
FILLER_TERMS = frozenset(
    {"수치", "값", "숫자", "결과", "내용", "부분", "생각", "이유", "원인", "판단", "근거", "자료",
     "기준", "정도", "경우", "방법", "방식", "문제", "설명", "질문", "대답", "답변", "정답", "표",
     "그래프", "그림", "문단", "과제", "보고서", "코드", "함수", "변수", "데이터", "느낌", "이해",
     "기억", "공부", "수업", "교수님", "선생님", "때문", "그것", "이것", "저것", "거기", "여기",
     "이거", "그거", "저거", "뭔가", "무엇", "자체", "관련", "의미", "차이", "영향", "상황", "상태",
     "과정", "순서", "단계", "중요", "사실", "그때", "이때", "처음", "마지막", "다음", "이번",
     "저희", "제가", "우리", "사람", "하나", "가지", "그런", "이런", "그렇게", "이렇게", "그래서",
     "그러니까", "약간", "조금", "많이", "제일", "가장", "일단", "보면", "보고", "어떤", "어떻게"}
)  # fmt: skip
# 단서 뒤에 붙어 남은 조사(`noun_like_terms`는 입말 조사와, 한 글자 낱말 뒤의 조사를 떼지 못한다)
_SPOKEN_PARTICLES = frozenset(
    {"한테", "에게", "이랑", "랑", "께", "하고", "마다", "밖에", "에서", "으로", "까지", "부터",
     "을", "를", "이", "가", "은", "는", "의", "에", "로", "와", "과", "도", "만"}
)  # fmt: skip
DUNNO_MARKERS = ("모르겠", "잘모르", "모릅니다", "몰라요", "기억이안", "기억안", "생각이안")
NEAR_EMPTY_CHARS = 5  # "네", "음…", "글쎄요"처럼 말한 것이 없는 답


def is_dunno(text: str) -> bool:
    """모르겠다고 했거나 말한 것이 거의 없는 답인가."""
    said = compact(text)
    return len(said) < NEAR_EMPTY_CHARS or any(marker in said for marker in DUNNO_MARKERS)


def _salient_term(
    transcript: str, question: Question, submission: Submission, glossary: Glossary
) -> str | None:
    """학생이 방금 쓴 말 중 꼬리질문에 인용할 낱말. 없으면 None.

    인용할 것이므로 학생 말에 **그대로** 있는 명사형 낱말만 고르고(비슷한 말·별칭·어간 조각은 인용하지
    않는다), 그 낱말이 이 질문과 이어져 있어야 한다: 기대 개념의 단서를 담고 있거나(3), 짚은 곳의 글에
    있거나(2), 제출물의 용어다(1). 질문과 상관없는 낱말, 어디에나 붙는 말(`FILLER_TERMS`)은 고르지
    않는다. 질문 문장에 이미 있던 말도 고르지 않는다(되받은 말을 인용해 봐야 새로 묻는 것이 없다)."""
    prompt = compact(question.prompt)
    anchor_text = anchor_source_text(submission, question.anchor)
    whole = submission_text(submission)
    cues = {compact(kw) for c in question.concepts for kw in c.keywords} - {""}
    candidates: list[tuple[int, str]] = []

    def add(term: str, tie: int) -> None:
        key = compact(term)
        if len(key) < 2 or key in FILLER_TERMS or not contains(transcript, term):
            return
        if key in prompt:
            return  # 질문에 있던 말을 되받은 것은 학생의 표현이 아니다
        candidates.append((tie, term))

    for match in re.findall(r"O\(\s*\w+\s*\)", transcript):
        notation = match.replace(" ", "")
        if compact(notation) in cues or contains(whole, notation):
            add(notation, 3)
    # 학생이 쓴 명사형 낱말(예: "딕셔너리는" → "딕셔너리")과 제출물의 용어
    said = [*noun_like_terms(transcript), *(t for t in glossary.terms if mentions(transcript, t))]
    for word in dict.fromkeys(said):
        if any(h in word for h in HEDGES):
            continue
        cue = next((c for c in sorted(cues) if c in compact(word)), None)
        if cue is not None:
            # 단서를 담은 낱말("수포음", "연쇄법칙") — 어간 조각("가파르")은 낱말이 아니다.
            # 조사가 붙어 남은 꼴("의사한테")은 단서만 인용한다.
            bare = word.startswith(cue) and word[len(cue) :] in _SPOKEN_PARTICLES
            add(cue if bare else word, 3)
        elif word.isascii() and word not in glossary.terms:
            continue  # 영어 낱말은 제출물의 용어(식별자)일 때만 — "the" 같은 말은 어디에나 있다
        elif contains(anchor_text, word):
            add(word, 2)
        elif len(word) >= 3 and contains(whole, word):
            add(word, 1)
    if not candidates:
        return None
    candidates.sort(key=lambda item: (-item[0], -len(item[1]), item[1]))
    return candidates[0][1]


# ── 질문 문장에서 물음을 떼어 낸다 ─────────────────────────────────────────

_SENTENCE_END = re.compile(r"(?<=[.?!])\s+")
# "…라고 쓰셨는데요, " — 여기까지는 상황 설명이고 물음은 그 뒤다.
_PREAMBLE = re.compile(r"[가-힣]데(?:요|도)?,\s+")
_REQUEST_END = re.compile(r"(?:주세요|보세요|주시겠어요|주실래요)$")
_QUESTION_END = re.compile(r"(?:[나까가]요|시겠어요)$")
_OBJECT_REQUEST = re.compile(
    r"^(?P<topic>.+[가-힣A-Za-z0-9)])(?:을|를|도)\s+(?:\S+\s+){0,3}\S+\s*"
    r"(?:주세요|보세요|주시겠어요|주실래요)$"
)
_MARKED = re.compile(r"표시한\s+(.{1,14}?)(?:에서|에는|에|을|를|의|은|는|이|가)(?=[\s,])")
_JONG_N, _JONG_L = 4, 8  # 받침 ㄴ·ㄹ
_QUOTE_MARKS = "'\"‘’“”「」『』"
# "표시한 문단에서 '…'라고 한 (방법을)", "(표시한 문단의) '…'라는 (내용이)" — 제출물을 인용해 자리를 가리킨 말
_QUOTED_LOCATOR = re.compile(
    r"(?:표시한\s+\S+(?:에서|의)\s+)?['‘][^'’]*['’](?:이?라고\s*(?:한|쓴|적은|하신|쓰신)|이?라는)\s*"
)
_QUOTED_TOKEN = re.compile(r"['‘]([^'’\s]{1,30})['’]")


def _jong(ch: str) -> int:
    return (ord(ch) - 0xAC00) % 28 if "가" <= ch <= "힣" else -1


def ask_clauses(prompt: str) -> list[str]:
    """질문 문장에서 물음만(차례대로). 상황 설명("…라고 쓰셨는데요,")과 평서문은 뺀다.

    "표시한 그래프에서 당량점을 정하셨는데, 곡선의 어떤 모양을 보고 거기라고 정했나요? 그 점의 pH가 …
    이유도 같이 말해 주세요." → ["곡선의 어떤 모양을 보고 거기라고 정했나요", "그 점의 pH가 … 이유도
    같이 말해 주세요"]"""
    asks: list[str] = []
    for sentence in _SENTENCE_END.split(prompt.strip()):
        marks = list(_PREAMBLE.finditer(sentence))
        clause = (sentence[marks[-1].end() :] if marks else sentence).strip().rstrip(".?! ")
        if clause and (_REQUEST_END.search(clause) or _QUESTION_END.search(clause)):
            asks.append(clause)
    return asks


def _unquoted(topic: str) -> str | None:
    """꼬리질문의 따옴표는 학생이 한 말에만 쓴다. 물음이 제출물을 인용해 자리를 가리켰으면 그 인용을
    "그 …"로 바꾸고, 따옴표로 감싼 이름(`'counts'`)은 따옴표만 벗긴다. 그래도 인용이 남으면 쓰지 않는다."""
    text = _QUOTED_TOKEN.sub(r"\1", _QUOTED_LOCATOR.sub("그 ", topic)).strip()
    return None if any(mark in text for mark in _QUOTE_MARKS) else text


def ask_topic(clause: str) -> str | None:
    """물음 하나를 "무엇이 아직 안 나왔는지"로 가리킬 수 있는 말로 바꾼다. 못 바꾸면 None.

    질문의 낱말을 그대로 두고 끝맺음만 바꾼다(새 사실을 더하지 않는다).
    - "…정했나요" → "…정했는지", "…어떻게 될까요" → "…어떻게 될지", "…무엇인가요" → "…무엇인지"
    - "…왜 문제인지 설명해 주세요" → "…왜 문제인지"
    - "…더 높게 나온 이유도 같이 말해 주세요" → "…더 높게 나온 이유"
    """
    topic = _embedded_question(clause.strip().rstrip(".?! "))
    return _unquoted(topic) if topic else None


def _embedded_question(text: str) -> str | None:
    if _REQUEST_END.search(text):
        for index in range(len(text) - 1, 0, -1):  # 마지막 "…는지/…ㄹ지"
            ends_word = index + 1 == len(text) or text[index + 1] in " ,도를"
            if text[index] == "지" and ends_word and _jong(text[index - 1]) in (_JONG_N, _JONG_L):
                return text[: index + 1]
        found = _OBJECT_REQUEST.match(text)
        return found.group("topic").strip() if found else None

    def embedded(match: re.Match[str]) -> str:
        before, ending = match.group(1), match.group(2)
        if ending == "나요":
            return f"{before}는지"
        if ending == "까요" and _jong(before) == _JONG_L:
            return f"{before}지"
        if ending == "가요" and _jong(before) == _JONG_N:
            return f"{before}지"
        return match.group(0)

    text = re.sub(r"시겠어요$", "실지", text)
    text = re.sub(r"([가-힣])(나요|까요|가요)(?=,|$)", embedded, text)
    return text if text.endswith("지") else None


def _pointer(anchor: Anchor) -> str:
    if isinstance(anchor, RegionAnchor):
        return {"table": "표시한 표", "figure": "표시한 그래프", "handwriting": "표시한 줄"}.get(
            anchor.region_kind.value, "표시한 문단"
        )
    return "표시한 문단"


def _where(question: Question) -> str:
    """그 자리를 가리키는 말. 코드는 줄 번호가 화면에 보이지만, 글·쪽 제출물의 쪽·문단 번호는 학생이
    기억하지 못한다 — 질문이 쓴 말("표시한 그래프 스케치")을 그대로 쓰고, 없으면 상자 종류로 부른다."""
    anchor = question.anchor
    if isinstance(anchor, CodeAnchor):
        return spoken_label(anchor.short_label())
    marked = _MARKED.search(question.prompt)
    if marked and not has_position_number(marked.group(1)):
        return f"표시한 {marked.group(1).strip()}"
    return _pointer(anchor)


def _unanswered_topic(question: Question, said: str) -> str | None:
    """질문의 물음 가운데 지금까지의 답에 단서가 하나도 나오지 않은 첫 물음(가리키는 말로). 없으면 None.

    기대 개념은 중요한 순서로 적혀 있고 물음도 그 순서를 따른다: i번째 개념은 i번째 물음에
    (물음이 더 적으면 마지막 물음에) 딸린 것으로 본다."""
    asks = ask_clauses(question.prompt)
    touched: set[int] = set()
    for index, concept in enumerate(question.concepts):
        if asks and any(mentions(said, kw) for kw in concept.keywords):
            touched.add(min(index, len(asks) - 1))
    return next((ask_topic(asks[n]) for n in range(len(asks)) if n not in touched), None)


class FakeFollowUpPolicy:
    """`FollowUpPolicy` 구현(규칙 기반). 학생의 직전 답과 질문 자신의 문장으로 꼬리질문을 만든다.

    - 직전 답에 이 질문과 이어진 낱말이 있으면 그 말을 인용한다. 없으면 인용하지 않는다.
    - 질문이 물은 것 가운데 지금까지의 답에 단서가 나오지 않은 물음이 있으면 그쪽으로 돌린다(무엇이
      답인지는 말하지 않는다 — 질문에 있던 말만 쓴다).
    - 모르겠다고 했거나 답이 거의 비었으면 범위를 좁혀 다시 권한다.
    두 번째 꼬리질문은 첫 꼬리 답이 짧거나 얼버무리거나("그냥", "빨라서"…) 기대 개념을 하나도 건드리지
    않을 때만 만든다. 앞에서 이미 한 꼬리질문과 같은 문장은 다시 쓰지 않는다.
    """

    async def decide(self, context: FollowUpContext) -> FollowUpDraft | None:
        last = context.turns[-1]
        question = context.question
        if not context.required:
            _, coverage = concept_coverage(last.transcript, question.concepts)
            if not is_vague(last.transcript) and coverage > 0:
                return None
        asked = {compact(turn.prompt) for turn in context.turns}
        for draft, quoted in self._candidates(context):
            if compact(draft.prompt) in asked:
                continue  # 같은 말을 되풀이하지 않는다
            if not _problems(context, draft, quoted):
                return draft
        return FollowUpDraft(prompt=SAFE_FOLLOW_UP, reason="근거 확인으로 일반 문장")

    @staticmethod
    def _candidates(context: FollowUpContext) -> list[tuple[FollowUpDraft, str]]:
        """쓸 수 있는 꼬리질문들(앞쪽이 먼저). 각 항목은 (초안, 인용한 학생 말)."""
        last = context.turns[-1]
        question = context.question
        submission = context.submission
        is_code = isinstance(question.anchor, CodeAnchor)
        where = _where(question)
        term = _salient_term(
            last.transcript, question, submission, Glossary.from_submission(submission)
        )
        said_so_far = " ".join(t.transcript for t in context.turns)
        topic = _unanswered_topic(question, said_so_far)
        covered, _ = concept_coverage(said_so_far, question.concepts)
        # 마지막 꼬리질문인데 질문의 핵심 가운데 아직 단서가 나오지 않은 것이 남았나
        rest = context.is_final and len(covered) < len(question.concepts)
        words = {
            "where": where,
            "where_eul": f"{where}{josa(where, '을', '를')}",
            "topic": topic or "",
            "t_ga": josa(topic or "", "이", "가"),
            "term": term or "",
            "i_ga": josa(term or "", "이", "가"),
            "rago": josa(term or "", "이라고", "라고"),
        }

        def draft(template: str, reason: str, quoted: str = "") -> tuple[FollowUpDraft, str]:
            return FollowUpDraft(prompt=template.format(**words), reason=reason), quoted

        no_term = "직전 답에서 이 질문과 이어진 표현을 찾지 못해"
        plain = draft(PLAIN_STEER_FOLLOW_UP, f"{no_term} 같은 곳을 다시 확인")
        if term is None and is_dunno(last.transcript):
            reason = "모르겠다고 해서 범위를 좁혀 다시 물음"
            # 아직 나오지 않은 물음이 있으면 그것부터 권한다(다 나왔으면 물음을 되풀이하지 않는다)
            options = [draft(ENCOURAGE_FOLLOW_UP, reason)] if topic else []
            return [
                *options,
                draft(ENCOURAGE_PLAIN_FOLLOW_UP, reason),
                draft(ENCOURAGE_AGAIN_FOLLOW_UP, reason),
            ]
        steer_reason = "질문이 물은 것 가운데 아직 나오지 않은 부분으로"
        if term is not None:
            said = f"'{term}'{words['rago']}"
            options = []
            if topic:
                options.append(draft(TERM_STEER_FOLLOW_UP, f"{said}만 해서 {steer_reason}", term))
            elif rest:
                options.append(draft(TERM_REST_FOLLOW_UP, f"{said}만 해서 {steer_reason}", term))
            detail = CODE_TERM_FOLLOW_UP if is_code else MATERIAL_TERM_FOLLOW_UP
            second = CODE_SECOND_FOLLOW_UP if is_code else MATERIAL_SECOND_FOLLOW_UP
            if context.required:
                detail_reason = f"{said} 한 말을 짚은 곳과 이어 확인"
                options += [draft(detail, detail_reason, term), draft(second, detail_reason, term)]
            else:
                options += [
                    draft(second, "첫 꼬리 답이 모호함", term),
                    draft(detail, "첫 꼬리 답이 모호함", term),
                ]
            return [*options, plain]
        if topic:
            return [
                draft(STEER_FOLLOW_UP, steer_reason),
                draft(STEER_AGAIN_FOLLOW_UP, steer_reason),
                plain,
            ]
        if rest:
            return [draft(REST_FOLLOW_UP, steer_reason), plain]
        return [draft(DETAIL_FOLLOW_UP, f"{no_term} 짚은 곳과 이어 다시 확인"), plain]


def _problems(context: FollowUpContext, draft: FollowUpDraft, quoted: str) -> list[str]:
    """근거 확인: 학생이 하지 않은 말을 인용하거나 제출물에 없는 사실·위치 번호를 말하면 쓰지 않는다."""
    return check_follow_up(
        context.submission,
        context.question.anchor,
        draft.prompt,
        context.turns[-1].transcript,
        quoted_phrase=quoted,
    )


# ── 평가 ─────────────────────────────────────────────────────────────────


def _quotes(turns: tuple[TurnRecord, ...], concepts: list[Concept], limit: int = 3) -> list[str]:
    quotes: list[str] = []
    for turn in turns:
        for sentence in split_sentences(turn.transcript):
            relevant = any(mentions(sentence, kw) for c in concepts for kw in c.keywords)
            if relevant and sentence in turn.transcript and sentence not in quotes:
                quotes.append(sentence)
            if len(quotes) >= limit:
                return quotes
    return quotes


class FakeAnswerEvaluator:
    """`AnswerEvaluator` 구현. 기대 개념의 키워드가 답에 나왔는지로 판정한다."""

    async def evaluate(self, context: EvaluationContext) -> QuestionAssessment:
        concepts = context.question.concepts
        main = [t for t in context.turns if t.kind is TurnKind.MAIN]
        follow = [t for t in context.turns if t.kind is TurnKind.FOLLOW_UP]
        _, main_coverage = concept_coverage(" ".join(t.transcript for t in main), concepts)
        follow_coverage: float | None = None
        if follow:
            _, follow_coverage = concept_coverage(" ".join(t.transcript for t in follow), concepts)
        explained, _ = concept_coverage(" ".join(t.transcript for t in context.turns), concepts)
        missing = [c for c in concepts if c not in explained]

        if not explained:
            verdict = Verdict.NOT_EXPLAINED
        elif missing:
            verdict = Verdict.PARTIAL
        else:
            verdict = Verdict.UNDERSTOOD
        collapsed = (
            follow_coverage is not None
            and follow_coverage == 0
            and all(is_vague(t.transcript) for t in follow)
        )
        if verdict is Verdict.UNDERSTOOD and collapsed:
            verdict = Verdict.PARTIAL  # 꼬리질문에서 같은 내용을 다시 설명하지 못함

        if verdict is Verdict.UNDERSTOOD:
            summary = "핵심 개념을 모두 자기 말로 설명함"
        elif verdict is Verdict.NOT_EXPLAINED:
            summary = "질문이 묻는 핵심 개념을 설명하지 못함"
        else:
            done = ", ".join(c.label for c in explained)
            todo = ", ".join(c.label for c in missing) or "꼬리질문에서의 재설명"
            summary = (
                f"{done}{josa(done, '은', '는')} 설명, {todo}{josa(todo, '은', '는')} 설명 못함"
            )
        return QuestionAssessment(
            verdict=verdict,
            summary=summary,
            evidence_quotes=tuple(_quotes(context.turns, explained)),
            concepts_explained=tuple(c.label for c in explained),
            concepts_missing=tuple(c.label for c in missing),
            main_coverage=round(main_coverage, 2),
            follow_up_coverage=None if follow_coverage is None else round(follow_coverage, 2),
        )


# ── 음성 인식 ────────────────────────────────────────────────────────────


def _kw(concept: Concept, index: int = 0) -> str:
    return concept.keywords[min(index, len(concept.keywords) - 1)]


def _honest_main(question: Question) -> str:
    """질문 순서별로 다른 '진짜 학생' 답변: 1번 충실, 2번 모호, 3번 일부만."""
    c = question.concepts
    if question.order == 2:
        return "음… 그냥 그게 더 빨라서요. 그렇게 배웠어요."
    first = f"음, 제 생각에는 {c[0].label}{josa(c[0].label, '이', '가')} 제일 커요."
    if question.order == 3 or len(c) < 2:
        return f"{first} 나머지는… 어, 잘 기억이 안 나요."
    rest = " 그리고 ".join(f"{concept.label}, 이것도 있고요" for concept in c[1:])
    return f"{first} {rest}. 약간 그런 차이라서 이렇게 짰어요."


def _honest_follow_up(question: Question, follow_up_number: int) -> str:
    c = question.concepts
    if question.order == 2 and follow_up_number == 1:
        return "아마 그냥 찾는 게 빨라서요."
    if question.order == 3:
        return f"음, 예를 들면… {c[0].label} 쪽이에요. 직접 해 봤을 때 그랬어요."
    labels = ", 그리고 ".join(concept.label for concept in c)
    return f"아 그러니까요, {labels}… 이런 거요. 직접 돌려 보면 그렇게 돼요."


def _relayed_main(question: Question) -> str:
    """다른 화면의 글을 읽는 듯한 문어체 답변(모든 개념을 매끄럽게 나열)."""
    parts = [
        f"첫째, {c.label}의 측면에서 {_kw(c)}{josa(_kw(c), '을', '를')} 활용할 수 있습니다."
        for c in question.concepts[:1]
    ]
    parts += [
        f"둘째, {c.label}의 관점에서 {_kw(c)}{josa(_kw(c), '이', '가')} 중요합니다."
        for c in question.concepts[1:2]
    ]
    return (
        f"해당 부분은 {question.topic}{josa(question.topic, '과', '와')} 관련된 설계 결정입니다. "
        + " ".join(parts)
        + " 따라서 이러한 방식은 효율성과 정확성을 동시에 확보할 수 있으므로 적절한 선택입니다."
    )


_RELAYED_FOLLOW_UPS = ("아… 그건… 잘 모르겠어요.", "그냥 그렇게 하는 게 좋다고 해서요.")


class FakeSpeechTranscriber:
    """`SpeechTranscriber` 구현. 오디오는 보지 않고, 질문·턴·시나리오별 준비된 전사본을 돌려준다."""

    async def transcribe(self, request: TranscriptionRequest) -> str:
        question = request.question
        if request.scenario is DemoScenario.RELAYED:
            if request.turn_kind is TurnKind.MAIN:
                if question.order == 1:  # 음성 비서에게 묻듯 질문을 먼저 소리 내어 읽는다
                    return f"{question.prompt} {_relayed_main(question)}"
                return _relayed_main(question)
            return _RELAYED_FOLLOW_UPS[request.attempt_number % len(_RELAYED_FOLLOW_UPS)]
        if request.turn_kind is TurnKind.MAIN:
            if request.attempt_number > 1:
                return _honest_main(question).replace("음… 그냥", "아 다시 말하면,")
            return _honest_main(question)
        follow_up_number = 2 if request.turn_index >= 2 else 1
        return _honest_follow_up(question, follow_up_number)


# ── 시연용 타이밍 ─────────────────────────────────────────────────────────


class FakeTelemetrySimulator:
    """`TelemetrySimulator` 구현. 시나리오에 맞는 타이밍을 만든다(질문 표시 시각 = base_ms).

    relayed(낭독) 시나리오는 질문마다 다른 모습을 보인다.
    - 1번: 질문 문장을 소리 내어 읽고(음성 비서에게 묻듯) 잠시 뒤 매끄럽게 읽어 내려감
    - 2번: 11초 넘게 침묵한 뒤 쉼 없이 고르게 읽음
    - 3번: 읽던 중 끼어들기 질문이 뜨자 9초 넘게 멈춤
    꼬리질문에서는 짧게 더듬고, 2번 질문에서는 잠깐 다른 화면으로 나갔다 온다.
    """

    def simulate(self, request: TelemetrySimulation) -> ClientTelemetry | None:
        total_ms = int(request.duration_sec * 1000)
        if request.scenario is DemoScenario.RELAYED:
            relative = self._relayed(request.question, request.turn_kind, total_ms)
        else:
            relative = self._natural(total_ms, onset=1_600, seed=request.transcript)
        return _shift(relative, request.base_ms)

    @staticmethod
    def _natural(total_ms: int, onset: int, seed: str) -> ClientTelemetry:
        """말하다 멈추고 생각하는 자연스러운 발화: 쉼이 잦고 길이가 들쭉날쭉하다."""
        segments: list[tuple[int, int]] = []
        cursor = onset
        lengths = (2_300, 900, 3_100, 1_400, 2_600, 700, 1_900)
        pauses = (900, 1_400, 600, 1_800, 800, 1_200)
        i = _stable_index(seed, len(lengths))
        while cursor < total_ms - 500:
            end = min(total_ms, cursor + lengths[i % len(lengths)])
            segments.append((cursor, end))
            cursor = end + pauses[i % len(pauses)]
            i += 1
        return ClientTelemetry(
            shown_at_ms=0,
            record_started_ms=60,
            speech_onset_ms=onset,
            speech_segments=tuple(segments),
        )

    @staticmethod
    def _fluent(start: int, stop: int) -> list[tuple[int, int]]:
        segments: list[tuple[int, int]] = []
        cursor = start
        while cursor < stop - 300:
            end = min(stop, cursor + 4_200)
            segments.append((cursor, end))
            cursor = end + 120
        return segments

    def _relayed(self, question: Question, kind: TurnKind, total_ms: int) -> ClientTelemetry:
        if kind is TurnKind.FOLLOW_UP:
            hidden = (
                (
                    VisibilityEvent(type="hidden", at_ms=900),
                    VisibilityEvent(type="visible", at_ms=2_600),
                )
                if question.order == 2
                else ()
            )
            return ClientTelemetry(
                shown_at_ms=0,
                record_started_ms=50,
                speech_onset_ms=3_400,
                speech_segments=((3_400, 4_700), (6_900, 7_800)),
                visibility_events=hidden,
            )
        if question.order == 1:
            segments = [(1_800, 6_500), *self._fluent(11_400, total_ms)]
            return ClientTelemetry(
                shown_at_ms=0, record_started_ms=40, speech_onset_ms=1_800,
                speech_segments=tuple(segments),
            )  # fmt: skip
        if question.order == 3 and question.interjections:
            shown = InterjectionShown(id=question.interjections[0].id, at_ms=12_000)
            segments = [*self._fluent(6_000, 13_000), *self._fluent(21_500, total_ms)]
            return ClientTelemetry(
                shown_at_ms=0, record_started_ms=40, speech_onset_ms=6_000,
                speech_segments=tuple(segments), interjections_shown=(shown,),
            )  # fmt: skip
        return ClientTelemetry(
            shown_at_ms=0, record_started_ms=40, speech_onset_ms=11_400,
            speech_segments=tuple(self._fluent(11_400, total_ms)),
        )  # fmt: skip


def _shift(t: ClientTelemetry, base: int) -> ClientTelemetry:
    """질문 표시 0ms 기준 타이밍을 실제 시각(base_ms)으로 옮긴다."""

    def at(value: int | None) -> int | None:
        return None if value is None else value + base

    return ClientTelemetry(
        shown_at_ms=at(t.shown_at_ms),
        record_started_ms=at(t.record_started_ms),
        speech_onset_ms=at(t.speech_onset_ms),
        speech_segments=tuple((a + base, b + base) for a, b in t.speech_segments),
        visibility_events=tuple(
            VisibilityEvent(type=e.type, at_ms=e.at_ms + base) for e in t.visibility_events
        ),
        interjections_shown=tuple(
            InterjectionShown(id=i.id, at_ms=i.at_ms + base) for i in t.interjections_shown
        ),
    )
