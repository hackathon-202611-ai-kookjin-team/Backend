"""큰 저장소 지도·선택·렌더링 — 네트워크 없이 가짜 GitHub(httpx.MockTransport)로."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx
import pytest

from app.application.sources import GithubSource
from app.domain.submission import (
    ANCHOR_MAX_LINES,
    SNIPPET_MAX_LINES,
    CodeChunk,
    CodeOverview,
    MaterialKind,
    SourceKind,
    SourceRef,
    Submission,
)
from app.infrastructure.ai.code_context import render_code_source, segment_blocks
from app.infrastructure.sources.github import GithubLimits, GithubRepoLoader
from app.infrastructure.sources.repo_map import (
    COMMIT_UNAVAILABLE,
    ModuleIndex,
    TreeFile,
    build_repo_map,
    parse_imports,
    parse_tree,
    select_units,
    summarize_commits,
)

# ── 가짜 GitHub ─────────────────────────────────────────────────────────


def fake_github(
    files: Mapping[str, str],
    *,
    tree_only: Mapping[str, int] | None = None,
    commits: Any = None,
    commits_status: int = 200,
    branch: str = "main",
    truncated: bool = False,
    seen: list[str] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    """`files`는 내용까지, `tree_only`는 트리에만(크기만) 있는 파일."""
    sizes = {path: len(text.encode()) for path, text in files.items()} | dict(tree_only or {})
    tree = {
        "sha": "t1",
        "truncated": truncated,
        "tree": [{"path": p, "type": "blob", "size": n} for p, n in sizes.items()]
        + [{"path": "src", "type": "tree"}],
    }

    def raw(path: str) -> httpx.Response:
        if path in files:
            return httpx.Response(200, content=files[path].encode())
        if tree_only and path in tree_only:
            return httpx.Response(200, content=b"x = 1\n" * (tree_only[path] // 6))
        return httpx.Response(404)

    api = {
        "/repos/octo/hello": lambda: httpx.Response(200, json={"default_branch": branch}),
        f"/repos/octo/hello/git/trees/{branch}": lambda: httpx.Response(200, json=tree),
        "/repos/octo/hello/commits": lambda: httpx.Response(
            commits_status, json=commits if commits is not None else []
        ),
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(str(request.url))
        url = request.url
        if url.host == "api.github.com" and url.path in api:
            if "/git/trees/" in url.path:
                assert url.params.get("recursive") == "1"
            return api[url.path]()
        if url.host == "raw.githubusercontent.com":
            return raw(url.path.removeprefix(f"/octo/hello/{branch}/"))
        return httpx.Response(404)

    return handler


def _commit(login: str | None, name: str, message: str) -> dict[str, Any]:
    return {
        "sha": "x",
        "author": {"login": login} if login else None,
        "commit": {"author": {"name": name}, "message": message},
    }


def _py_module(name: str, imports: list[str], functions: int) -> str:
    head = [f"from {mod} import {sym}" for mod, sym in (i.split(":") for i in imports)]
    body: list[str] = []
    for i in range(functions):
        body += [f"def {name}_{i}(x):", f"    y = x + {i}", "    return y", ""]
    return "\n".join([*head, "", *body])


def _large_repo() -> tuple[dict[str, str], dict[str, int]]:
    """내용 있는 핵심 모듈 몇 개 + 트리에만 있는 수천 개(합계 ≈ 20만 줄)."""
    files = {
        "README.md": "# 도서 대출 시스템\n\n![badge](x.svg)\n대출·반납과 연체료를 계산한다.\n",
        "package.json": json.dumps(
            {"main": "web/server.js", "scripts": {"dev": "node web/server.js"}}
        ),
        "web/server.js": "const api = require('./api');\nimport x from '../shared/util.js';\n",
        "web/api.js": "module.exports = {};\n",
        "shared/util.js": "export const x = 1;\n",
        "app/__init__.py": "",
        "app/main.py": _py_module("main", ["app.core.loans:lend", "app.core.fees:fee"], 8)
        + '\nif __name__ == "__main__":\n    main_0(1)\n',
        "app/core/__init__.py": "",
        "app/core/loans.py": _py_module("loans", ["app.core.fees:fee", "datetime:date"], 60),
        "app/core/fees.py": _py_module("fees", ["decimal:Decimal"], 50),
        "app/api/routes.py": _py_module("routes", ["app.core.loans:lend", "fastapi:APIRouter"], 15),
        "app/api/handlers.py": _py_module("handlers", ["app.core.loans:lend"], 10),
        "node_modules/react/index.js": "module.exports = 1;\n",
        "dist/bundle.min.js": "!function(){}",
        "app/migrations/0001_init.py": "x = 1\n",
        "package-lock.json": "{}",
        "logo.png": "PNG",
    }
    tree_only: dict[str, int] = {}
    for d in range(40):
        for f in range(60):
            tree_only[f"app/pkg{d}/mod{f}.py"] = 2_600  # 약 80줄
    for n in range(500):
        tree_only[f"node_modules/lib{n}/index.js"] = 9_000
        tree_only[f"vendor/v{n}.go"] = 4_000
    tree_only["third_party/big.c"] = 50_000
    tree_only["assets/huge.py"] = 900_000  # 생성물로 보고 뺀다
    return files, tree_only


# ── 트리·지도 ───────────────────────────────────────────────────────────


def test_parse_tree_skips_vendored_generated_and_lock_files() -> None:
    files, tree_only = _large_repo()
    payload = {
        "truncated": True,
        "tree": [{"path": p, "type": "blob", "size": len(t) or 1} for p, t in files.items()]
        + [{"path": p, "type": "blob", "size": n} for p, n in tree_only.items()],
    }
    kept, skipped, truncated = parse_tree(payload, subpath=None, max_file_bytes=120_000)
    paths = {f.path for f in kept}
    assert truncated
    assert not any(
        p.startswith(("node_modules/", "vendor/", "third_party/", "dist/")) for p in paths
    )
    assert "package-lock.json" not in paths and "app/migrations/0001_init.py" not in paths
    assert "assets/huge.py" not in paths
    assert skipped >= 1_000
    sub, _, _ = parse_tree(payload, subpath="app/core", max_file_bytes=120_000)
    assert {f.path for f in sub} == {
        "app/core/__init__.py",
        "app/core/loans.py",
        "app/core/fees.py",
    }


def test_repo_map_entry_points_languages_and_selection_cap() -> None:
    files, tree_only = _large_repo()
    payload = {
        "tree": [{"path": p, "type": "blob", "size": len(t) or 1} for p, t in files.items()]
        + [{"path": p, "type": "blob", "size": n} for p, n in tree_only.items()]
    }
    kept, skipped, truncated = parse_tree(payload, subpath=None, max_file_bytes=120_000)
    repo_map = build_repo_map(
        kept, skipped=skipped, truncated=truncated, package_json=files["package.json"]
    )
    assert repo_map.primary_language == "Python"
    assert "app/main.py" in repo_map.entry_points
    assert "web/server.js" in repo_map.entry_points
    assert repo_map.total_lines_estimate > 150_000
    assert repo_map.readme_path == "README.md"

    chosen = select_units(repo_map, max_files=12, max_bytes=40_000)
    assert len(chosen) <= 12
    assert sum(f.size for f in chosen) <= 40_000
    assert chosen[0].path in repo_map.entry_points
    keyed = select_units(repo_map, keywords=("fees",), max_files=3, max_bytes=40_000)
    assert "app/core/fees.py" in [f.path for f in keyed]


def test_import_parsing_and_resolution() -> None:
    py = "import os, app.core.fees\nfrom .loans import lend\nfrom app.core import loans as L\n"
    assert parse_imports("app/core/x.py", py) == [
        ("os",),
        ("app.core.fees",),
        (".loans.lend", ".loans"),
        ("app.core.loans", "app.core"),
    ]
    js = "import a from './a';\nconst b = require('../lib/b');\nimport 'react';\n"
    assert parse_imports("web/x.ts", js) == [("./a",), ("../lib/b",), ("react",)]
    go = 'import (\n  "fmt"\n  "github.com/o/r/internal/store"\n)\n'
    assert ("github.com/o/r/internal/store",) in parse_imports("cmd/main.go", go)
    java = "import com.acme.loans.LoanService;\nimport java.util.*;\n"
    assert parse_imports("A.java", java) == [("com.acme.loans.LoanService",), ("java.util",)]

    index = ModuleIndex(
        [
            TreeFile("backend/app/core/fees.py", 10),
            TreeFile("backend/app/core/loans.py", 10),
            TreeFile("backend/app/core/__init__.py", 1),
            TreeFile("web/a.ts", 1),
            TreeFile("lib/b/index.js", 1),
            TreeFile("internal/store/db.go", 1),
            TreeFile("src/main/java/com/acme/loans/LoanService.java", 1),
            TreeFile("tools/path.py", 1),
        ]
    )
    assert index.resolve("backend/app/x.py", "app.core.fees") == "backend/app/core/fees.py"
    assert index.resolve("backend/app/core/x.py", ".loans") == "backend/app/core/loans.py"
    assert index.resolve("x.py", "os.path") is None  # tools/path.py로 잘못 풀지 않는다
    assert index.resolve("web/x.ts", "./a") == "web/a.ts"
    assert index.resolve("web/x.ts", "../lib/b") == "lib/b/index.js"
    assert index.resolve("web/x.ts", "react") is None
    assert index.resolve("cmd/main.go", "github.com/o/r/internal/store") == "internal/store/db.go"
    assert index.resolve("cmd/main.go", "fmt") is None
    assert (
        index.resolve("A.java", "com.acme.loans.LoanService")
        == "src/main/java/com/acme/loans/LoanService.java"
    )


def test_summarize_commits_and_unavailable() -> None:
    note = summarize_commits(
        [
            _commit("kim", "Kim", "연체료 계산 추가"),
            _commit("kim", "Kim", "fix"),
            _commit(None, "Lee", "init"),
        ]
    )
    assert "kim 2개" in note and "Lee 1개" in note and "전체 3개" in note
    assert "연체료 계산 추가" in note
    assert summarize_commits([]) == COMMIT_UNAVAILABLE
    assert summarize_commits({"message": "Not Found"}) == COMMIT_UNAVAILABLE


# ── 로더 끝까지 ─────────────────────────────────────────────────────────


async def test_loader_builds_overview_for_large_repo_within_caps() -> None:
    files, tree_only = _large_repo()
    commits = [_commit("kim", "Kim", f"작업 {i}") for i in range(100)]
    seen: list[str] = []
    transport = httpx.MockTransport(
        fake_github(files, tree_only=tree_only, commits=commits, seen=seen)
    )
    limits = GithubLimits(max_files=8, max_fetch_bytes=60_000)
    started = time.perf_counter()
    async with httpx.AsyncClient(transport=transport) as client:
        submission = await GithubRepoLoader(client, limits=limits).load(
            GithubSource(url="https://github.com/octo/hello")
        )
    elapsed = time.perf_counter() - started

    raw = [u for u in seen if "raw.githubusercontent.com" in u]
    api = [u for u in seen if "api.github.com" in u]
    assert len(api) == 3  # 저장소 정보·트리·커밋
    assert len(raw) <= limits.max_files + 2  # 고른 파일 + README + package.json
    assert not any("node_modules" in u or "vendor/" in u for u in seen)
    assert elapsed < 5

    paths = [c.path for c in submission.code_chunks]
    assert len(paths) <= limits.max_files
    assert "app/main.py" in paths and "app/core/loans.py" in paths
    overview = submission.overview
    assert overview is not None
    assert overview.file_count > 2_000
    assert overview.total_lines_estimate > 150_000
    assert overview.languages[0][0] == "Python"
    assert "app/main.py" in overview.entry_points
    assert "app/core/loans.py" in overview.dependency_summary
    assert "app/ → app/core/" in overview.dependency_summary or "app/api/ → app/core/" in (
        overview.dependency_summary
    )
    assert (
        "외부 라이브러리: " in overview.dependency_summary
        and "decimal" in overview.dependency_summary
    )
    assert "kim 100개" in overview.commit_note and "최근 100개" in overview.commit_note
    assert "도서 대출 시스템" in overview.readme_excerpt and "badge" not in overview.readme_excerpt
    assert overview.selected_files == tuple(paths)


async def test_loader_commit_note_unavailable_when_commits_fail() -> None:
    files = {"main.py": "def main():\n    return 1\n"}
    transport = httpx.MockTransport(
        fake_github(files, commits={"message": "x"}, commits_status=403)
    )
    async with httpx.AsyncClient(transport=transport) as client:
        submission = await GithubRepoLoader(client).load(GithubSource(url="github.com/octo/hello"))
    assert submission.overview is not None
    assert submission.overview.commit_note == COMMIT_UNAVAILABLE


# ── 렌더링 ──────────────────────────────────────────────────────────────

_NUMBERED = re.compile(r"^\s*(\d+) \| (.*)$")


def _rendered_lines_are_real(text: str, submission: Submission) -> int:
    """번호 붙은 줄이 모두 해당 파일의 실제 줄인지 확인하고 그 개수를 돌려준다."""
    by_path = {c.path: c for c in submission.code_chunks}
    current: CodeChunk | None = None
    count = 0
    for line in text.splitlines():
        if line.startswith("=== FILE: "):
            current = by_path[line.removeprefix("=== FILE: ").removesuffix(" ===")]
            continue
        match = _NUMBERED.match(line)
        if match is None:
            continue
        assert current is not None, line
        number = int(match[1])
        assert current.contains(number), line
        assert current.line(number) == match[2], line
        count += 1
    return count


def _big_submission() -> Submission:
    def module(name: str, n: int) -> tuple[str, ...]:
        lines = ["import os", "from app.core import x", ""]
        for i in range(n):
            lines += [f"def {name}_{i}(a):", "    # 계산", f"    b = a * {i}", "    return b", ""]
        lines += ["class Big:", *[f"    def m{i}(self):\n        return {i}" for i in range(60)]]
        return tuple("\n".join(lines).splitlines())

    chunks = tuple(CodeChunk(path=f"app/m{i}.py", lines=module(f"f{i}", 60)) for i in range(6))
    overview = CodeOverview(
        summary="파일 3,000개(소스 2,400개) · 약 20.0만 줄 · 언어: Python 2400.",
        file_count=3_000,
        source_file_count=2_400,
        total_lines_estimate=200_000,
        languages=(("Python", 2_400),),
        entry_points=("app/m0.py",),
        tree_summary="- app/ 파일 2400개 · 약 20.0만 줄",
        dependency_summary="많이 import되는 모듈: app/m1.py(4)",
        readme_excerpt="도서 대출 시스템\n" * 200,
        commit_note=COMMIT_UNAVAILABLE,
        selected_files=tuple(c.path for c in chunks),
    )
    return Submission(
        title="octo/hello",
        source=SourceRef(kind=SourceKind.GITHUB, label="https://github.com/octo/hello"),
        material=MaterialKind.CODE,
        chunks=chunks,
        overview=overview,
    )


@pytest.mark.parametrize("budget", [1_500, 6_000, 20_000])
def test_render_code_source_respects_budget_and_real_lines(budget: int) -> None:
    submission = _big_submission()
    text, truncated = render_code_source(submission, max_chars=budget)
    assert truncated
    assert len(text) <= budget
    assert text.startswith("[저장소 지도]")
    assert "커밋: 커밋 정보를 확인할 수 없음" in text
    assert "진입점 후보: app/m0.py" in text
    shown = _rendered_lines_are_real(text, submission)
    assert shown > 0
    assert "… (생략: " in text
    # 맨 앞 파일의 첫 함수는 통째로 실린다(파일 가운데서 끊지 않는다).
    assert "   4 | def f0_0(a):" in text and "   7 | def f0_0" not in text
    assert "   7 |     return b" in text


def test_render_code_source_whole_when_it_fits_and_plain_without_overview() -> None:
    submission = _big_submission()
    text, truncated = render_code_source(submission, max_chars=10_000_000)
    assert not truncated and "생략" not in text
    assert _rendered_lines_are_real(text, submission) == sum(
        len(c.lines) for c in submission.code_chunks
    )
    plain = Submission(
        title=submission.title,
        source=submission.source,
        material=MaterialKind.CODE,
        chunks=submission.code_chunks[:1],
    )
    text, truncated = render_code_source(plain, max_chars=10_000_000)
    assert text.startswith("=== FILE: app/m0.py ===\n   1 | import os")
    assert not truncated
    cut, truncated = render_code_source(plain, max_chars=100)
    assert truncated and len(cut) == 100


def test_segment_blocks_splits_top_level_and_glues_decorators() -> None:
    lines = (
        "import os",
        "",
        "@decorator",
        "def a():",
        "    return 1",
        "",
        "class B:",
        "    x = 1",
    )
    blocks = segment_blocks(lines)
    starts = [(s, e, d) for s, e, d in blocks]
    assert (2, 6, True) in starts  # 데코레이터가 def에 붙는다
    assert (6, 8, True) in starts
    assert starts[0][0] == 0 and not starts[0][2]


# ── 도메인: 앵커 범위 상한 ──────────────────────────────────────────────


def _long_file() -> Submission:
    lines = tuple(f"line {n}" for n in range(1, 401))
    return Submission(
        title="t",
        source=SourceRef(kind=SourceKind.GITHUB, label="x"),
        material=MaterialKind.CODE,
        chunks=(CodeChunk(path="a.py", lines=lines),),
    )


def test_code_anchor_range_is_capped_and_snippet_bounded() -> None:
    submission = _long_file()
    anchor = submission.resolve_code_anchor("a.py", 100, 300)
    assert anchor.line_start == 100
    assert anchor.line_end - anchor.line_start + 1 == ANCHOR_MAX_LINES
    assert len(anchor.snippet) <= SNIPPET_MAX_LINES
    assert anchor.snippet[0].number <= 100 and anchor.snippet[-1].number >= anchor.line_end
    # 강조 줄이 범위 뒤쪽이면 강조 줄을 안에 둔 채로 60줄로 줄인다.
    deep = submission.resolve_code_anchor("a.py", 100, 300, highlight_line=250)
    assert deep.line_start <= 250 <= deep.line_end
    assert deep.highlight_line == 250
    assert deep.line_end - deep.line_start + 1 <= ANCHOR_MAX_LINES
    assert len(deep.snippet) <= SNIPPET_MAX_LINES
    assert submission.anchor_text(deep).splitlines()[0] == f"line {deep.line_start}"
    # 짧은 범위는 예전 그대로(앞뒤 8줄).
    short = submission.resolve_code_anchor("a.py", 50, 52)
    assert (short.line_start, short.line_end) == (50, 52)
    assert short.snippet[0].number == 42 and short.snippet[-1].number == 60
