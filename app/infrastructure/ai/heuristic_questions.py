"""규칙 기반 질문 생성기.

네트워크 없이 동작하는 결정적 생성기로, 체험(fake) 모드의 질문 생성기이자
Claude 질문 생성이 실패했을 때의 대체 경로다. 세션마다 다른 조합이 나오도록 난수 생성기를
주입받는다.

- 코드: 한 줄짜리 문법이 아니라 **함수 단위**로 묻는다 — 프로그램 전체 흐름(여러 함수를 잇는
  함수), 값을 다듬는 단계가 세기·비교보다 먼저 와야 하는 이유, 결과를 쌓는 방식과 입력이 클 때,
  함수가 가정한 입력과 벗어난 입력의 처리, 정렬 기준과 같은 값의 순서, 함수의 역할·다시 짠다면.
  앵커는 함수 범위(머리 줄 강조), 질문에는 함수 이름만 나오고 줄 번호는 나오지 않는다.
- 글: 인과·수치·한계·제안·결론 문단을 찾아 그 문단의 문장을 그대로 인용해 묻는다. 쪽·문단 번호는
  말하지 않고 "표시한 문단"으로 가리킨다.
- 쪽: `page_questions` 참고.

모든 초안은 앵커 원문에서 그대로 따 온 근거 인용(`evidence`)을 달고, 만든 뒤 `check_question`·
`check_tap`·`trivia_reasons`로 스스로 확인해 걸리는 후보는 버린다.
"""

from __future__ import annotations

import hashlib
import random
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from app.application.ports import QuestionBrief
from app.domain.glossary import Glossary
from app.domain.grounding import check_question, check_tap, submission_text, tap_target_text
from app.domain.question import Concept, Lens, QuestionDraft, clamp_topic
from app.domain.question_quality import trivia_reasons
from app.domain.submission import CodeChunk, DocumentChunk, MaterialKind, Submission
from app.domain.tap import TapChoice, TapChoiceKind, TapTask
from app.infrastructure.ai.interjections import build_interjections
from app.infrastructure.ai.page_questions import (
    POSITION_REF,
    ROLE_TEMPLATES,
    TEXT_PLAIN,
    assign_goals,
    clip,
    key_sentence,
    own_terms,
    page_questions,
    short_phrase,
    text_role,
)
from app.infrastructure.ai.terms import noun_like_terms

__all__ = ["HeuristicQuestionGenerator", "noun_like_terms"]

TAP_TIME_LIMIT_SEC = 20
TAP_WINDOW = 4
TAP_MAX_CHOICES = 12
FUNCTION_SCAN_MAX_LINES = 200
BLOCK_MAX_LINES = 15


def _c(label: str, *keywords: str) -> Concept:
    return Concept(label=label, keywords=keywords)


# ── 코드: 함수 찾기 ──────────────────────────────────────────────────────────

_PY_DEF = re.compile(r"^(\s*)(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(")
_JS_DEF = re.compile(
    r"^(\s*)(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("
    r"|^(\s*)(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?"
    r"(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
)
_C_DEF = re.compile(
    r"^(\s*)(?:(?:public|private|protected|static|final|virtual|inline|override|async|func|fn)\s+)*"
    r"(?:[A-Za-z_][\w<>\[\],*&:]*\s+)?([A-Za-z_]\w*)\s*\([^;]*\)\s*(?:->\s*[\w<>\[\], &*]+)?"
    r"(?:throws\s+[\w.,\s]+)?\s*\{?\s*$"
)
_NOT_FUNCTIONS = frozenset(
    {"if", "for", "while", "switch", "catch", "return", "else", "elif", "new", "with", "print"}
)
_LOOP = re.compile(r"^\s*(?:for|while)\b|\.forEach\(|\.map\(")
_ACCUMULATE = re.compile(
    r"^\s*([A-Za-z_]\w*)\[[^\]]+\]\s*(?:\+?=)|^\s*([A-Za-z_]\w*)\s*\+=|"
    r"^\s*([A-Za-z_]\w*)\.(?:append|push|add)\("
)
_GUARD_HEAD = re.compile(r"^\s*(?:if|elif|else\s+if)\b")
_GUARD_EXIT = re.compile(r"\b(?:continue|return|raise|throw|break)\b")
_HANDLER = re.compile(r"^\s*(?:except\b|\}?\s*catch\b)")
_ORDERING = re.compile(r"\bsorted\(|\.sort\(|\.sortBy\(|\bsort\(")
_NORMALIZE = re.compile(
    r"\.lower\(|\.upper\(|\.strip\(|\.casefold\(|re\.sub\(|\.replace\(|toLowerCase\(|\.trim\("
)
_COMMENT = re.compile(r"^\s*(?:#|//|/\*|\*|\"\"\"|''')")


@dataclass(frozen=True, slots=True)
class CodeFunction:
    chunk: CodeChunk
    name: str
    start: int  # 머리 줄
    end: int

    def body(self) -> list[tuple[int, str]]:
        return [(n, self.chunk.line(n)) for n in range(self.start + 1, self.end + 1)]

    @property
    def size(self) -> int:
        return sum(1 for _, text in self.body() if text.strip() and not _COMMENT.match(text))


