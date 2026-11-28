"""질문 생성기에 보낼 코드 원문 — 저장소 지도 + 고른 파일(줄 번호 붙음).

형식은 프롬프트가 기대하는 그대로다: `=== FILE: {path} ===` 머리줄 뒤에 `f"{n:>4} | {text}"`.
예산(`max_chars`)을 넘으면 파일을 가운데서 자르지 않고 맨 위 단위(함수·클래스·블록)로 고른다.
빠진 부분은 줄 번호 없는 `     | … (생략: N줄)` 줄로 표시한다. 번호가 붙은 줄은 모두
`submission.code_chunks`에 실제로 있는 줄이다 — 질문 앵커 검증이 이것에 기댄다.

`overview`가 없는 제출물(샘플·작은 과제)은 예전 렌더러와 똑같이 낸다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.domain.submission import CodeChunk, CodeOverview, MaterialKind, Submission

MAP_SHARE = 0.3  # 예산 중 저장소 지도에 쓸 최대 비율
MIN_FILE_ROOM = 120  # 이보다 적게 남으면 다음 파일은 싣지 않는다
SPLIT_BLOCK_LINES = 80  # 이보다 긴 블록은 안쪽(메서드 수준)으로 한 번 더 쪼갠다
MIN_HEAD_LINES = 8  # 큰 블록을 앞부분만 실을 때 최소 줄 수

_GLUE = re.compile(r"^\s*(@|#(?!include|define|import|if|endif|pragma|!)|//|/\*|\*)")
_CLOSER = re.compile(r"^\s*[}\])]")
_DEFINITION = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\(\w+\))?\s+)?(?:async\s+)?"
    r"(?:def|class|function|func|fn|fun|interface|struct|impl|trait|enum|type|module"
    r"|public|private|protected|internal|static|abstract|final|override"
    r"|(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?(?:\(|function|\w+\s*=>))\b"
)


def render_code_source(submission: Submission, max_chars: int) -> tuple[str, bool]:
    """줄 번호가 붙은 원문(+ 있으면 저장소 지도). 무엇이든 빠졌으면 두 번째 값이 True."""
    if submission.material is not MaterialKind.CODE or submission.overview is None:
        return _render_plain(submission, max_chars)
    overview_text = render_repo_overview(submission.overview, int(max_chars * MAP_SHARE))
    budget = max_chars - len(overview_text) - 2
    files_text, truncated = _render_files(submission.code_chunks, budget)
    text = f"{overview_text}\n\n{files_text}" if files_text else overview_text
    if len(text) > max_chars:  # 추정 오차 대비: 줄 경계에서만 자른다
        cut = text.rfind("\n", 0, max_chars)
        text = text[: max(cut, 0)]
        truncated = True
    return text, truncated


def _render_plain(submission: Submission, max_chars: int) -> tuple[str, bool]:
    """예전 `render_numbered_source`와 같은 출력(지도가 없을 때)."""
    parts: list[str] = []
    if submission.material is MaterialKind.CODE:
        for chunk in submission.code_chunks:
            parts.append(f"=== FILE: {chunk.path} ===")
            parts.extend(f"{line.number:>4} | {line.text}" for line in chunk.numbered())
    else:
        parts.extend(f"[p.{c.page} ¶{c.paragraph}] {c.text}" for c in submission.document_chunks)
    text = "\n".join(parts)
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


# ── 저장소 지도 ─────────────────────────────────────────────────────────


def render_repo_overview(overview: CodeOverview, max_chars: int) -> str:
    """`[저장소 지도]` 절. 길면 README 발췌부터 줄이고, 그래도 길면 줄 단위로 자른다."""

    def build(readme: str) -> str:
        lines = ["[저장소 지도]", overview.summary]
        if overview.entry_points:
            lines.append("진입점 후보: " + ", ".join(overview.entry_points))
        if overview.languages:
            lines.append("언어(파일 수): " + ", ".join(f"{n} {c}" for n, c in overview.languages))
        if overview.tree_summary:
            lines += ["디렉터리:", overview.tree_summary]
        if overview.dependency_summary:
            lines += ["의존 관계:", overview.dependency_summary]
        if readme:
            lines.append("README 발췌:")
            lines.extend("> " + line for line in readme.splitlines())
        lines.append("커밋: " + (overview.commit_note or "커밋 정보를 확인할 수 없음"))
        if overview.selected_files:
            lines.append("아래에 실은 파일(중요한 순): " + ", ".join(overview.selected_files))
        return "\n".join(lines)

    readme = overview.readme_excerpt
    text = build(readme)
    while len(text) > max_chars and readme:
        readme = readme[: len(readme) // 2].rstrip() + "…" if len(readme) > 80 else ""
        text = build(readme)
    if len(text) > max_chars:
        cut = text.rfind("\n", 0, max_chars)
        text = text[: max(cut, 0)]
    return text


# ── 파일 ────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _File:
    chunk: CodeChunk
    blocks: list[tuple[int, int, bool]]  # [시작, 끝) 줄 인덱스, 정의(def·class…)로 시작하는가
    included: set[int] = field(default_factory=set)

    @property
    def header(self) -> str:
        return f"=== FILE: {self.chunk.path} ==="

    @property
    def complete(self) -> bool:
        return len(self.included) == len(self.chunk.lines)


def _numbered(chunk: CodeChunk, index: int) -> str:
    return f"{chunk.first_line + index:>4} | {chunk.lines[index]}"


def _omitted(count: int) -> str:
    return f"{'':>4} | … (생략: {count}줄)"


def _file_lines(f: _File) -> list[str]:
    if not f.included:
        return []
    out = [f.header]
    previous = -1
    for index in sorted(f.included):
        if index - previous > 1:
            out.append(_omitted(index - previous - 1))
        out.append(_numbered(f.chunk, index))
        previous = index
    if previous < len(f.chunk.lines) - 1:
        out.append(_omitted(len(f.chunk.lines) - 1 - previous))
    return out


def _cost(f: _File) -> int:
    return sum(len(line) + 1 for line in _file_lines(f))


def _render_files(chunks: tuple[CodeChunk, ...], budget: int) -> tuple[str, bool]:
    files = [_File(chunk=c, blocks=segment_blocks(c.lines)) for c in chunks]
    full_cost = sum(
        len(f.header) + 1 + sum(len(_numbered(f.chunk, i)) + 1 for i in range(len(f.chunk.lines)))
        for f in files
    )
    if full_cost <= budget:
        for f in files:
            f.included = set(range(len(f.chunk.lines)))
    else:
        _fill(files, budget)
    rendered: list[str] = []
    for f in files:
        rendered.extend(_file_lines(f))
    dropped = [f.chunk.path for f in files if not f.included]
    text = "\n".join(rendered)
    if dropped:
        note = "(예산이 모자라 내용을 싣지 못한 파일: " + ", ".join(dropped) + ")"
        if len(text) + len(note) + 1 <= budget:
            text = f"{text}\n{note}" if text else note
    return text, any(not f.complete for f in files)


def _fill(files: list[_File], budget: int) -> None:
    """1차: 중요한 파일부터 한 파일이 남은 예산의 절반까지(작은 파일은 통째로).
    2차: 남은 예산으로 빠진 블록을 순서대로 더 채운다."""
    used = 0
    for f in files:
        remaining = budget - used
        if remaining < MIN_FILE_ROOM:
            break
        cap = max(remaining // 2, min(remaining, 2_500))
        _add_blocks(f, cap, allow_head=True)
        used += _cost(f)
    for f in files:
        remaining = budget - used
        if remaining < MIN_FILE_ROOM // 2:
            break
        before = _cost(f)
        _add_blocks(f, before + remaining, allow_head=True)
        used += _cost(f) - before


def _add_blocks(f: _File, cap: int, *, allow_head: bool) -> None:
    """정의 블록을 먼저, 나머지를 그다음에 — 원래 순서대로 cap 안에서 넣는다."""
    whole = set(range(len(f.chunk.lines)))
    if not f.included and _cost_of(f, whole) <= cap:
        f.included = whole
        return
    ordered = [b for b in f.blocks if b[2]] + [b for b in f.blocks if not b[2]]
    for start, end, _ in ordered:
        lines = set(range(start, end))
        if lines <= f.included:
            continue
        if _cost_of(f, f.included | lines) <= cap:
            f.included |= lines
            continue
        if not allow_head or end - start < MIN_HEAD_LINES * 2:
            continue
        # 큰 블록: 머리(시그니처·앞부분)만이라도 싣는다.
        take = end
        while take - start >= MIN_HEAD_LINES:
            take = start + (take - start) * 2 // 3
            if _cost_of(f, f.included | set(range(start, take))) <= cap:
                f.included |= set(range(start, take))
                break


def _cost_of(f: _File, included: set[int]) -> int:
    saved = f.included
    f.included = included
    try:
        return _cost(f)
    finally:
        f.included = saved


# ── 블록 나누기 ─────────────────────────────────────────────────────────


def segment_blocks(lines: tuple[str, ...]) -> list[tuple[int, int, bool]]:
    """맨 위 들여쓰기 단위로 [시작, 끝) 블록을 나눈다. 앞의 주석·데코레이터는 뒤 블록에 붙인다.
    아주 긴 블록(클래스 하나뿐인 자바 파일 등)은 머리줄과 안쪽 단위로 한 번 더 나눈다."""
    return _segment(lines, 0, len(lines), depth=0)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _segment(lines: tuple[str, ...], lo: int, hi: int, depth: int) -> list[tuple[int, int, bool]]:
    body = [i for i in range(lo, hi) if lines[i].strip()]
    if not body:
        return [(lo, hi, False)] if hi > lo else []
    level = min(_indent(lines[i]) for i in body)
    starts: list[int] = []
    glued_from: int | None = None
    for i in body:
        line = lines[i]
        if _indent(line) != level or _CLOSER.match(line):
            glued_from = None
            continue
        if glued_from is None:
            starts.append(i)
        glued_from = i if _GLUE.match(line) else None
    if not starts or starts[0] != lo:
        starts.insert(0, lo)
    blocks: list[tuple[int, int, bool]] = []
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else hi
        first = next((i for i in range(start, end) if not _GLUE.match(lines[i])), start)
        is_def = bool(_DEFINITION.match(lines[first])) if lines[first].strip() else False
        if end - start > SPLIT_BLOCK_LINES and depth < 2 and first + 1 < end:
            blocks.append((start, first + 1, is_def))
            blocks.extend(_segment(lines, first + 1, end, depth + 1))
        else:
            blocks.append((start, end, is_def))
    return blocks
