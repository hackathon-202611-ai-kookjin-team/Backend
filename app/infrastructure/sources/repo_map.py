"""저장소 지도(RepoMap) — 큰 저장소에서 "무엇을 물을지" 고르기 위한 순수 계산.

입력은 GitHub git trees API 응답(경로·크기)과 몇몇 파일 내용뿐이고, 네트워크는
`github.py`가 맡는다. 여기서는 다음을 한다.

- 트리 정리: 벤더·생성물·잠금 파일·바이너리·너무 큰 파일을 걸러 낸다.
- 지도: 파일 수, 언어 분포, 추정 줄 수, 디렉터리 요약, 진입점, README 발췌.
- 고르기(`select_units`): 진입점·많이 import되는 모듈·적당한 크기·과제 키워드를 점수로 매겨
  파일 수·바이트 예산 안에서 내용을 가져올 파일만 고른다.
- 의존 요약: 가져온 파일의 import 문(정규식)을 트리 경로로 풀어 디렉터리→디렉터리 간선과
  "가장 많이 import되는 모듈"을 낸다. 풀리지 않는 import는 외부 라이브러리로 센다.
- 커밋 요약: commits API 응답에서 작성자별 개수·최근 메시지. 응답이 없으면 지어내지 않고
  "커밋 정보를 확인할 수 없음"이라고 적는다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from app.domain.submission import CodeOverview

COMMIT_UNAVAILABLE = "커밋 정보를 확인할 수 없음"
BYTES_PER_LINE = 32  # 소스 코드 한 줄 평균 바이트(추정 줄 수용)
README_EXCERPT_CHARS = 900

SOURCE_EXTENSIONS = frozenset(
    {
        ".py", ".ipynb", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".kt", ".c",
        ".h", ".cpp", ".hpp", ".cc", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".scala",
        ".m", ".r", ".sql", ".sh", ".html", ".css", ".vue", ".svelte", ".dart", ".lua",
    }
)  # fmt: skip
EXCLUDED_DIRS = frozenset(
    {
        ".git", "node_modules", "dist", "build", "out", "target", "venv", ".venv", "env",
        "__pycache__", "vendor", "vendors", "third_party", "third-party", "external", ".next",
        ".nuxt", ".idea", ".vscode", "coverage", "migrations", "site-packages", "bower_components",
        "Pods", "DerivedData", "generated", "__generated__", ".gradle", "bin", "obj",
    }
)  # fmt: skip
EXCLUDED_SUFFIXES = (
    ".min.js", ".min.css", ".lock", ".map", ".d.ts", "_pb2.py", "_pb2_grpc.py", ".pb.go",
    ".generated.ts", ".generated.js", ".bundle.js", ".chunk.js",
)  # fmt: skip
LOCK_FILES = frozenset(
    {
        "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "pipfile.lock",
        "cargo.lock", "go.sum", "composer.lock", "gemfile.lock", "uv.lock",
    }
)  # fmt: skip

LANGUAGES: Mapping[str, str] = {
    ".py": "Python", ".ipynb": "Jupyter", ".js": "JavaScript", ".jsx": "JavaScript",
    ".mjs": "JavaScript", ".cjs": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript",
    ".java": "Java", ".kt": "Kotlin", ".c": "C", ".h": "C/C++", ".cpp": "C++", ".hpp": "C++",
    ".cc": "C++", ".cs": "C#", ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".php": "PHP",
    ".swift": "Swift", ".scala": "Scala", ".m": "Objective-C", ".r": "R", ".sql": "SQL",
    ".sh": "Shell", ".html": "HTML", ".css": "CSS", ".vue": "Vue", ".svelte": "Svelte",
    ".dart": "Dart", ".lua": "Lua",
}  # fmt: skip

_ENTRY_NAMES = frozenset(
    {
        "main.py", "__main__.py", "manage.py", "app.py", "wsgi.py", "asgi.py", "server.py",
        "run.py", "cli.py", "main.go", "main.rs", "lib.rs", "main.c", "main.cpp", "main.java",
        "main.kt", "main.dart", "main.swift", "program.cs",
    }
)  # fmt: skip
_ENTRY_STEMS = frozenset({"index", "main", "app", "server"})
_ENTRY_STEM_EXTS = frozenset(
    {".js", ".jsx", ".ts", ".tsx", ".mjs", ".vue", ".svelte", ".html"}
)  # fmt: skip
_TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|spec|e2e)/|(^|/)test_[^/]+$|_test\.(py|go)$|\.(test|spec)\.[jt]sx?$"
)


@dataclass(frozen=True, slots=True)
class TreeFile:
    path: str
    size: int

    @property
    def ext(self) -> str:
        return PurePosixPath(self.path).suffix.lower()

    @property
    def is_source(self) -> bool:
        return self.ext in SOURCE_EXTENSIONS

    @property
    def depth(self) -> int:
        return self.path.count("/")


@dataclass(frozen=True, slots=True)
class RepoMap:
    """정리된 트리와 그 위에서 계산한 지도."""

    files: tuple[TreeFile, ...]  # 걸러 낸 뒤 남은 모든 파일(소스 아닌 것 포함)
    skipped: int  # 벤더·생성물·잠금·너무 큰 파일로 뺀 개수
    truncated: bool  # GitHub가 트리를 다 주지 않았다
    languages: tuple[tuple[str, int], ...]  # (언어, 파일 수) 많은 순
    entry_points: tuple[str, ...]
    readme_path: str | None

    @property
    def source_files(self) -> tuple[TreeFile, ...]:
        return tuple(f for f in self.files if f.is_source)

    @property
    def total_lines_estimate(self) -> int:
        return sum(f.size for f in self.source_files) // BYTES_PER_LINE

    @property
    def primary_language(self) -> str | None:
        return self.languages[0][0] if self.languages else None


# ── 트리 ────────────────────────────────────────────────────────────────


def is_excluded(path: str, size: int, max_file_bytes: int) -> bool:
    """벤더·생성물·잠금·숨김 디렉터리 안의 파일, 너무 큰 파일이면 True."""
    parts = PurePosixPath(path).parts
    if any(part in EXCLUDED_DIRS or part.startswith(".") for part in parts[:-1]):
        return True
    name = parts[-1].lower() if parts else ""
    if name in LOCK_FILES or name.endswith(EXCLUDED_SUFFIXES):
        return True
    return size > max_file_bytes and PurePosixPath(name).suffix in SOURCE_EXTENSIONS


def parse_tree(
    payload: Mapping[str, Any], *, subpath: str | None, max_file_bytes: int
) -> tuple[list[TreeFile], int, bool]:
    """git trees API(`recursive=1`) 응답 → (남은 파일, 뺀 개수, 잘렸는지).

    경로는 저장소 루트 기준 그대로 두고, `subpath`가 있으면 그 아래 파일만 남긴다.
    """
    prefix = f"{subpath.strip('/')}/" if subpath else ""
    kept: list[TreeFile] = []
    skipped = 0
    for item in payload.get("tree") or ():
        if not isinstance(item, Mapping) or item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        if prefix and not path.startswith(prefix):
            continue
        size = int(item.get("size") or 0)
        if not path or size <= 0:
            continue
        if is_excluded(path, size, max_file_bytes):
            skipped += 1
            continue
        kept.append(TreeFile(path=path, size=size))
    return kept, skipped, bool(payload.get("truncated"))


def find_readme(files: Iterable[TreeFile]) -> str | None:
    """가장 얕은 README(.md 우선)."""
    found = [f.path for f in files if PurePosixPath(f.path).name.lower().startswith("readme")]
    if not found:
        return None
    shallowest = min(p.count("/") for p in found)
    roots = [p for p in found if p.count("/") == shallowest]
    roots.sort(key=lambda p: (not p.lower().endswith(".md"), len(p)))
    return roots[0] if roots else None


def detect_entry_points(
    files: Sequence[TreeFile], package_json: str | None = None, package_dir: str = ""
) -> tuple[str, ...]:
    """이름·위치·package.json으로 진입점 후보를 찾는다(얕은 것 먼저, 최대 8개)."""
    paths = {f.path for f in files}
    found: set[str] = set()
    for f in files:
        if not f.is_source or f.depth > 3 or _TEST_PATH.search(f.path):
            continue
        if _looks_like_entry(PurePosixPath(f.path)):
            found.add(f.path)
    for target in _package_json_targets(package_json, package_dir):
        if target in paths:
            found.add(target)
    return tuple(sorted(found, key=lambda p: (p.count("/"), p))[:8])


def _looks_like_entry(pure: PurePosixPath) -> bool:
    name = pure.name
    stem, ext = pure.stem.lower(), pure.suffix.lower()
    return (
        name.lower() in _ENTRY_NAMES
        or name.endswith("Application.java")
        or (stem in _ENTRY_STEMS and ext in _ENTRY_STEM_EXTS)
        or (pure.parts[0] == "cmd" and ext == ".go")
    )


def _package_json_targets(text: str | None, base: str = "") -> list[str]:
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    raw: list[str] = []
    for key in ("main", "module", "browser"):
        if isinstance(data.get(key), str):
            raw.append(data[key])
    bins = data.get("bin")
    if isinstance(bins, str):
        raw.append(bins)
    elif isinstance(bins, dict):
        raw.extend(v for v in bins.values() if isinstance(v, str))
    scripts = data.get("scripts")
    if isinstance(scripts, dict):
        for command in scripts.values():
            if isinstance(command, str):
                raw.extend(
                    re.findall(r"(?:node|ts-node|tsx|nodemon)\s+([\w./-]+\.[cm]?[jt]sx?)", command)
                )
    return [PurePosixPath(base, p.removeprefix("./")).as_posix() for p in raw]


def build_repo_map(
    files: list[TreeFile],
    *,
    skipped: int,
    truncated: bool,
    package_json: str | None = None,
    package_dir: str = "",
) -> RepoMap:
    langs = Counter(LANGUAGES[f.ext] for f in files if f.ext in LANGUAGES)
    return RepoMap(
        files=tuple(files),
        skipped=skipped,
        truncated=truncated,
        languages=tuple(langs.most_common()),
        entry_points=detect_entry_points(files, package_json, package_dir),
        readme_path=find_readme(files),
    )


def tree_summary(repo_map: RepoMap, limit: int = 12) -> str:
    """디렉터리(2단계까지)별 소스 파일 수·추정 줄 수, 큰 순."""
    counts: Counter[str] = Counter()
    sizes: Counter[str] = Counter()
    for f in repo_map.source_files:
        parts = f.path.split("/")
        keys = {"(루트)"} if len(parts) == 1 else {parts[0] + "/"}
        if len(parts) > 2:
            keys.add("/".join(parts[:2]) + "/")
        for key in keys:
            counts[key] += 1
            sizes[key] += f.size
    rows = sorted(counts, key=lambda k: (-sizes[k], k))[:limit]
    rows.sort()
    return "\n".join(
        f"- {key} 파일 {counts[key]}개 · 약 {_lines_label(sizes[key] // BYTES_PER_LINE)}"
        for key in rows
    )


def _lines_label(lines: int) -> str:
    if lines >= 10_000:
        return f"{lines / 10_000:.1f}만 줄"
    return f"{lines:,}줄"


# ── 고르기 ──────────────────────────────────────────────────────────────


def score_file(
    f: TreeFile,
    repo_map: RepoMap,
    keywords: Sequence[str] = (),
    import_counts: Mapping[str, int] | None = None,
) -> float:
    """질문할 가치(설계가 실리는 정도)를 대략 점수로 매긴다."""
    if not f.is_source:
        return float("-inf")
    score = 0.0
    if f.path in repo_map.entry_points:
        score += 50
    if import_counts:
        score += min(36, 6 * import_counts.get(f.path, 0))
    lowered = f.path.lower()
    hits = sum(1 for k in keywords if k and k.lower() in lowered)
    score += min(40, 20 * hits)
    if 1_500 <= f.size <= 40_000:
        score += 15
    elif 400 <= f.size < 1_500:
        score += 5
    elif f.size < 200:
        score -= 15
    elif f.size > 60_000:
        score -= 10
    score -= 3 * max(0, f.depth - 1)
    if _TEST_PATH.search(f.path):
        score -= 25
    name = PurePosixPath(f.path).name.lower()
    if name in ("__init__.py", "setup.py", "conftest.py") or name.endswith(".config.js"):
        score -= 10
    if f.ext in (".html", ".css", ".sql", ".sh"):
        score -= 8
    if repo_map.primary_language and LANGUAGES.get(f.ext) == repo_map.primary_language:
        score += 5
    return score


def select_units(
    repo_map: RepoMap,
    keywords: Sequence[str] = (),
    *,
    max_files: int = 30,
    max_bytes: int = 600_000,
    import_counts: Mapping[str, int] | None = None,
    exclude: Iterable[str] = (),
) -> tuple[TreeFile, ...]:
    """점수 순으로 파일 수·바이트 예산 안에서 내용을 가져올 소스 파일을 고른다(점수 높은 순)."""
    skip = set(exclude)
    ranked = sorted(
        (f for f in repo_map.source_files if f.path not in skip),
        key=lambda f: (-score_file(f, repo_map, keywords, import_counts), f.depth, f.path),
    )
    chosen: list[TreeFile] = []
    total = 0
    for f in ranked:
        if len(chosen) >= max_files:
            break
        if total + f.size > max_bytes:
            continue
        chosen.append(f)
        total += f.size
    return tuple(chosen)


# ── import 의존 ─────────────────────────────────────────────────────────

_PY_IMPORT = re.compile(
    r"^\s*(?:from\s+(\.*[\w.]*)\s+import\s+([\w*, ()]+)|import\s+([\w., ]+))", re.M
)
_JS_IMPORT = re.compile(
    r"""(?:^\s*import\s+(?:[^'"]*?\s+from\s+)?|require\(\s*|import\(\s*)['"]([^'"]+)['"]""", re.M
)
_JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+?)(?:\.\*)?\s*;", re.M)
_GO_IMPORT_BLOCK = re.compile(r"^import\s*\(([^)]*)\)", re.M | re.S)
_GO_IMPORT_LINE = re.compile(r'^import\s+(?:\w+\s+)?"([^"]+)"', re.M)
_GO_QUOTED = re.compile(r'"([^"]+)"')