def _def_match(text: str) -> tuple[int, str] | None:
    for pattern in (_PY_DEF, _JS_DEF):
        m = pattern.match(text)
        if m:
            groups = [g for g in m.groups()]
            indent = next(g for g in groups[0::2] if g is not None)
            name = next(g for g in groups[1::2] if g is not None)
            return len(indent.expandtabs(4)), name
    m = _C_DEF.match(text)
    if m and m.group(2) not in _NOT_FUNCTIONS and not text.strip().startswith(("return", "else")):
        return len(m.group(1).expandtabs(4)), m.group(2)
    return None


def _function_end(chunk: CodeChunk, start: int, indent: int) -> int:
    last = min(chunk.last_line, start + FUNCTION_SCAN_MAX_LINES)
    head = chunk.line(start)
    braces = "{" in head or ("{" in chunk.line(start + 1) if chunk.contains(start + 1) else False)
    if braces and not head.rstrip().endswith(":"):
        depth, seen = 0, False
        for n in range(start, last + 1):
            text = chunk.line(n)
            depth += text.count("{") - text.count("}")
            seen = seen or "{" in text
            if seen and depth <= 0:
                return n
        return last
    end = start
    for n in range(start + 1, last + 1):
        text = chunk.line(n)
        if not text.strip():
            continue
        if len(text.expandtabs(4)) - len(text.expandtabs(4).lstrip()) <= indent:
            break
        end = n
    return end


def find_functions(submission: Submission) -> list[CodeFunction]:
    """제출 코드 속 함수(메서드 포함)와 그 범위."""
    found: list[CodeFunction] = []
    for chunk in submission.code_chunks:
        for number in range(chunk.first_line, chunk.last_line + 1):
            hit = _def_match(chunk.line(number))
            if hit is None:
                continue
            indent, name = hit
            end = _function_end(chunk, number, indent)
            if end > number:
                found.append(CodeFunction(chunk, name, number, end))
    return found


# ── 코드: 질문 거리 ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CodeAngle:
    """함수에서 물을 거리 한 종류."""

    kind: str
    weight: float
    prompts: tuple[str, ...]  # {fn}, {callees}, {callee}, {var}
    topic: str
    intent: str
    lens: Lens
    concepts: tuple[Concept, ...]
    follow_up_hint: str


