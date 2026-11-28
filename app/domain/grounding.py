"""근거 확인(환각 방지) — 결정적 검사.

AI가 만든 문장(질문·탭 과제·꼬리질문·평가 요약)이 제출물이나 학생 전사본에 **없는 사실**을 말하면
안 된다. 모델의 자기 점검과 별개로, 여기의 검사는 항상 돈다.

- 인용(`evidence`)은 짚은 곳(앵커) 글에 그대로 있어야 한다(띄어쓰기·대소문자·따옴표 모양 무시).
- 질문에 나온 숫자·따옴표 속 용어·코드 식별자는 제출물에 있어야 한다(앵커 먼저, 없으면 전체).
- 점으로 이은 이름(`RecallLearning.run`, `module.func`, `obj.method()`)은 그 글자 그대로 코드에 없을 수 있다
  (`class RecallLearning:` 아래 `def run`). 그대로 없으면 **부분 이름이 모두 한 파일 안에** 있어야 통과한다
  (하나라도 없거나 서로 다른 파일에만 있으면 없는 사실이다).
- 손풀이·사진 상자의 글은 비전 읽기 결과다. 근거 확인은 그 읽은 글을 원문으로 삼는다.
- 코드의 줄 번호에 이름을 붙여 말하면("28행에서 뽑은 cash_d") 그 이름은 그 줄이 속한 문장 안에 있어야 한다
  (여러 줄에 걸친 문장은 통째로 본다 — `app.domain.code_lines`).

문제는 두 등급이다.
- hard: 없는 사실을 말함(숫자·따옴표 용어·식별자·줄 번호) → 쓰지 않는다(다시 만들거나 버린다).
- soft: 인용이 없거나 짚은 곳에 없음, 제출물에 없는 영어 용어, 위치 번호 노출 →
  다시 만들 기회를 주고, 그래도 남으면 "근거 확인 필요" 표시를 붙여 교수에게 보인다.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.domain.code_lines import cited_text, statement_text
from app.domain.submission import (
    Anchor,
    CodeAnchor,
    DocumentAnchor,
    MaterialKind,
    RegionAnchor,
    Submission,
    has_position_number,
)
from app.domain.tap import TapChoiceKind, TapTask

GROUNDING_FLAG = "근거 확인 필요"

_QUOTE_CHARS = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "`": "'", "´": "'"})
_QUOTED = re.compile(
    r"'([^'\n]{1,80})'|\"([^\"\n]{1,80})\"|「([^」\n]{1,80})」|『([^』\n]{1,80})』"
)
_LINE_RANGE = re.compile(r"(\d+)\s*[–~\-]\s*(\d+)\s*(?:번째\s*)?(?:줄|행)")
_LINE_REF = re.compile(r"(\d+)\s*(?:번째\s*)?(?:줄|행)(?!렬)")
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:[.,]\d+)*")
_LATIN = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*(\(\))?")
_PAGE_REF = re.compile(
    r"\d+\s*쪽|\d+\s*페이지|p\.\s*\d+|\d+\s*번째\s*문단|\d+\s*문단|상자\s*\d+\s*-\s*\d+|"
    r"(?:첫|둘|셋|넷|다섯)째\s*문단"
)
# 질문 문장에 흔히 쓰이지만 제출물의 사실이 아닌 영어 낱말
_GENERIC_LATIN = frozenset(
    {"ai", "ok", "vs", "etc", "eg", "ie", "o", "n", "x", "y", "if", "or", "and", "the", "a"}
)


def normalize(text: str) -> str:
    """NFKC + 소문자 + 따옴표 통일. 띄어쓰기는 남긴다(숫자 경계 판단용)."""
    return unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS).lower()


def squash(text: str) -> str:
    """띄어쓰기를 모두 없앤 정규형 — 인용 대조용."""
    return re.sub(r"\s+", "", normalize(text))


def contains(haystack: str, needle: str) -> bool:
    """needle이 haystack에 그대로 있나(띄어쓰기·대소문자·따옴표 모양 무시)."""
    target = squash(needle).strip("…").strip(".")
    return bool(target) and target in squash(haystack)


def _digits(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", normalize(text))


def has_number(haystack: str, number: str) -> bool:
    """숫자 토큰이 경계째로 있나("13.5"는 "113.5"·"13.55"에 맞지 않는다). 천 단위 쉼표 무시."""
    value = _digits(number)
    pattern = rf"(?<![\d.]){re.escape(value)}(?![\d]|\.\d)"
    return re.search(pattern, _digits(haystack)) is not None


def _is_identifier(token: str, called: bool) -> bool:
    body = token.split(".")
    return (
        called
        or "_" in token
        or len(body) > 1
        or re.search(r"[a-z][A-Z]", token) is not None
        or re.search(r"[A-Za-z]\d|\d[A-Za-z]", token) is not None
    )


@dataclass(frozen=True, slots=True)
class Claims:
    """문장이 제출물에 대해 단정하는 것들."""

    quoted: tuple[str, ...] = ()
    numbers: tuple[str, ...] = ()
    identifiers: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()  # 식별자가 아닌 영어 낱말·약어(예: TUG, SpO2는 식별자 쪽)
    lines: tuple[int, ...] = ()  # "44행", "12~18번째 줄"


def extract_claims(text: str) -> Claims:
    raw = unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS)
    quoted = tuple(
        next(g for g in m.groups() if g is not None).strip() for m in _QUOTED.finditer(raw)
    )
    rest = _QUOTED.sub(" ", raw)
    lines: list[int] = []
    for m in _LINE_RANGE.finditer(rest):
        lines.extend((int(m.group(1)), int(m.group(2))))
    rest = _LINE_RANGE.sub(" ", rest)
    lines.extend(int(m.group(1)) for m in _LINE_REF.finditer(rest))
    rest = _LINE_REF.sub(" ", rest)
    identifiers: list[str] = []
    terms: list[str] = []
    for m in _LATIN.finditer(rest):
        token, called = m.group(0).removesuffix("()"), m.group(1) is not None
        if token.lower() in _GENERIC_LATIN:
            continue
        (identifiers if _is_identifier(token, called) else terms).append(token)
    rest = _LATIN.sub(" ", rest)
    numbers = tuple(m.group(0).rstrip(".,") for m in _NUMBER.finditer(rest))
    return Claims(
        quoted=tuple(q for q in quoted if q),
        numbers=numbers,
        identifiers=tuple(identifiers),
        terms=tuple(terms),
        lines=tuple(lines),
    )


def anchor_source_text(submission: Submission, anchor: Anchor) -> str:
    """앵커가 가리키는 **전체** 원문(화면 발췌는 잘릴 수 있어 원본에서 다시 읽는다)."""
    if isinstance(anchor, CodeAnchor):
        for chunk in submission.code_chunks:
            if chunk.path == anchor.path and chunk.contains(anchor.line_start):
                last = min(anchor.line_end, chunk.last_line)
                return "\n".join(chunk.line(n) for n in range(anchor.line_start, last + 1))
        return "\n".join(line.text for line in anchor.snippet)
    if isinstance(anchor, RegionAnchor):
        sheet = submission.sheet(anchor.page)
        block = next((b for b in sheet.blocks if b.block == anchor.block), None) if sheet else None
        return f"{block.text}\n{block.label}" if block else f"{anchor.excerpt}\n{anchor.label}"
    if isinstance(anchor, DocumentAnchor):
        paragraph = next(
            (
                c
                for c in submission.document_chunks
                if c.page == anchor.page and c.paragraph == anchor.paragraph
            ),
            None,
        )
        return paragraph.text if paragraph else anchor.excerpt
    return ""


def submission_text(submission: Submission) -> str:
    """제출물 전체 글(코드 줄, 문단, 쪽 상자 글과 이름표, 제목)."""
    parts = [submission.title]
    for chunk in submission.code_chunks:
        parts.append(chunk.path)
        parts.extend(chunk.lines)
    parts.extend(c.text for c in submission.document_chunks)
    for block in submission.page_blocks:
        parts.extend((block.text, block.label))
    return "\n".join(parts)


@dataclass(slots=True)
class Grounding:
    """검사 결과. `evidence`는 확인된 인용만."""

    evidence: tuple[str, ...] = ()
    hard: list[str] = field(default_factory=list)
    soft: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.hard and not self.soft

    @property
    def problems(self) -> list[str]:
        return [*self.hard, *self.soft]


_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_FILE_EXTENSION = re.compile(r"\.[A-Za-z0-9]+$")


def _identifier_scopes(sources: tuple[str, ...], submission: Submission | None) -> tuple[str, ...]:
    """점으로 이은 이름의 부분들이 **함께** 있어야 하는 범위들(가능한 한 좁게).

    코드 제출물이면 파일 하나(경로의 폴더·파일 이름 + 그 파일의 줄 전부 — `module.func`의 module은
    파일 이름이다)와, 제출물 전체가 아닌 source(짚은 곳·학생의 답). 제출물 전체는 범위가 아니다:
    서로 다른 파일에 흩어진 이름을 이어 붙이면 없는 관계를 말하게 된다.
    파일 단위가 없는 제출물(글·쪽)은 source 하나하나가 범위다.
    """
    if submission is None or not submission.code_chunks:
        return sources
    whole = submission_text(submission)
    files: dict[str, list[str]] = {}
    for chunk in submission.code_chunks:
        names = _FILE_EXTENSION.sub("", chunk.path).replace("/", " ")  # 확장자는 이름이 아니다
        files.setdefault(chunk.path, [names]).extend(chunk.lines)
    narrow = tuple(source for source in sources if source != whole)
    return (*narrow, *("\n".join(lines) for lines in files.values()))


def _dotted_name_grounded(identifier: str, scopes: tuple[str, ...]) -> bool:
    """`A.b`(·`A.b.c`)의 부분이 모두, 온전한 이름으로, 한 범위 안에 있나."""
    parts = [part for part in normalize(identifier).split(".") if part]
    if len(parts) < 2:
        return False
    return any(set(parts) <= set(_NAME.findall(normalize(scope))) for scope in scopes)


def _missing_identifiers(
    identifiers: tuple[str, ...],
    pool: str,
    sources: tuple[str, ...],
    submission: Submission | None,
) -> list[str]:
    """제출물에 없는 식별자. 글자 그대로 있으면 통과, 아니면 점으로 이은 이름의 부분을 본다."""
    absent = [ident for ident in identifiers if not contains(pool, ident)]
    if not absent:
        return []
    scopes = _identifier_scopes(sources, submission)
    return [ident for ident in absent if not _dotted_name_grounded(ident, scopes)]


def _code_lines_ok(submission: Submission, anchor: Anchor, lines: Iterable[int]) -> list[str]:
    if not isinstance(anchor, CodeAnchor):
        return []
    chunks = [c for c in submission.code_chunks if c.path == anchor.path]
    return [
        f"{n}행은 {anchor.path}에 없습니다" for n in lines if not any(c.contains(n) for c in chunks)
    ]


# "28행에서 뽑은 cash_d", "33행의 upper·lower 비교", "14–26행에서 da_e와 …" — 줄 번호 바로 뒤에 붙여 말한 이름.
# 사이에 낄 수 있는 것은 꾸미는 말 하나("뽑은", "있는")뿐이다. 그보다 멀리 떨어진 이름은 그 줄의 것이라고
# 말한 것이 아니다("33행 조건에서 실패하면 ValueError가 …").
_CODE_NAME = r"[A-Za-z_][A-Za-z0-9_.]*(?:\(\))?"
_LINE_WITH_CODE_NAME = re.compile(
    r"(?<![\d.])(?P<a>\d+)(?:\s*[–~\-]\s*(?P<b>\d+))?\s*(?:번째\s*)?(?:줄|행)(?!렬)"
    r"(?:의|에서|에\s*있는|에)?\s*(?:(?P<mod>[가-힣]+)\s+)?"
    rf"(?P<names>{_CODE_NAME}(?:\s*(?:[·,/]|와|과|랑|및)\s*{_CODE_NAME})*)"
)


def _is_adnominal(word: str) -> bool:
    """뒤의 이름을 꾸미는 말인가("뽑은", "있는", "부르던"): 끝 글자가 는·던이거나 ㄴ 받침."""
    last = word[-1]
    return last in "는던" or ("가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 == 4)


def cited_name_problems(
    text: str, submission: Submission, anchor: Anchor, what: str = "질문"
) -> list[str]:
    """줄 번호에 붙여 말한 이름이 그 줄(이 속한 문장)에 실제로 있나. 코드 앵커에서만 본다."""
    if not isinstance(anchor, CodeAnchor):
        return []
    raw = _QUOTED.sub(" ", unicodedata.normalize("NFKC", text).translate(_QUOTE_CHARS))
    problems: list[str] = []
    for match in _LINE_WITH_CODE_NAME.finditer(raw):
        modifier = match.group("mod")
        if modifier and not _is_adnominal(modifier):
            continue
        first = int(match.group("a"))
        last = int(match.group("b")) if match.group("b") else first
        chunk = next(
            (c for c in submission.code_chunks if c.path == anchor.path and c.contains(first)),
            None,
        )
        if chunk is None:
            continue  # 없는 줄은 `_code_lines_ok`가 잡는다
        code = cited_text(chunk, first, last)
        where = f"{first}–{last}행" if last != first else f"{first}행"
        for name in re.findall(_CODE_NAME, match.group("names")):
            bare = name.removesuffix("()")
            if bare.lower() in _GENERIC_LATIN:
                continue
            if not all(contains(code, part) for part in bare.split(".") if part):
                problems.append(f"{what}이(가) {where}에 있다고 한 {bare}이(가) 그 줄에 없습니다")
    return list(dict.fromkeys(problems))


def check_facts(
    text: str,
    sources: Iterable[str],
    *,
    submission: Submission | None = None,
    anchor: Anchor | None = None,
    what: str = "질문",
) -> Grounding:
    """문장 속 숫자·따옴표 용어·식별자·줄 번호가 sources 중 하나에 있는지."""
    sources = tuple(sources)
    pool = "\n".join(sources)
    claims = extract_claims(text)
    result = Grounding()
    for term in claims.quoted:
        if not contains(pool, term):
            result.hard.append(f"{what}의 '{term}'이(가) 제출물에 없습니다")
    for number in claims.numbers:
        if not has_number(pool, number):
            result.hard.append(f"{what}의 숫자 {number}이(가) 제출물에 없습니다")
    for ident in _missing_identifiers(claims.identifiers, pool, sources, submission):
        result.hard.append(f"{what}의 식별자 {ident}이(가) 제출물에 없습니다")
    for term in claims.terms:
        if not contains(pool, term):
            result.soft.append(f"{what}의 용어 {term}이(가) 제출물에 없습니다")
    if claims.lines:
        if submission is not None and anchor is not None and isinstance(anchor, CodeAnchor):
            result.hard.extend(_code_lines_ok(submission, anchor, claims.lines))
            result.hard.extend(cited_name_problems(text, submission, anchor, what))
        elif submission is not None and submission.material is not MaterialKind.CODE:
            result.soft.append(f"{what}에 줄 번호가 들어 있습니다(글 제출물)")
    return result


def check_question(
    submission: Submission, anchor: Anchor, prompt: str, evidence: Iterable[str]
) -> Grounding:
    """질문 하나: 인용은 앵커 안에, 사실은 제출물 안에."""
    anchor_text = anchor_source_text(submission, anchor)
    whole = submission_text(submission)
    result = check_facts(prompt, (anchor_text, whole), submission=submission, anchor=anchor)
    verified: list[str] = []
    for raw in evidence:
        quote = " ".join(str(raw).split())
        if not quote:
            continue
        if contains(anchor_text, quote):
            verified.append(quote)
        else:
            result.soft.append(f"근거 인용 '{quote[:40]}'이(가) 짚은 곳에 없습니다")
    if not verified:
        result.soft.append("짚은 곳에서 그대로 옮긴 근거 인용(evidence)이 없습니다")
    if submission.material is not MaterialKind.CODE and (
        _PAGE_REF.search(prompt) or has_position_number(prompt)
    ):
        result.soft.append("질문에 쪽·문단 번호가 들어 있습니다(화면이 위치를 보여 줍니다)")
    result.evidence = tuple(dict.fromkeys(verified))[:3]
    return result


def check_tap(target_text: str, prompt: str, target_quote: str = "") -> list[str]:
    """탭 과제: 정답 상자(줄)가 과제가 말하는 것을 실제로 담고 있나. 문제 목록(비면 통과)."""
    problems: list[str] = []
    if target_quote.strip() and not contains(target_text, target_quote):
        problems.append(f"탭 정답에 '{target_quote[:40]}'이(가) 없습니다")
    claims = extract_claims(prompt)
    for term in (*claims.quoted, *claims.identifiers, *claims.terms):
        if not contains(target_text, term):
            problems.append(f"탭 과제가 말한 '{term}'이(가) 정답 위치에 없습니다")
    for number in claims.numbers:
        if not has_number(target_text, number):
            problems.append(f"탭 과제가 말한 숫자 {number}이(가) 정답 위치에 없습니다")
    return problems


TAP_READ_OUT_MIN_CHARS = 10


def tap_scope_problems(
    anchor: Anchor, correct_line: int, target_text: str, prompt: str
) -> list[str]:
    """코드 탭 과제가 질문과 이어져 있나: 정답 줄은 질문이 짚은 범위 안에 있어야 하고(범위 밖의 줄은
    질문이 묻는 것이 아니다), 과제 문장이 정답 줄의 글자를 그대로 읽어 주면 안 된다(글자 찾기가 된다)."""
    problems: list[str] = []
    if isinstance(anchor, CodeAnchor) and not anchor.line_start <= correct_line <= anchor.line_end:
        problems.append(
            f"탭 정답 {correct_line}행이 질문이 짚은 범위({anchor.line_start}–{anchor.line_end}행) 밖입니다"
            " — 그 범위 안에서 질문의 핵심이 걸린 줄을 고르세요"
        )
    line = squash(target_text)
    if len(line) >= TAP_READ_OUT_MIN_CHARS and line in squash(prompt):
        problems.append(
            "탭 과제가 정답 줄의 글자를 그대로 읽어 줍니다 — 그 줄이 하는 일로 가리키세요"
        )
    return problems


def position_problems(submission: Submission, text: str, what: str) -> list[str]:
    """학생에게 읽히는 문장(탭 과제·끼어들기·예비 꼬리질문)에 쪽·문단 번호가 들어 있나.
    코드 제출물은 줄 번호가 화면에 보이므로 보지 않는다."""
    if submission.material is MaterialKind.CODE or not has_position_number(text):
        return []
    return [f"{what}에 쪽·문단 번호가 들어 있습니다(화면이 위치를 보여 줍니다)"]


def check_follow_up(
    submission: Submission,
    anchor: Anchor,
    prompt: str,
    last_answer: str,
    quoted_phrase: str = "",
) -> list[str]:
    """꼬리질문: 인용한 학생 말은 직전 답에 그대로, 제출물 사실은 제출물에."""
    problems: list[str] = []
    if quoted_phrase.strip() and not contains(last_answer, quoted_phrase):
        problems.append(f"학생이 하지 않은 말 '{quoted_phrase[:40]}'을(를) 인용했습니다")
    facts = check_facts(
        prompt,
        (last_answer, anchor_source_text(submission, anchor), submission_text(submission)),
        submission=submission,
        anchor=anchor,
        what="꼬리질문",
    )
    problems.extend(facts.hard)
    if submission.material is not MaterialKind.CODE and has_position_number(prompt):
        problems.append("꼬리질문에 쪽·문단 번호가 들어 있습니다(화면이 위치를 보여 줍니다)")
    return problems


ANSWER_TERM_MIN_CHARS = 3


def leaked_answer_terms(
    prompt: str, answer_terms: Iterable[str], known: Iterable[str]
) -> list[str]:
    """꼬리질문이 먼저 말해 버린 "답의 낱말".

    `answer_terms`는 질문의 기대 개념에 달린 단서 낱말 — 학생이 스스로 말해야 하는 것이다. 그 가운데
    학생이 아직 말하지 않았고 제출물·앞선 질문 문장에도 없는 낱말(`known`에 없는 것)이 꼬리질문에
    나오면, 질문이 답을 알려 준 것이다. 제출물에 그대로 있는 값·이름을 가리키는 것은 괜찮다(화면에 보인다).
    짧은 낱말(두 글자 이하: "이유", "기준")은 질문 문장에 흔해 보지 않는다.
    """
    text = squash(prompt)
    seen = squash("\n".join(known))
    leaked: list[str] = []
    for term in answer_terms:
        target = squash(term)
        if len(target) >= ANSWER_TERM_MIN_CHARS and target in text and target not in seen:
            leaked.append(term)
    return list(dict.fromkeys(leaked))


QUESTION_ANSWER_TERM_MIN_CHARS = 4
# "A인지 B인지 가려 …", "A인지 아닌지 구분해 …" — 그 자리가 무엇을 가르는지를 질문이 먼저 말하는 꼴
_STATED_DISTINCTION = re.compile(
    r"(?P<a>[가-힣A-Za-z0-9_]+?)인지\s*(?P<b>[가-힣A-Za-z0-9_]+?)(?:인지|지)\s*(?:를\s*|에\s*따라\s*)?"
    r"(?:가려|가리|가른|구분|구별|판별|판단해|판단하여|나눠|나누어|나눈|따져|골라)"
)


def question_gives_away(
    prompt: str,
    top_concept_terms: Iterable[str],
    anchor_text: str,
    *,
    whole: str = "",
    allowed: Iterable[str] = (),
) -> list[str]:
    """질문 문장이 스스로 말해 버린 답(결정적으로 알 수 있는 것만). 문제 목록(비면 통과).

    - 이 질문의 **핵심 개념**(기대 개념의 첫째)에 달린 단서 낱말이 질문 문장에 들어 있는데, 학생이 쓴
      것이 아니다(짚은 곳에도 제출물 `whole`에도 그대로 없다). 그 낱말은 학생이 스스로 말해야 하는 것이다.
      짧은 낱말(세 글자 이하: "소문자", "한글 뜻")은 그 자리를 가리키는 말로도 흔해 보지 않는다.
    - 질문이 그 자리가 무엇을 가르는지 먼저 말한다("영어인지 한글인지 가려 …"). 가르는 두 가지가 **짚은
      곳에** 그대로 적혀 있으면(주석·표의 칸) 화면에 보이는 것을 가리킨 것이므로 괜찮다.
    `allowed`는 교수가 정한 말(기준 제목·ask·고정 질문·과제 안내문) — 교수의 낱말은 문제 삼지 않는다.
    """
    professor = tuple(allowed)
    written = squash("\n".join((anchor_text, whole, *professor)))
    at_place = squash("\n".join((anchor_text, *professor)))
    text = squash(prompt)
    problems = [
        f"질문이 답의 낱말을 먼저 말했습니다: '{term}' — 그 자리만 가리키고 학생이 말하게 하세요"
        for term in dict.fromkeys(top_concept_terms)
        if len(squash(term)) >= QUESTION_ANSWER_TERM_MIN_CHARS
        and squash(term) in text
        and squash(term) not in written
    ]
    raw = unicodedata.normalize("NFKC", prompt)
    for match in _STATED_DISTINCTION.finditer(raw):
        sides = (match.group("a"), match.group("b"))
        if any(side != "아닌" and squash(side) not in at_place for side in sides):
            problems.append(
                f"질문이 그 자리가 무엇을 가르는지 먼저 말했습니다: '{match.group(0)}' — "
                "무엇을 보고 어떻게 가르는지는 학생이 말하게 하세요"
            )
    return problems


# 꼬리질문이 "그 자리에서 일어나는 일"을 먼저 풀어 말한 뒤 묻는 꼴: "… 같은 i로 채우는 건 … 어떻게 이어지나요?"
_STATED_ACTION = re.compile(r"(?P<clause>[^,?.!]*?[가-힣])\s(?:건|것은|것이|게|거는|것도|것과)\s")
# 무엇이 같고 다른지, 어느 것이 먼저인지, 어느 쪽으로 움직이는지 — 관찰을 담는 말.
# 낱말째로만 본다("할 것 같은데"의 "같은"은 아니다). 뒤쪽은 활용하는 말의 앞머리("반대로", "커지는").
_OBSERVATION = re.compile(
    r"(?<![가-힣])(?:"
    r"(?:같은|똑같은|동일한|다른|서로|각각|따로|함께|동시에|먼저|나중에|차례로|순서대로|매번|항상|"
    r"모두|전부|일부만)(?![가-힣])"
    r"|(?:반대|커지|작아지|늘어|줄어|높아지|낮아지|빨라지|느려지)[가-힣]*"
    r")"
)
_LINE_LABEL = re.compile(r"\d+(?:\s*[–~\-]\s*\d+)?\s*(?:번째\s*)?(?:줄|행)\S*")


def stated_observations(prompt: str, known: Iterable[str]) -> list[str]:
    """꼬리질문이 먼저 말해 버린 관찰(결정적으로 알 수 있는 것만).

    "14행과 25행의 반복에서 같은 i로 채우는 건 짝짓기와 어떻게 이어지나요?"처럼, 그 자리에서 무엇이
    일어나는지를 풀어 쓴 구절("… 채우는 건")을 주어로 삼아 묻는 꼴만 본다. 그 구절에 관찰을 담는 말
    ("같은", "반대로", "먼저"…)이 있는데 학생의 말·앞선 질문·짚은 곳(`known`)에는 그 말이 없으면, 면접관이
    답을 말해 준 것이다. 따옴표 속(학생의 말)은 보지 않는다. 학생이 한 일을 가리키는 구절
    ("…라고 하신 건")은 해당하지 않는다.
    """
    said = {m.group(0) for text in known for m in _OBSERVATION.finditer(normalize(text))}
    raw = _QUOTED.sub(" ", unicodedata.normalize("NFKC", prompt).translate(_QUOTE_CHARS))
    found: list[str] = []
    for match in _STATED_ACTION.finditer(raw):
        clause = _LINE_LABEL.sub(" ", match.group("clause"))
        last = clause.split()[-1] if clause.split() else ""
        if not last or not _is_adnominal(last):
            continue  # 꾸미는 꼴("채우는", "채운")로 끝나는 구절만
        if re.search(r"[시셨]|신$", last):
            continue  # 학생이 한 일("말씀하신 건", "고르신 것은")
        found.extend(m.group(0) for m in _OBSERVATION.finditer(clause) if m.group(0) not in said)
    return list(dict.fromkeys(found))


ASKED_QUOTE_MIN_CHARS = 3
# 어느 질문에나 붙는 부탁 말. 이것만으로는 "무엇을 물었나"를 보여 주지 못한다.
_GENERIC_ASK = re.compile(
    r"(?:이어서|조금더|구체적으로|예를들어|자세히)?"
    r"(?:설명|말씀|말|답|이야기)해(?:주세요|주시겠어요|보세요|주실수있나요)|"
    r"무엇인가요|어떤가요|어떻게되나요|인가요|나요|주세요"
)


def asked_in(quote: str, asked: Iterable[str]) -> bool:
    """`quote`가 학생이 실제로 받은 질문 문장 중 하나에 글자 그대로 있나(띄어쓰기·대소문자 무시).

    평가가 "물었는데 설명하지 못했다"고 적으려면 그것을 물은 구절을 대야 한다. 어느 질문에나 붙는
    부탁 말("설명해 주세요")뿐이거나 너무 짧은 구절은 물은 내용을 보여 주지 못하므로 받지 않는다.
    """
    target = squash(quote).strip("…").strip(".?!")
    if len(_GENERIC_ASK.sub("", target)) < ASKED_QUOTE_MIN_CHARS:
        return False
    return any(target in squash(text) for text in asked)


_ABSENCE = re.compile(
    r"없[다음었고는지어]|없음|언급(?:하지|되지|이)\s*않|나오지\s*않|적혀\s*있지\s*않|"
    r"말하지\s*않|찾을\s*수\s*없|확인되지\s*않"
)
_SOURCE_WORDS = re.compile(r"원문|제출물|보고서|본문|자료|과제|표|그래프|코드|풀이")
_SPEECH_WORDS = re.compile(r"말하지|언급하지|설명하지|답하지|말 안")
_CLAUSE_SPLIT = re.compile(r"[.,;·]|(?<=[다음함])\s|\n")


def check_summary(
    summary: str, transcript: str, submission: Submission, extra: Iterable[str] = ()
) -> list[str]:
    """평가 요약: 숫자·따옴표 용어는 전사본·제출물(·질문)에 있어야 하고,
    있는 것을 "없다"고 쓰면 안 된다(예: 제출물에 있는 '9명'을 "원문에 없다"고 씀)."""
    whole = submission_text(submission)
    pool = (transcript, whole, *extra)
    problems: list[str] = []
    claims = extract_claims(summary)
    joined = "\n".join(pool)
    for term in claims.quoted:
        if not contains(joined, term):
            problems.append(f"요약의 '{term}'이(가) 답변·제출물에 없습니다")
    for number in claims.numbers:
        if not has_number(joined, number):
            problems.append(f"요약의 숫자 {number}이(가) 답변·제출물에 없습니다")
    raw = unicodedata.normalize("NFKC", summary).translate(_QUOTE_CHARS)
    for clause in _CLAUSE_SPLIT.split(raw):
        if not _ABSENCE.search(clause):
            continue
        for m in _QUOTED.finditer(clause):
            term = next(g for g in m.groups() if g is not None).strip()
            in_source = contains(whole, term)
            if in_source and _SOURCE_WORDS.search(clause) and not _SPEECH_WORDS.search(clause):
                problems.append(f"제출물에 있는 '{term}'을(를) 없다고 썼습니다")
            elif contains(transcript, term) and _SPEECH_WORDS.search(clause):
                problems.append(f"학생이 말한 '{term}'을(를) 말하지 않았다고 썼습니다")
    return problems


def tap_target_text(submission: Submission, anchor: Anchor, task: TapTask) -> str:
    """탭 정답 위치의 원문 전체(보기 글은 잘려 있을 수 있어 제출물에서 다시 읽는다)."""
    texts: list[str] = []
    for choice_id in sorted(task.correct):
        choice = next((c for c in task.choices if c.id == choice_id), None)
        page, _, number = choice_id.partition("-")
        if task.choice_kind is TapChoiceKind.LINE and isinstance(anchor, CodeAnchor):
            line = int(choice_id) if choice_id.isdigit() else -1
            chunk = next(
                (c for c in submission.code_chunks if c.path == anchor.path and c.contains(line)),
                None,
            )
            # 여러 줄에 걸친 문장은 통째로 정답 자리의 글이다(첫 줄에 없는 이름도 그 문장의 것이다)
            texts.append(statement_text(chunk, line) if chunk else (choice.text if choice else ""))
        elif task.choice_kind is TapChoiceKind.REGION and page.isdigit() and number.isdigit():
            sheet = submission.sheet(int(page))
            block = (
                next((b for b in sheet.blocks if b.block == int(number)), None) if sheet else None
            )
            texts.append(
                f"{block.text}\n{block.label}" if block else (choice.text if choice else "")
            )
        elif task.choice_kind is TapChoiceKind.PARAGRAPH and page.isdigit() and number.isdigit():
            chunk_text = next(
                (
                    c.text
                    for c in submission.document_chunks
                    if c.page == int(page) and c.paragraph == int(number)
                ),
                choice.text if choice else "",
            )
            texts.append(chunk_text)
        elif choice is not None:
            texts.append(f"{choice.text}\n{choice.label}")
    return "\n".join(texts)