def parse_imports(path: str, text: str) -> list[tuple[str, ...]]:
    """파일의 import 대상. 항목마다 (먼저 맞춰 볼 후보, …, 마지막 후보) — 언어는 확장자로."""
    ext = PurePosixPath(path).suffix.lower()
    found: list[tuple[str, ...]] = []
    if ext == ".py":
        for frm, names, plain in _PY_IMPORT.findall(text):
            if plain:
                found.extend(
                    (p.strip().split(" as ")[0].strip(),) for p in plain.split(",") if p.strip()
                )
                continue
            cleaned = names.replace("(", " ").replace(")", " ")
            subs = [n.strip().split(" as ")[0].strip() for n in cleaned.split(",")]
            subs = [n for n in subs if n and n != "*"]
            sep = "" if not frm or frm.endswith(".") else "."
            if subs:
                # `from pkg import mod`이면 pkg/mod를 먼저, 아니면 pkg 자체를 가리킨다.
                found.extend((f"{frm}{sep}{name}", frm) for name in subs)
            elif frm:
                found.append((frm,))
    elif ext in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"):
        found.extend((t,) for t in _JS_IMPORT.findall(text))
    elif ext in (".java", ".kt", ".scala"):
        found.extend((t,) for t in _JAVA_IMPORT.findall(text))
    elif ext == ".go":
        for block in _GO_IMPORT_BLOCK.findall(text):
            found.extend((t,) for t in _GO_QUOTED.findall(block))
        found.extend((t,) for t in _GO_IMPORT_LINE.findall(text))
    return [alts for alts in found if alts and alts[0]]