ANGLES: dict[str, CodeAngle] = {
    a.kind: a
    for a in (
        CodeAngle(
            kind="flow",
            weight=6.0,
            prompts=(
                "{fn} 함수는 {callees} 순서로 일을 나눠 맡기는데요, 입력이 들어와 결과가 나오기까지 "
                "데이터가 단계마다 어떤 모양으로 바뀌는지, 그리고 왜 이렇게 단계를 나눴는지 "
                "설명해 주세요.",
                "{fn} 함수에서 시작해 결과가 나오기까지 프로그램 전체가 어떤 흐름으로 움직이는지, "
                "{callees}가 각각 무엇을 넘겨받고 무엇을 돌려주는지, 그리고 왜 이렇게 단계를 "
                "나눴는지 이어서 설명해 주세요.",
            ),
            topic="프로그램 전체 흐름",
            intent="여러 함수가 어떤 순서로 무엇을 주고받는지, 단계를 나눈 이유를 아는지",
            lens=Lens.CONNECTION,
            concepts=(
                _c("단계별 데이터 흐름", "흐름", "차례", "먼저", "다음", "넘겨", "돌려", "순서"),
                _c("단계를 나눈 이유", "나눠", "나눈", "분리", "따로", "재사용", "테스트", "역할"),
            ),
            follow_up_hint="그 흐름에서 한 단계를 빼거나 합치면 무엇이 불편해지는지 말해 주세요.",
        ),
        CodeAngle(
            kind="preprocess",
            weight=6.0,
            prompts=(
                "{fn} 함수는 값을 쓰기 전에 {callee} 함수를 먼저 거치게 했는데요, 이 단계가 왜 "
                "먼저 와야 하는지, 빼거나 순서를 바꾸면 결과가 어떻게 달라지는지 예를 들어 "
                "설명해 주세요.",
            ),
            topic="다듬는 단계의 순서",
            intent="값을 다듬는(정규화) 단계가 세기·비교보다 먼저 와야 하는 이유를 아는지",
            lens=Lens.WHAT_IF,
            concepts=(
                _c(
                    "먼저 다듬는 이유", "먼저", "전에", "같은", "합쳐", "통일", "대소문자", "구두점"
                ),
                _c("빼거나 바꾸면", "달라", "따로", "나뉘", "다르게", "중복", "섞여", "빠지"),
            ),
            follow_up_hint="그 단계를 빼면 결과가 어떻게 달라지는지 실제 예를 하나 들어 주세요.",
        ),
        CodeAngle(
            kind="accumulate",
            weight=5.5,
            prompts=(
                "{fn} 함수가 반복하면서 결과를 '{var}'에 쌓아 가는 방식을 설명해 주세요. "
                "입력이 아주 커지면 이 방식에서 시간과 메모리 중 어디가 먼저 부담이 될지도 "
                "말해 주세요.",
                "{fn} 함수는 '{var}'에 값을 쌓아 가는데요, 이 방식을 고른 이유와, 입력이 아주 "
                "클 때 이 함수가 어떻게 동작할지 설명해 주세요.",
            ),
            topic="결과를 쌓는 방식",
            intent="핵심 처리 방식과 그 비용(입력이 클 때)을 설명할 수 있는지",
            lens=Lens.PROCESS,
            concepts=(
                _c("쌓는 방식", "누적", "더해", "하나씩", "키", "딕셔너리", "해시", "세"),
                _c(
                    "입력이 클 때",
                    "커지",
                    "많아",
                    "메모리",
                    "시간",
                    "한 번",
                    "선형",
                    "O(1)",
                    "O(n)",
                ),
            ),
            follow_up_hint="입력이 지금보다 백 배 커지면 어느 부분부터 느려질지 말해 주세요.",
        ),
        CodeAngle(
            kind="guard",
            weight=4.5,
            prompts=(
                "{fn} 함수는 어떤 입력이 들어온다고 가정하고 짜여 있나요? 그 가정에서 벗어나는 "
                "입력을 이 함수가 어떻게 걸러 내는지, 아직 못 걸러 내는 경우가 있다면 무엇인지도 "
                "말해 주세요.",
            ),
            topic="입력 가정과 예외",
            intent="함수가 가정한 입력과, 벗어난 입력을 어떻게 처리하는지 아는지",
            lens=Lens.WHAT_IF,
            concepts=(
                _c("가정한 입력", "가정", "정상", "형식", "기대", "들어온다"),
                _c(
                    "벗어난 입력 처리",
                    "비었",
                    "빈",
                    "없으면",
                    "예외",
                    "에러",
                    "오류",
                    "건너",
                    "걸러",
                ),
            ),
            follow_up_hint="그 함수가 아직 못 걸러 내는 입력을 하나 들고, 그때 어떻게 되는지 말해 주세요.",
        ),
        CodeAngle(
            kind="ordering",
            weight=4.5,
            prompts=(
                "{fn} 함수가 결과의 순서를 정하는 기준을 설명해 주세요. 기준값이 같은 항목이 "
                "여럿일 때는 어떻게 되는지, 그게 이 프로그램의 목적에 괜찮은지도 말해 주세요.",
            ),
            topic="정렬 기준",
            intent="결과 순서를 정하는 기준과 같은 값의 처리(트레이드오프)를 아는지",
            lens=Lens.EVIDENCE,
            concepts=(
                _c("정렬 기준", "기준", "정렬", "큰 순", "많은 순", "내림차순", "key"),
                _c("같은 값의 순서", "같으면", "동점", "순서", "안정", "먼저 나온", "원래"),
            ),
            follow_up_hint="같은 값이 여럿일 때 원하는 순서가 따로 있다면 어떻게 바꿀지 말해 주세요.",
        ),
        CodeAngle(
            kind="role",
            weight=2.0,
            prompts=(
                "{fn} 함수가 프로그램 전체에서 맡은 역할은 무엇이고, 다른 부분과 무엇을 "
                "주고받나요? 이 일을 따로 함수로 떼어 둔 이유도 말해 주세요.",
            ),
            topic="함수의 역할",
            intent="함수의 역할과 다른 부분과의 연결을 아는지",
            lens=Lens.CONNECTION,
            concepts=(
                _c("함수의 역할", "역할", "맡", "하는 일", "담당"),
                _c("다른 부분과의 연결", "부르", "호출", "넘겨", "받아", "연결", "돌려"),
            ),
            follow_up_hint="그 함수가 없다면 어느 부분이 어떻게 바뀌어야 하는지 말해 주세요.",
        ),
        CodeAngle(
            kind="redesign",
            weight=1.5,
            prompts=(
                "{fn} 함수를 다시 짠다면 무엇을 바꾸고 싶나요? 지금 방식의 한계와, 바꿨을 때 "
                "얻는 것과 잃는 것을 함께 말해 주세요.",
            ),
            topic="다시 짠다면",
            intent="자기 코드의 한계와 개선 방향을 판단할 수 있는지",
            lens=Lens.ALTERNATIVE,
            concepts=(
                _c("지금 방식의 한계", "한계", "문제", "느리", "불편", "약점", "못"),
                _c("바꿨을 때의 득실", "바꾸", "대신", "얻", "잃", "장점", "단점"),
            ),
            follow_up_hint="그렇게 바꾸면 잃는 것은 무엇인지도 말해 주세요.",
        ),
    )
}
BLOCK_ANGLE = CodeAngle(
    kind="block",
    weight=1.0,
    prompts=(
        "표시한 부분의 코드가 프로그램 전체에서 맡은 역할은 무엇이고, 이 부분을 빼거나 바꾸면 "
        "결과가 어떻게 달라지나요?",
    ),
    topic="이 부분의 역할",
    intent="코드 부분의 역할과 전체 흐름에서의 의미를 아는지",
    lens=Lens.CONNECTION,
    concepts=(
        _c("이 부분의 역할", "역할", "하는 일", "계산", "저장", "반환", "만들"),
        _c("빼거나 바꾸면", "없으면", "빠지면", "달라", "에러", "오류", "바꾸면"),
    ),
    follow_up_hint="이 부분에 실제 값을 넣어 한 번 실행된다고 생각하고 결과를 말해 주세요.",
)


