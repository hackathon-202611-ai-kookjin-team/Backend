"""코드의 "문장" 단위: 여러 줄에 걸친 호출·대입은 그 첫 줄이 그 문장의 줄이다.

    27 | cash_d = driver.find_element(
    28 |     By.XPATH,
    29 |     f"…",
    30 | ).text

화면에서 학생이 찾는 줄은 27행이다. AI가 "28행에서 뽑은 cash_d"라고 쓰면 28행에는 그 이름이 없다 —
문장의 첫 줄로 고쳐 적고, 그 줄에 있다고 한 이름은 문장 전체(27–30행)에서 찾는다.

문장의 범위는 결정적으로 알 수 있을 때만 쓴다: 파이썬 파일이 통째로 구문 분석될 때(`ast`).
그 밖의 언어·조각난 파일·문법 오류가 있는 파일은 모른다고 답하고(`None`), 호출한 쪽이 줄 번호를
그대로 둔다.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from functools import lru_cache

from app.domain.submission import CodeChunk

_QUOTED_SPAN = re.compile(r"'[^'\n]*'|\"[^\"\n]*\"|‘[^’\n]*’|“[^”\n]*”")
_LINE_CITATION = re.compile(
    r"(?<![\d.])(?P<a>\d+)(?P<range>\s*[–~\-]\s*(?P<b>\d+))?(?P<unit>\s*(?:번째\s*)?(?:줄|행)(?!렬))"
)
UNKNOWN_SPAN_WINDOW = 2  # 문장 범위를 모를 때 그 줄 앞뒤로 함께 보는 줄 수


def _is_python(path: str) -> bool:
    return path.lower().endswith((".py", ".pyw"))


@lru_cache(maxsize=128)
def _spans(chunk: CodeChunk) -> tuple[tuple[int, int], ...] | None:
    """여러 줄에 걸친 문장들의 (첫 줄, 끝 줄) — 줄 번호는 파일 기준. 분석할 수 없으면 None."""
    if not _is_python(chunk.path):
        return None
    try:
        tree = ast.parse("\n".join(chunk.lines))
    except (SyntaxError, ValueError, RecursionError):
        return None
    offset = chunk.first_line - 1
    spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt):
            continue
        start = node.lineno
        end = node.end_lineno or start
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.AST):
            # 묶음 문장(def·for·if·with…)은 머리줄만 한 문장이다: 본문 첫 줄 앞까지, 빈 줄·주석은 빼고.
            end = max(start, getattr(body[0], "lineno", start) - 1)
            while end > start and _is_blank_or_comment(chunk.lines[end - 1]):
                end -= 1
        if end > start:
            spans.append((start + offset, end + offset))
    return tuple(sorted(spans, key=lambda span: (span[1] - span[0], span[0])))


def _is_blank_or_comment(line: str) -> bool:
    text = line.strip()
    return not text or text.startswith("#")


def statement_span(chunk: CodeChunk, line: int) -> tuple[int, int] | None:
    """`line`이 속한 문장의 (첫 줄, 끝 줄). 한 줄짜리면 (line, line). 알 수 없으면 None."""
    spans = _spans(chunk)
    if spans is None or not chunk.contains(line):
        return None
    for start, end in spans:  # 짧은 것부터: 가장 안쪽 문장
        if start <= line <= end:
            return start, end
    return line, line


def statement_text(chunk: CodeChunk, line: int) -> str:
    """그 줄이 속한 문장의 글 전체. 문장 범위를 모르면 그 줄만."""
    if not chunk.contains(line):
        return ""
    start, end = statement_span(chunk, line) or (line, line)
    return "\n".join(chunk.line(n) for n in range(start, end + 1))


def cited_text(chunk: CodeChunk, first: int, last: int | None = None) -> str:
    """ "n행"(또는 "a–b행")이 가리키는 코드: 걸친 문장들을 끝까지 포함한다.

    문장 범위를 모르는 파일은 앞뒤 `UNKNOWN_SPAN_WINDOW`줄을 함께 본다(이어 쓴 줄일 수 있다)."""
    last = first if last is None else max(first, last)
    head, tail = statement_span(chunk, first), statement_span(chunk, last)
    if head is None or tail is None:
        start, end = first - UNKNOWN_SPAN_WINDOW, last + UNKNOWN_SPAN_WINDOW
    else:
        start, end = head[0], tail[1]
    return "\n".join(chunk.line(n) for n in range(start, end + 1) if chunk.contains(n))


def _chunk_for(chunks: Iterable[CodeChunk], path: str, line: int) -> CodeChunk | None:
    return next((c for c in chunks if c.path == path and c.contains(line)), None)


def normalize_line_citations(text: str, chunks: Iterable[CodeChunk], path: str) -> str:
    """문장 속 줄 번호가 여러 줄 문장의 이어 쓴 줄을 가리키면 그 문장의 첫 줄로 고친다.

    "28행에서 뽑은 cash_d" → "27행에서 뽑은 cash_d". 범위("14–26행")는 시작 줄만 본다.
    따옴표 속(학생의 말을 그대로 옮긴 것)은 건드리지 않는다. 문장 범위를 모르면 그대로 둔다.
    """
    pool = tuple(chunks)

    def fix(match: re.Match[str]) -> str:
        line = int(match.group("a"))
        chunk = _chunk_for(pool, path, line)
        span = statement_span(chunk, line) if chunk else None
        if span is None or span[0] == line:
            return match.group(0)
        if match.group("b") and span[0] > int(match.group("b")):
            return match.group(0)
        return f"{span[0]}{match.group('range') or ''}{match.group('unit')}"

    pieces: list[str] = []
    cursor = 0
    for quoted in _QUOTED_SPAN.finditer(text):
        pieces.append(_LINE_CITATION.sub(fix, text[cursor : quoted.start()]))
        pieces.append(quoted.group(0))
        cursor = quoted.end()
    pieces.append(_LINE_CITATION.sub(fix, text[cursor:]))
    return "".join(pieces)