class ModuleIndex:
    """트리의 소스 경로를 import 표기로 찾아 주는 색인."""

    def __init__(self, files: Iterable[TreeFile]) -> None:
        self._paths: set[str] = set()
        self._full: dict[str, str] = {}
        self._by_suffix: dict[str, str] = {}
        # 얕은 경로가 먼저 들어가므로 이름이 겹치면 얕은 쪽이 이긴다.
        for f in sorted(files, key=lambda f: (f.depth, f.path)):
            if not f.is_source:
                continue
            self._paths.add(f.path)
            pure = PurePosixPath(f.path)
            keys = [pure.with_suffix("").as_posix()]
            if pure.stem in ("__init__", "index", "mod") or pure.suffix == ".go":
                keys.append(pure.parent.as_posix())  # 패키지(디렉터리) 자체
            for key in keys:
                self._full.setdefault(key, f.path)
                parts = key.split("/")
                for i in range(len(parts)):
                    self._by_suffix.setdefault("/".join(parts[i:]), f.path)

    def resolve(self, importer: str, target: str) -> str | None:
        """import 표기 하나 → 저장소 안 경로. 외부 라이브러리면 None."""
        ext = PurePosixPath(importer).suffix.lower()
        if ext == ".py":
            return self._resolve_python(importer, target)
        if ext in (".java", ".kt", ".scala"):
            return self._suffix(target.replace(".", "/"))
        if ext == ".go":
            # 모듈 경로(github.com/o/r/internal/pkg)의 뒤 두 마디 이상이 저장소 경로와 맞아야 한다.
            return self._suffix(target, min_parts=2) if "/" in target else None
        return self._resolve_js(importer, target)

    def _resolve_python(self, importer: str, target: str) -> str | None:
        if not target.startswith("."):
            return self._suffix(target.replace(".", "/"))
        dots = len(target) - len(target.lstrip("."))
        rel_dir = PurePosixPath(importer).parent
        for _ in range(dots - 1):
            rel_dir = rel_dir.parent
        rest = target.lstrip(".").replace(".", "/")
        return self._full.get(_normalize((rel_dir / rest).as_posix()))

    def _resolve_js(self, importer: str, target: str) -> str | None:
        # 상대 경로와 별칭(@/, ~/)만 저장소 안이다. 맨 이름은 npm 패키지.
        if target.startswith("."):
            key = _normalize((PurePosixPath(importer).parent / target).as_posix())
            if key in self._paths:
                return key
            stem = PurePosixPath(key).with_suffix("").as_posix()
            return self._full.get(key) or self._full.get(stem)
        if target.startswith(("@/", "~/")):
            rest = target[2:]
            return self._full.get("src/" + rest) or self._full.get(rest)
        return None

    def _suffix(self, key: str, min_parts: int | None = None) -> str | None:
        """경로 뒤쪽이 key와 맞는 파일(src/ 레이아웃·하위 폴더 백엔드 대응).

        `min_parts`가 없으면 key 전체가 경로 끝과 맞아야 한다(`os.path`가 `x/path.py`로
        풀리지 않도록).
        """
        hit = self._full.get(key) or self._full.get("src/" + key)
        if hit:
            return hit
        parts = key.split("/")
        if len(parts) == 1:
            # 한 단어 import(`import utils`)는 얕은 위치일 때만 — 표준 라이브러리 오인을 막는다.
            hit = self._by_suffix.get(key)
            return hit if hit and hit.count("/") <= 1 else None
        need = len(parts) if min_parts is None else min(min_parts, len(parts))
        for i in range(len(parts) - need + 1):
            hit = self._by_suffix.get("/".join(parts[i:]))
            if hit:
                return hit
        return None