@dataclass(frozen=True, slots=True)
class _CodeCandidate:
    angle: CodeAngle
    function: CodeFunction | None
    chunk: CodeChunk
    start: int
    end: int
    weight: float
    fill: dict[str, str] = field(default_factory=dict)
    evidence_lines: tuple[int, ...] = ()
    tap_lines: tuple[int, ...] = ()
    tap_prompt: str = ""


def _calls(fn: CodeFunction, names: set[str]) -> list[tuple[str, int]]:
    """fn 몸통에서 부르는 (제출물에 정의된) 함수와 처음 부른 줄, 부른 순서대로."""
    seen: dict[str, tuple[int, int]] = {}
    for number, text in fn.body():
        if _COMMENT.match(text):
            continue
        for m in re.finditer(r"(?<![\w.])([A-Za-z_]\w*)\s*\(", text):
            name = m.group(1)
            if name in names and name != fn.name and name not in seen:
                seen[name] = (number, -m.start())  # 한 줄에 겹쳐 부르면 안쪽이 먼저 돈다
    ordered = sorted(seen.items(), key=lambda item: item[1])
    return [(name, line) for name, (line, _) in ordered]


def _call_line(fn: CodeFunction, callee: str) -> int | None:
    for number, text in fn.body():
        if re.search(rf"(?<![\w.]){re.escape(callee)}\s*\(", text):
            return number
    return None


def _guard_lines(fn: CodeFunction) -> list[int]:
    body = fn.body()
    lines: list[int] = []
    for index, (number, text) in enumerate(body):
        if _HANDLER.match(text):
            lines.append(number)
        elif _GUARD_HEAD.match(text):
            following = next((t for _, t in body[index + 1 :] if t.strip()), "")
            if _GUARD_EXIT.search(text.split(":", 1)[-1]) or _GUARD_EXIT.search(following):
                lines.append(number)
    return lines


def _angles_for(fn: CodeFunction, functions: dict[str, CodeFunction]) -> list[_CodeCandidate]:
    body = fn.body()
    size = fn.size
    if size < 1:
        return []
    scale = min(1.0, 0.35 + size / 12)
    names = set(functions)
    calls = _calls(fn, names)
    found: list[_CodeCandidate] = []

    def add(
        kind: str,
        fill: dict[str, str],
        evidence: list[int],
        taps: list[int],
        tap: str,
        *,
        factor: float = 1.0,
    ) -> None:
        angle = ANGLES[kind]
        found.append(
            _CodeCandidate(
                angle=angle,
                function=fn,
                chunk=fn.chunk,
                start=fn.start,
                end=fn.end,
                weight=angle.weight * scale * factor,
                fill={"fn": fn.name, **fill},
                evidence_lines=tuple(dict.fromkeys(evidence)),
                tap_lines=tuple(taps),
                tap_prompt=tap,
            )
        )

    if len(calls) >= 2:
        callee_names = [name for name, _ in calls[:4]]
        last_name, last_line = calls[min(len(calls), 4) - 1]
        add(
            "flow",
            {"callees": ", ".join(callee_names)},
            [line for _, line in calls[:2]],
            [last_line],
            f"{last_name} 함수를 부르는 줄을 눌러 보세요",
        )
    normalizers = [
        (name, line)
        for name, line in calls
        if any(_NORMALIZE.search(t) for _, t in functions[name].body())
    ]
    loop = any(_LOOP.search(t) for _, t in body)
    if normalizers and len(body) >= 3:
        name, line = normalizers[0]
        add(
            "preprocess", {"callee": name}, [line], [line], f"{name} 함수를 부르는 줄을 눌러 보세요"
        )
    if loop:
        for number, text in body:
            m = _ACCUMULATE.match(text)
            if m:
                var = next(g for g in m.groups() if g)
                if var in ("self", "this"):
                    continue
                add(
                    "accumulate",
                    {"var": var},
                    [number],
                    [number],
                    f"'{var}'에 값을 쌓는 줄을 눌러 보세요",
                    factor=0.5 if m.group(3) else 1.0,  # 목록에 덧붙이기는 세기보다 덜 중요
                )
                break
    guards = _guard_lines(fn)
    if guards and size >= 3:
        add("guard", {}, guards[:2], guards[:3], "예외적인 입력을 걸러 내는 조건을 눌러 보세요")
    for number, text in body:
        if _ORDERING.search(text):
            add("ordering", {}, [number], [number], "결과의 순서를 정하는 줄을 눌러 보세요")
            break
    returns = [n for n, t in body if re.match(r"^\s*return\b", t)]
    key = max(
        (n for n, t in body if t.strip() and not _COMMENT.match(t)),
        key=lambda n: len(re.findall(r"[A-Za-z_]\w*", fn.chunk.line(n))),
        default=fn.start,
    )
    role_tap = (
        (returns[-1:], "이 함수가 결과를 돌려주는 줄을 눌러 보세요")
        if returns
        else ([fn.start], "이 함수가 시작되는 줄을 눌러 보세요")
    )
    for kind in ("role", "redesign"):
        add(kind, {}, [key, *returns[-1:]], role_tap[0], role_tap[1])
    return found


