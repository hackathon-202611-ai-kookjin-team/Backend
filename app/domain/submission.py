"""제출물과 제출물 안의 위치(앵커)를 표현하는 값 객체."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.domain.errors import AnchorNotFoundError


class SourceKind(StrEnum):
    """제출물을 어디서 가져왔는가."""

    GITHUB = "github"
    PDF = "pdf"
    FILE = "file"  # PDF가 아닌 업로드(한글·워드·발표·사진) — PDF로 바꿔 쪽으로 읽는다
    SAMPLE = "sample"


class MaterialKind(StrEnum):
    """제출물의 형태 — 앵커와 질문의 형태가 달라진다.

    - CODE: 파일·줄
    - PAGES: 낸 쪽 그림 그대로 + 쪽 위의 상자(블록). 새 업로드·시연 과제는 모두 이것이다.
    - DOCUMENT: 글을 문단으로 다시 짠 것(하위 호환용)
    """

    CODE = "code"
    DOCUMENT = "document"
    PAGES = "pages"


class BlockKind(StrEnum):
    """쪽 위 상자의 종류."""

    TEXT = "text"
    TABLE = "table"
    FIGURE = "figure"
    HANDWRITING = "handwriting"


Box = tuple[float, float, float, float]
"""[x0, y0, x1, y1] — 쪽 크기에 대한 0~1 비율, 왼쪽 위가 원점."""


def normalize_box(box: tuple[float, ...] | list[float]) -> Box:
    """0~1 범위로 자르고 좌표 순서를 바로잡는다. 넓이가 없으면 `AnchorNotFoundError`."""
    if len(box) != 4:
        raise AnchorNotFoundError("상자 좌표는 4개여야 합니다")
    x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in box)
    x0, x1 = min(x0, x1), max(x0, x1)
    y0, y1 = min(y0, y1), max(y0, y1)
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        raise AnchorNotFoundError("넓이가 없는 상자입니다")
    return (round(x0, 4), round(y0, 4), round(x1, 4), round(y1, 4))


@dataclass(frozen=True, slots=True)
class SourceRef:
    """출처 정보. `label`은 사람이 읽는 표기(저장소 URL, 파일명, 샘플 id)."""

    kind: SourceKind
    label: str


@dataclass(frozen=True, slots=True)
class SnippetLine:
    number: int
    text: str


@dataclass(frozen=True, slots=True)
class CodeChunk:
    """코드 파일 하나(또는 그 일부). `lines[0]`이 `first_line`번째 줄이다."""

    path: str
    lines: tuple[str, ...]
    first_line: int = 1

    @property
    def last_line(self) -> int:
        return self.first_line + len(self.lines) - 1

    def contains(self, line: int) -> bool:
        return self.first_line <= line <= self.last_line

    def line(self, number: int) -> str:
        return self.lines[number - self.first_line]

    def numbered(self) -> tuple[SnippetLine, ...]:
        return tuple(
            SnippetLine(number=self.first_line + i, text=text) for i, text in enumerate(self.lines)
        )


@dataclass(frozen=True, slots=True)
class DocumentChunk:
    """글의 한 문단. 쪽·문단 번호는 1부터 센다."""

    page: int
    paragraph: int
    text: str


@dataclass(frozen=True, slots=True)
class PageBlock:
    """쪽 위의 상자 하나: 글 문단, 표, 그림, 손풀이 한 줄. 블록 번호는 쪽 안에서 1부터."""

    page: int
    block: int
    kind: BlockKind
    box: Box
    text: str
    label: str

    @property
    def block_id(self) -> str:
        """탭 보기·Claude 프롬프트에 쓰는 "쪽-블록" id."""
        return f"{self.page}-{self.block}"


@dataclass(frozen=True, slots=True)
class Page:
    """낸 쪽 하나. 크기는 pt, 그림(PNG)은 서버 저장소에 `image_key`로 따로 둔다."""

    page: int
    width: float
    height: float
    blocks: tuple[PageBlock, ...]
    image_key: str

    @property
    def aspect(self) -> float:
        """세로 ÷ 가로(A4 세로 ≈ 1.414, 16:9 슬라이드 ≈ 0.5625)."""
        return round(self.height / self.width, 4) if self.width else 1.0

    @property
    def is_landscape(self) -> bool:
        return self.width > self.height


SourceChunk = CodeChunk | DocumentChunk


@dataclass(frozen=True, slots=True)
class CodeAnchor:
    """코드의 특정 줄 범위. 학생 화면에 보여 줄 스니펫(앞뒤 문맥 포함)을 함께 갖는다."""

    path: str
    line_start: int
    line_end: int
    highlight_line: int
    snippet: tuple[SnippetLine, ...]

    def describe(self) -> str:
        if self.line_start == self.line_end:
            return f"{self.path} {self.line_start}번째 줄"
        return f"{self.path} {self.line_start}~{self.line_end}번째 줄"

    def short_label(self) -> str:
        """표에 들어갈 짧은 위치 표기. 예: "42행", "42–45행"."""
        if self.line_start == self.line_end:
            return f"{self.line_start}행"
        return f"{self.line_start}–{self.line_end}행"


@dataclass(frozen=True, slots=True)
class DocumentAnchor:
    """글의 특정 쪽·문단과 화면에 보여 줄 발췌문."""

    page: int
    paragraph: int
    excerpt: str

    def describe(self) -> str:
        return f"{self.page}쪽 {self.paragraph}번째 문단"

    def short_label(self) -> str:
        """표에 들어갈 짧은 위치 표기. 예: "2쪽 3문단"."""
        return f"{self.page}쪽 {self.paragraph}문단"


@dataclass(frozen=True, slots=True)
class RegionAnchor:
    """쪽 위의 상자 하나(표·그림·문단·손풀이 줄)와 화면에 보여 줄 발췌문."""

    page: int
    block: int
    region_kind: BlockKind
    box: Box
    label: str
    excerpt: str

    def describe(self) -> str:
        return self.label

    def short_label(self) -> str:
        """표에 들어갈 짧은 위치 표기. 예: "1쪽 표 1"."""
        return self.label


Anchor = CodeAnchor | DocumentAnchor | RegionAnchor

# ── 학생에게 보이는 이름표 ───────────────────────────────────────────────────
# 학생은 자기 과제의 쪽·문단 번호를 기억하지 못하고, 화면이 그 자리를 표시해 준다(원칙 6).
# 그래서 학생 화면에 나가는 이름표에는 위치 번호("2쪽", "셋째 문단", "3번 슬라이드", "풀이 2번째 줄")를
# 넣지 않고 그것의 이름만 남긴다("표 3 · 간호진단 우선순위"). 교수 화면은 원래 이름표를 쓴다.
_PAGE_PREFIX = re.compile(r"^\s*\d+\s*(?:쪽|페이지|번\s*슬라이드)\s*(?:·\s*)?")
_ORDINAL_PARAGRAPH = re.compile(
    r"^(?:(?:첫|둘|셋|넷|다섯|여섯|일곱|여덟|아홉|열)째|\d+\s*번째|\d+)\s*문단\s*(?:·\s*)?"
)
_NTH_LINE = re.compile(r"\s*\d+\s*번째\s*줄")
_BARE_NUMBERED = re.compile(r"^(표|그림)\s*\d+$")
_OWN_CAPTION = re.compile(r"^\s*(?:표|그림|table|figure|fig\.?)\s*\d+", re.IGNORECASE)
_ANY_POSITION = re.compile(
    r"\d+\s*(?:쪽|페이지)|\d+\s*번\s*슬라이드|\d+\s*번째\s*(?:문단|줄)|\d+\s*문단|"
    r"(?:첫|둘|셋|넷|다섯|여섯|일곱|여덟|아홉|열)째\s*문단"
)


def has_position_number(text: str) -> bool:
    """글에 쪽·문단·슬라이드·줄 번호 같은 위치 표기가 들어 있나(코드의 "19행"은 해당 없음)."""
    return _ANY_POSITION.search(text) is not None


def student_label(label: str, text: str = "") -> str:
    """위치 번호를 뺀 이름표. `text`(그 상자의 글)는 "표 1"의 번호가 학생이 직접 붙인 것인지 볼 때 쓴다.

    "2쪽 표 3 · 간호진단 우선순위" → "표 3 · 간호진단 우선순위", "1쪽 첫째 문단 · 대상자 소개" → "대상자 소개",
    "2쪽 셋째 문단" → "문단", "3번 슬라이드 · 5 Forces 표" → "5 Forces 표", "풀이 2번째 줄" → "풀이 줄".
    """
    name = _PAGE_PREFIX.sub("", label.strip())
    stripped = _ORDINAL_PARAGRAPH.sub("", name)
    if stripped != name:
        name = stripped.strip() or "문단"
    name = _NTH_LINE.sub(" 줄", name).strip()
    bare = _BARE_NUMBERED.match(name)
    if bare and not _OWN_CAPTION.match(text):
        name = bare.group(1)  # 서버가 센 번호일 뿐, 종이에 적힌 번호가 아니다
    if has_position_number(name):  # 그래도 남은 위치 표기는 지운다
        name = " ".join(_ANY_POSITION.sub(" ", name).split()).strip(" ·")
    return name or "표시한 부분"


SNIPPET_CONTEXT_LINES = 8  # 시험 화면 코드 패널이 비어 보이지 않도록 앞뒤 8줄(파일 경계에서 잘림)
ANCHOR_MAX_LINES = 60  # 함수·블록 단위 앵커도 이 길이까지만(끝을 자르고 강조 줄은 안에 둔다)
SNIPPET_MAX_LINES = 80  # 시험 화면 코드 창(snippet) 최대 줄 수 — 긴 범위는 앞뒤 문맥을 줄인다
EXCERPT_MAX_CHARS = 400


@dataclass(frozen=True, slots=True)
class CodeOverview:
    """큰 저장소의 지도 — 질문 생성기가 "어디가 설계의 중심인지" 보도록 함께 보낸다.

    지도는 트리·import·커밋 API에서 계산한 사실만 담는다(추정치는 `total_lines_estimate`뿐).
    `selected_files`는 내용을 실어 `chunks`에 들어간 파일들(중요한 순).
    """

    summary: str
    file_count: int
    source_file_count: int
    total_lines_estimate: int
    languages: tuple[tuple[str, int], ...] = ()  # (언어, 파일 수) 많은 순
    entry_points: tuple[str, ...] = ()
    tree_summary: str = ""
    dependency_summary: str = ""
    readme_excerpt: str = ""
    commit_note: str = ""
    selected_files: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Submission:
    """학생이 낸 과제. 질문은 반드시 이 안의 실제 위치를 가리켜야 한다."""

    title: str
    source: SourceRef
    material: MaterialKind
    chunks: tuple[SourceChunk, ...]
    sheets: tuple[Page, ...] = ()  # material=PAGES일 때 쪽들(블록 포함)
    overview: CodeOverview | None = None  # material=CODE인 큰 저장소의 지도(없으면 None)

    @property
    def code_chunks(self) -> tuple[CodeChunk, ...]:
        return tuple(c for c in self.chunks if isinstance(c, CodeChunk))

    @property
    def document_chunks(self) -> tuple[DocumentChunk, ...]:
        return tuple(c for c in self.chunks if isinstance(c, DocumentChunk))

    @property
    def page_blocks(self) -> tuple[PageBlock, ...]:
        return tuple(block for sheet in self.sheets for block in sheet.blocks)

    def sheet(self, page: int) -> Page | None:
        return next((s for s in self.sheets if s.page == page), None)

    def page_block(self, page: int, block: int) -> PageBlock:
        """쪽·블록이 실제로 있는지 확인한다. 없으면 `AnchorNotFoundError`."""
        sheet = self.sheet(page)
        found = (
            next((b for b in sheet.blocks if b.block == block), None) if sheet is not None else None
        )
        if found is None:
            raise AnchorNotFoundError(f"{page}쪽 {block}번 상자가 제출물에 없습니다")
        return found

    def resolve_region_anchor(self, page: int, block: int) -> RegionAnchor:
        """쪽·블록이 실제로 존재하는지 검증하고 발췌문이 붙은 앵커를 만든다."""
        found = self.page_block(page, block)
        return RegionAnchor(
            page=found.page,
            block=found.block,
            region_kind=found.kind,
            box=found.box,
            label=found.label,
            excerpt=_excerpt(found.text),
        )

    def resolve_code_anchor(
        self,
        path: str,
        line_start: int,
        line_end: int,
        highlight_line: int | None = None,
        context: int = SNIPPET_CONTEXT_LINES,
    ) -> CodeAnchor:
        """경로·줄 범위가 실제로 존재하는지 검증하고 스니펫이 붙은 앵커를 만든다."""
        if line_end < line_start:
            line_start, line_end = line_end, line_start
        chunk = next(
            (
                c
                for c in self.code_chunks
                if c.path == path and c.contains(line_start) and c.contains(line_end)
            ),
            None,
        )
        if chunk is None:
            raise AnchorNotFoundError(f"{path}:{line_start}-{line_end} 위치가 제출물에 없습니다")
        highlight = highlight_line if highlight_line is not None else line_start
        if not line_start <= highlight <= line_end:
            highlight = line_start
        line_start, line_end = _cap_range(line_start, line_end, highlight)
        span = line_end - line_start + 1
        context = max(0, min(context, (SNIPPET_MAX_LINES - span) // 2))
        first = max(chunk.first_line, line_start - context)
        last = min(chunk.last_line, line_end + context)
        snippet = tuple(SnippetLine(number=n, text=chunk.line(n)) for n in range(first, last + 1))
        return CodeAnchor(
            path=path,
            line_start=line_start,
            line_end=line_end,
            highlight_line=highlight,
            snippet=snippet,
        )

    def resolve_document_anchor(self, page: int, paragraph: int) -> DocumentAnchor:
        """쪽·문단이 실제로 존재하는지 검증하고 발췌문이 붙은 앵커를 만든다."""
        chunk = next(
            (c for c in self.document_chunks if c.page == page and c.paragraph == paragraph),
            None,
        )
        if chunk is None:
            raise AnchorNotFoundError(f"{page}쪽 {paragraph}번째 문단이 제출물에 없습니다")
        return DocumentAnchor(page=page, paragraph=paragraph, excerpt=_excerpt(chunk.text))

    def anchor_text(self, anchor: Anchor) -> str:
        """앵커가 가리키는 원문 텍스트(평가·꼬리질문 프롬프트용)."""
        if isinstance(anchor, CodeAnchor):
            return "\n".join(
                line.text
                for line in anchor.snippet
                if anchor.line_start <= line.number <= anchor.line_end
            )
        if isinstance(anchor, RegionAnchor):
            found = self.page_block(anchor.page, anchor.block)
            return found.text or anchor.label
        return anchor.excerpt


def _cap_range(line_start: int, line_end: int, highlight: int) -> tuple[int, int]:
    """범위를 `ANCHOR_MAX_LINES` 줄로 줄인다. 시작(함수 머리)을 지키되 강조 줄은 늘 안에 둔다."""
    if line_end - line_start + 1 <= ANCHOR_MAX_LINES:
        return line_start, line_end
    end = min(line_end, max(line_start + ANCHOR_MAX_LINES - 1, highlight + 10))
    start = max(line_start, end - ANCHOR_MAX_LINES + 1)
    return start, end


def _excerpt(text: str) -> str:
    if len(text) > EXCERPT_MAX_CHARS:
        return text[: EXCERPT_MAX_CHARS - 1].rstrip() + "…"
    return text