def _normalize(path: str) -> str:
    out: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if out:
                out.pop()
            continue
        out.append(part)
    return "/".join(out)


@dataclass(frozen=True, slots=True)
class DependencySummary:
    import_counts: Mapping[str, int]  # 저장소 안 경로 → 그 파일을 import하는 파일 수
    dir_edges: tuple[tuple[str, str, int], ...]  # (from_dir, to_dir, 개수) 많은 순
    external: tuple[tuple[str, int], ...]  # (외부 패키지 첫 이름, 개수)
    analyzed_files: int

    def render(self, limit: int = 8) -> str:
        if not self.analyzed_files:
            return ""
        lines = [f"(가져온 파일 {self.analyzed_files}개의 import 기준)"]
        top = sorted(self.import_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        if top:
            lines.append("많이 import되는 모듈: " + ", ".join(f"{p}({n})" for p, n in top))
        if self.dir_edges:
            lines.append(
                "디렉터리 의존: "
                + ", ".join(f"{a} → {b}({n})" for a, b, n in self.dir_edges[:limit])
            )
        if self.external:
            lines.append(
                "외부 라이브러리: " + ", ".join(f"{p}({n})" for p, n in self.external[:limit])
            )
        return "\n".join(lines)


def summarize_dependencies(index: ModuleIndex, contents: Mapping[str, str]) -> DependencySummary:
    """가져온 파일들의 import를 풀어 의존 요약을 만든다."""
    incoming: dict[str, set[str]] = {}
    edges: Counter[tuple[str, str]] = Counter()
    external: Counter[str] = Counter()
    for importer, text in contents.items():
        seen: set[str] = set()
        for alternatives in parse_imports(importer, text):
            resolved = next(
                (hit for t in alternatives if (hit := index.resolve(importer, t)) is not None),
                None,
            )
            target = alternatives[-1]
            if resolved is None:
                if target and not target.startswith("."):
                    root = re.split(r"[./]", target.lstrip("@"), maxsplit=1)[0]
                    if root and root not in seen:
                        external[root] += 1
                        seen.add(root)
                continue
            if resolved == importer or resolved in seen:
                continue
            seen.add(resolved)
            incoming.setdefault(resolved, set()).add(importer)
            a, b = _dir_of(importer), _dir_of(resolved)
            if a != b:
                edges[(a, b)] += 1
    return DependencySummary(
        import_counts={path: len(srcs) for path, srcs in incoming.items()},
        dir_edges=tuple(
            (a, b, n) for (a, b), n in sorted(edges.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        external=tuple(sorted(external.items(), key=lambda kv: (-kv[1], kv[0]))),
        analyzed_files=len(contents),
    )


def _dir_of(path: str) -> str:
    parent = PurePosixPath(path).parent.as_posix()
    return "(루트)" if parent == "." else parent + "/"


# ── 커밋 ────────────────────────────────────────────────────────────────


def summarize_commits(payload: object, per_page: int = 100) -> str:
    """commits API 응답 → 작성자별 개수와 최근 메시지. 알 수 없으면 `COMMIT_UNAVAILABLE`."""
    if not isinstance(payload, list) or not payload:
        return COMMIT_UNAVAILABLE
    authors: Counter[str] = Counter()
    messages: list[str] = []
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        commit = _mapping(item.get("commit"))
        name = _mapping(item.get("author")).get("login") or _mapping(commit.get("author")).get(
            "name"
        )
        authors[str(name or "(이름 없음)")] += 1
        message = str(commit.get("message") or "").strip().splitlines()
        if message and len(messages) < 5:
            first = message[0]
            messages.append(first if len(first) <= 70 else first[:69] + "…")
    if not authors:
        return COMMIT_UNAVAILABLE
    total = sum(authors.values())
    scope = f"최근 {total}개 기준" if total >= per_page else f"전체 {total}개"
    who = ", ".join(f"{name} {n}개" for name, n in authors.most_common(5))
    lines = [f"커밋 {scope} · 작성자: {who}"]
    if messages:
        lines.append("최근 메시지: " + " / ".join(messages))
    return "\n".join(lines)


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


# ── 개요(도메인 값) ─────────────────────────────────────────────────────


def readme_excerpt(text: str | None, limit: int = README_EXCERPT_CHARS) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    cleaned = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", cleaned)  # 배지·그림
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1].rstrip() + "…"
    return cleaned


def build_overview(
    repo_map: RepoMap,
    *,
    selected: Sequence[str],
    dependencies: DependencySummary | None,
    readme: str | None,
    commit_note: str,
    extra_entry_points: Iterable[str] = (),
) -> CodeOverview:
    entry_points = tuple(dict.fromkeys([*repo_map.entry_points, *extra_entry_points]))[:10]
    languages = repo_map.languages[:6]
    total_src = len(repo_map.source_files)
    lang_text = ", ".join(f"{name} {n}" for name, n in languages) or "알 수 없음"
    summary = (
        f"파일 {len(repo_map.files):,}개(소스 {total_src:,}개) · "
        f"약 {_lines_label(repo_map.total_lines_estimate)} · 언어: {lang_text}. "
        f"그중 {len(selected)}개 파일의 내용을 실었다."
    )
    if repo_map.skipped:
        summary += f" 벤더·생성물·잠금 파일 {repo_map.skipped:,}개는 뺐다."
    if repo_map.truncated:
        summary += " GitHub가 트리 일부만 돌려줘 전체 목록이 아니다."
    return CodeOverview(
        summary=summary,
        file_count=len(repo_map.files),
        source_file_count=total_src,
        total_lines_estimate=repo_map.total_lines_estimate,
        languages=languages,
        entry_points=entry_points,
        tree_summary=tree_summary(repo_map),
        dependency_summary=dependencies.render() if dependencies else "",
        readme_excerpt=readme_excerpt(readme),
        commit_note=commit_note,
        selected_files=tuple(selected),
    )