def _block_candidates(submission: Submission, taken: set[tuple[str, int]]) -> list[_CodeCandidate]:
    """함수를 못 찾았을 때: 빈 줄로 나뉜 코드 덩어리(식별자가 많은 순)."""
    found: list[tuple[int, _CodeCandidate]] = []
    for chunk in submission.code_chunks:
        start: int | None = None
        for number in range(chunk.first_line, chunk.last_line + 2):
            text = chunk.line(number) if chunk.contains(number) else ""
            if text.strip() and start is None:
                start = number
            if (not text.strip() or number - (start or number) >= BLOCK_MAX_LINES) and start:
                end = number - 1
                code = [
                    n
                    for n in range(start, end + 1)
                    if not _COMMENT.match(chunk.line(n))
                    and not re.match(r"^\s*(?:import|from|#include|using)\b", chunk.line(n))
                ]
                if len(code) >= 3 and (chunk.path, start) not in taken:
                    score = sum(len(re.findall(r"[A-Za-z_]\w*", chunk.line(n))) for n in code)
                    key = max(code, key=lambda n: len(chunk.line(n).strip()))
                    found.append(
                        (
                            score,
                            _CodeCandidate(
                                angle=BLOCK_ANGLE,
                                function=None,
                                chunk=chunk,
                                start=start,
                                end=end,
                                weight=BLOCK_ANGLE.weight,
                                evidence_lines=(key,),
                                tap_lines=(start,),
                                tap_prompt="방금 질문이 가리킨 부분이 시작되는 줄을 눌러 보세요",
                            ),
                        )
                    )
                start = number if text.strip() else None
    found.sort(key=lambda item: -item[0])
    return [c for _, c in found]


def code_tap_task(chunk: CodeChunk, anchor_line: int, target_line: int, prompt: str) -> TapTask:
    """질문 줄과 정답 줄을 포함하는 주변 줄들을 보기로 하는 탭 과제."""
    return code_lines_tap_task(chunk, anchor_line, (target_line,), prompt)


def code_lines_tap_task(
    chunk: CodeChunk, anchor_line: int, targets: tuple[int, ...], prompt: str
) -> TapTask:
    """정답 줄이 여럿일 수 있는 줄 탭 과제(정답들과 그 주변 줄이 보기)."""
    first, last = min((anchor_line, *targets)), max((anchor_line, *targets))
    low = max(chunk.first_line, first - TAP_WINDOW)
    high = min(chunk.last_line, last + TAP_WINDOW)
    numbers = [n for n in range(low, high + 1) if chunk.line(n).strip() or n in targets]
    if len(numbers) > TAP_MAX_CHOICES:
        centre = targets[0]
        keep = sorted(numbers, key=lambda n: (n not in targets, abs(n - centre)))
        numbers = sorted(keep[:TAP_MAX_CHOICES])
    choices = tuple(
        TapChoice(id=str(n), label=f"{n}행", text=chunk.line(n).rstrip()) for n in numbers
    )
    return TapTask(
        prompt=prompt,
        time_limit_sec=TAP_TIME_LIMIT_SEC,
        choice_kind=TapChoiceKind.LINE,
        choices=choices,
        correct=frozenset(str(n) for n in targets if str(n) in {c.id for c in choices}),
    )


def _passes(submission: Submission, draft: QuestionDraft) -> bool:
    result = check_question(submission, draft.anchor, draft.prompt, draft.evidence)
    target = tap_target_text(submission, draft.anchor, draft.tap_task)
    return (
        not result.hard
        and bool(result.evidence)
        and bool(draft.tap_task.correct)
        and not check_tap(target, draft.tap_task.prompt)
        and not trivia_reasons(draft.prompt)
    )


# ── 글 ──────────────────────────────────────────────────────────────────────

DOC_ROLE_WEIGHTS = {
    "limitation": 4.0,
    "causal": 4.0,
    "numeric": 3.6,
    "proposal": 3.2,
    "conclusion": 3.0,
    "method": 3.4,
    "general": 1.0,
}
DOC_GENERAL = (
    "{where}에서 '{phrase}'라고 쓰셨는데, 이 주장을 뒷받침하는 근거는 무엇이고, "
    "그 근거가 충분하다고 본 이유를 설명해 주세요."
)
DOC_FOLLOW_UPS = {
    "causal": "그 과정이 실제로 어떤 순서로 일어나는지 한 단계씩 말해 주세요.",
    "numeric": "그 차이가 의미 있는 차이라고 볼 수 있는 이유도 말해 주세요.",
    "limitation": "그 한계 때문에 결론에서 어떤 말은 할 수 없는지 예를 들어 주세요.",
    "proposal": "그 방법으로도 해결되지 않는 부분이 있다면 무엇인지 말해 주세요.",
    "conclusion": "결론에서 가장 약한 근거는 무엇이라고 생각하는지 말해 주세요.",
    "method": "그 방법 대신 다른 방법을 썼다면 결과가 어떻게 달라졌을지 말해 주세요.",
    "general": "그 주장을 뒷받침하는 근거를 하나만 구체적으로 말해 주세요.",
}
DOC_CONCEPTS = {
    "causal": _c("작동 원리 설명", "그래서", "때문", "과정", "원리", "왜냐하면"),
    "numeric": _c("비교 기준", "비교", "보다", "차이", "집단", "기준"),
    "limitation": _c("인과 해석의 한계", "인과", "반대", "방향", "변수", "통제", "상관"),
    "proposal": _c("문제와 해결의 연결", "해결", "확인", "실험", "바꿔", "직접"),
    "conclusion": _c("근거와 결론의 연결", "결과", "근거", "앞에서", "그래서", "이어"),
    "method": _c("방법을 고른 이유", "방법", "이유", "대상", "측정", "수집", "영향"),
    "general": _c("핵심 주장", "주장", "핵심", "근거"),
}
DOC_TOPICS = {
    "causal": "인과 주장의 근거",
    "numeric": "수치의 의미",
    "limitation": "연구의 한계",
    "proposal": "제안의 근거",
    "conclusion": "결론의 연결",
    "method": "방법의 선택",
    "general": "문단의 핵심 주장",
}
DOC_INTENTS = {
    "causal": "인과 설명의 메커니즘을 자기 말로 설명할 수 있는지",
    "numeric": "제시한 수치의 출처와 비교 기준, 해석을 이해하는지",
    "limitation": "연구 결과의 한계가 결론에 주는 영향과 보완 방법을 아는지",
    "proposal": "제안과 앞선 문제 제기의 논리적 연결을 이해하는지",
    "conclusion": "결론이 근거에서 도출되는 과정을 이해하는지",
    "method": "조사·실험 방법을 고른 이유와 그 방법이 결과에 주는 영향을 아는지",
    "general": "문단의 주장을 근거와 함께 자기 말로 재구성할 수 있는지",
}
_DOC_LENS = {"general": Lens.EVIDENCE, **{k: v[0] for k, v in ROLE_TEMPLATES.items()}}


def request_seed(submission: Submission, count: int, brief: QuestionBrief | None) -> int:
    """제출물 내용과 요청(질문 수·기준·다시 만들기 지시)의 지문. 프로세스가 달라도 같은 값이다."""
    parts = [submission.title, submission_text(submission), str(count)]
    if brief is not None:
        parts += [*brief.goals, brief.instruction or "", *brief.exclude]
    digest = hashlib.sha256("\x1f".join(parts).encode()).digest()
    return int.from_bytes(digest[:8], "big")


class HeuristicQuestionGenerator:
    """`QuestionGenerator` 구현(결정적 규칙 + 주입된 난수)."""

    def __init__(self, rng_factory: Callable[[], random.Random] | None = None) -> None:
        """`rng_factory`를 주지 않으면 제출물과 요청에서 씨앗을 만든다 — 같은 제출물에 같은 요청이면
        언제 돌려도 같은 질문이 나온다(체험 모드 시연이 실행마다 달라지지 않게)."""
        self._rng_factory = rng_factory

    async def generate(
        self, submission: Submission, count: int, brief: QuestionBrief | None = None
    ) -> list[QuestionDraft]:
        return self.generate_sync(submission, count, brief)

    def generate_sync(
        self, submission: Submission, count: int, brief: QuestionBrief | None = None
    ) -> list[QuestionDraft]:
        rng = (
            self._rng_factory()
            if self._rng_factory is not None
            else random.Random(request_seed(submission, count, brief))
        )
        if submission.material is MaterialKind.CODE:
            drafts = self._code_questions(submission, count, rng)
        elif submission.material is MaterialKind.PAGES:
            drafts = page_questions(submission, count, rng, brief)
        else:
            drafts = self._document_questions(submission, count, rng)
        if brief is not None and all(d.goal_index is None for d in drafts):
            goals = assign_goals([submission.anchor_text(d.anchor) for d in drafts], brief)
            drafts = [replace(d, goal_index=g) for d, g in zip(drafts, goals, strict=True)]
        glossary = Glossary.from_submission(submission)
        return [
            replace(
                d,
                interjections=build_interjections(d.anchor, d.concepts, glossary),
                lens=d.lens or guess_lens(d.prompt),
            )
            for d in drafts
        ]

    # ── 코드 ─────────────────────────────────────────────────────────────
    def _code_questions(
        self, submission: Submission, count: int, rng: random.Random
    ) -> list[QuestionDraft]:
        functions = find_functions(submission)
        by_name: dict[str, CodeFunction] = {}
        for fn in functions:
            by_name.setdefault(fn.name, fn)
        pool = [c for fn in functions for c in _angles_for(fn, by_name)]
        drafts: list[tuple[_CodeCandidate, QuestionDraft]] = []
        used_kinds: set[str] = set()
        used_functions: set[tuple[str, int]] = set()

        def take(cands: list[_CodeCandidate], strict: bool) -> None:
            remaining = list(cands)
            while remaining and len(drafts) < count:
                weights = [
                    c.weight
                    * (0.2 if c.angle.kind in used_kinds else 1.0)
                    * (0.05 if (c.chunk.path, c.start) in used_functions else 1.0)
                    for c in remaining
                ]
                pick = rng.choices(remaining, weights=weights, k=1)[0]
                remaining.remove(pick)
                if strict and (pick.chunk.path, pick.start) in used_functions:
                    continue
                draft = self._code_draft(submission, pick, rng)
                if draft is None or any(d.prompt == draft.prompt for _, d in drafts):
                    continue
                drafts.append((pick, draft))
                used_kinds.add(pick.angle.kind)
                used_functions.add((pick.chunk.path, pick.start))

        take(pool, strict=True)
        if len(drafts) < count:
            take(_block_candidates(submission, used_functions), strict=True)
        if len(drafts) < count:  # 함수가 적으면 같은 함수를 다른 각도로
            take(pool, strict=False)
        drafts.sort(key=lambda item: (item[0].chunk.path, item[0].start, item[0].angle.kind))
        return [d for _, d in drafts]

    @staticmethod
    def _code_draft(
        submission: Submission, cand: _CodeCandidate, rng: random.Random
    ) -> QuestionDraft | None:
        angle = cand.angle
        prompt = rng.choice(angle.prompts).format(**cand.fill)
        anchor = submission.resolve_code_anchor(
            cand.chunk.path, cand.start, cand.end, highlight_line=cand.start
        )
        inside = [n for n in cand.evidence_lines if anchor.line_start <= n <= anchor.line_end]
        evidence = tuple(clip(cand.chunk.line(n).strip(), 100) for n in inside)
        if not evidence:
            evidence = (cand.chunk.line(anchor.line_start).strip(),)
        taps = tuple(n for n in cand.tap_lines if cand.chunk.contains(n))
        tap = code_lines_tap_task(cand.chunk, anchor.highlight_line, taps, cand.tap_prompt)
        topic = angle.topic if cand.function is None else f"{cand.function.name} {angle.topic}"
        draft = QuestionDraft(
            prompt=prompt,
            topic=clamp_topic(topic if len(topic) <= 15 else angle.topic),
            intent=angle.intent,
            anchor=anchor,
            concepts=angle.concepts,
            tap_task=tap,
            follow_up_hint=angle.follow_up_hint,
            lens=angle.lens,
            evidence=evidence,
        )
        if _passes(submission, draft):
            return draft
        # 탭이 걸렸으면 함수 머리 줄로 바꿔 한 번 더
        retry = replace(
            draft,
            tap_task=code_tap_task(
                cand.chunk,
                anchor.highlight_line,
                anchor.line_start,
                "방금 질문이 가리킨 부분이 시작되는 줄을 눌러 보세요",
            ),
        )
        return retry if _passes(submission, retry) else None

    # ── 글 ──────────────────────────────────────────────────────────────
    def _document_questions(
        self, submission: Submission, count: int, rng: random.Random
    ) -> list[QuestionDraft]:
        scored: list[tuple[float, DocumentChunk, str]] = []
        for para in submission.document_chunks:
            role = text_role(para.text)
            if len(para.text.strip()) < 20:
                continue
            scored.append((DOC_ROLE_WEIGHTS[role] + rng.random(), para, role))
        scored.sort(key=lambda item: -item[0])
        chosen: list[tuple[DocumentChunk, str]] = []
        used: set[str] = set()
        for _, para, role in scored:  # 역할이 겹치지 않게 먼저
            if len(chosen) < count and (role == "general" or role not in used):
                used.add(role)
                chosen.append((para, role))
        for _, para, role in scored:
            if len(chosen) >= count:
                break
            if all(para is not c[0] for c in chosen):
                chosen.append((para, role))
        chosen.sort(key=lambda c: (c[0].page, c[0].paragraph))
        drafts = [self._doc_draft(submission, para, role, rng) for para, role in chosen]
        return [d for d in drafts if d is not None]

    def _doc_draft(
        self, submission: Submission, para: DocumentChunk, role: str, rng: random.Random
    ) -> QuestionDraft | None:
        anchor = submission.resolve_document_anchor(para.page, para.paragraph)
        sentence = key_sentence(para.text, role)
        phrase = short_phrase(sentence)
        where = "표시한 문단"
        lens = _DOC_LENS.get(role, Lens.EVIDENCE)
        if role in ROLE_TEMPLATES:
            prompt = ROLE_TEMPLATES[role][1].format(where=where, phrase=phrase)
        else:
            prompt = DOC_GENERAL.format(where=where, phrase=phrase)
        if len(re.findall(r"[가-힣]", phrase)) < 6 or POSITION_REF.search(phrase):
            prompt = TEXT_PLAIN[lens].format(where=where)
        term_concepts = tuple(_c(t, t) for t in _key_terms(submission, para)[:2])
        draft = QuestionDraft(
            prompt=prompt,
            topic=DOC_TOPICS[role],
            intent=DOC_INTENTS[role],
            anchor=anchor,
            concepts=(*term_concepts, DOC_CONCEPTS[role]),
            tap_task=self._doc_tap(submission, para, rng, sentence),
            follow_up_hint=DOC_FOLLOW_UPS[role],
            lens=lens,
            evidence=(clip(sentence),),
        )
        if _passes(submission, draft):
            return draft
        plain = replace(draft, prompt=TEXT_PLAIN[lens].format(where=where))
        if _passes(submission, plain):
            return plain
        tap = document_tap_task(
            submission, para, "방금 질문이 가리킨 문단을 다시 찾아 눌러 보세요", para
        )
        return replace(plain, tap_task=tap)

    @staticmethod
    def _doc_tap(
        submission: Submission, anchor: DocumentChunk, rng: random.Random, focus: str = ""
    ) -> TapTask:
        """질문이 짚은 문단을, 그 문단에만 나오는 낱말로 다시 찾게 한다(되도록 질문이 인용한 문장의 낱말).

        예전에는 **다른** 문단에만 나오는 낱말을 골라 질문과 상관없는 문단을 짚게 했다."""
        others = [p.text for p in _tap_paragraphs(submission, anchor) if p is not anchor]
        terms = own_terms(anchor.text, (focus,) if focus else (), others)
        in_focus = [t for t in terms if focus and t in focus]
        pool = in_focus or terms[:4]
        if pool:
            term = rng.choice(pool[:4])
            return document_tap_task(
                submission, anchor, f"'{term}'에 대해 쓴 문단을 눌러 보세요", anchor
            )
        return document_tap_task(
            submission, anchor, "방금 질문이 가리킨 문단을 다시 찾아 눌러 보세요", anchor
        )


def guess_lens(prompt: str) -> Lens:
    """질문 문장으로 각도를 어림한다(코드·글 규칙 질문용)."""
    if re.search(r"지우면|없다면|없으면|바꾸면|달라지|달라질", prompt):
        return Lens.WHAT_IF
    if re.search(r"대신|다른 방법|비교", prompt):
        return Lens.ALTERNATIVE
    if re.search(r"이어지|연결|해결하는지|영향", prompt):
        return Lens.CONNECTION
    if re.search(r"이유|근거|왜", prompt):
        return Lens.EVIDENCE
    return Lens.PROCESS


def _tap_paragraphs(submission: Submission, anchor: DocumentChunk) -> list[DocumentChunk]:
    paragraphs = list(submission.document_chunks)[:TAP_MAX_CHOICES]
    if anchor not in paragraphs:
        paragraphs = [*paragraphs[: TAP_MAX_CHOICES - 1], anchor]
    return paragraphs


def document_tap_task(
    submission: Submission, target: DocumentChunk, prompt: str, anchor: DocumentChunk | None = None
) -> TapTask:
    """문단들을 보기로, `target` 문단을 정답으로 하는 탭 과제."""
    paragraphs = _tap_paragraphs(submission, anchor or target)
    if target not in paragraphs:
        paragraphs = [*paragraphs[: TAP_MAX_CHOICES - 1], target]
    choices = tuple(
        TapChoice(
            id=f"{p.page}-{p.paragraph}",
            label=f"{p.page}쪽 {p.paragraph}문단",
            text=p.text[:60] + ("…" if len(p.text) > 60 else ""),
        )
        for p in paragraphs
    )
    return TapTask(
        prompt=prompt,
        time_limit_sec=TAP_TIME_LIMIT_SEC,
        choice_kind=TapChoiceKind.PARAGRAPH,
        choices=choices,
        correct=frozenset({f"{target.page}-{target.paragraph}"}),
    )


def _key_terms(submission: Submission, para: DocumentChunk) -> list[str]:
    """문단을 대표하는 용어: 이 문단에만 나오고, 길고, 자주 나오는 순."""
    counts = Counter(noun_like_terms(para.text))
    elsewhere: Counter[str] = Counter()
    for other in submission.document_chunks:
        if other is not para:
            elsewhere.update(set(noun_like_terms(other.text)))
    return sorted(counts, key=lambda t: (elsewhere[t] > 0, -len(t), -counts[t], t))
