from __future__ import annotations

import httpx
import pytest

from app.application.errors import (
    EmptySourceError,
    InvalidSourceError,
    SourceNotFoundError,
    SourceUnavailableError,
    UnsupportedSourceError,
)
from app.application.sources import GithubSource, PdfSource, SampleSource, SourceLoaderRegistry
from app.domain.submission import MaterialKind, SourceKind
from app.infrastructure.sources.github import GithubLimits, GithubRepoLoader, parse_repo_url
from app.infrastructure.sources.pdf import PdfLoader
from app.infrastructure.sources.samples import SampleLibrary
from app.infrastructure.sources.text import split_paragraphs
from tests.infrastructure.pdf_fixture import build_pdf
from tests.infrastructure.test_repo_map import fake_github

# ── PDF ─────────────────────────────────────────────────────────────────


async def test_pdf_loader_splits_pages_and_paragraphs() -> None:
    pdf = build_pdf(
        [
            [
                "Sleep and grades of 120 students were compared.",
                "",
                "Students sleeping over seven hours scored 3.8 on average,",
                "which is 0.7 higher than the short sleepers.",
            ],
            ["However the causal direction may be reversed because good students finish early."],
        ],
        title="Sleep Report",
    )
    submission = await PdfLoader().load(PdfSource(filename="report.pdf", content=pdf))
    assert submission.material is MaterialKind.DOCUMENT
    assert submission.source.kind is SourceKind.PDF
    assert submission.title == "Sleep Report"
    pages = {c.page for c in submission.document_chunks}
    assert pages == {1, 2}
    first_page = [c for c in submission.document_chunks if c.page == 1]
    assert len(first_page) == 2
    assert first_page[1].text.startswith("Students sleeping over seven hours")
    assert "0.7 higher" in first_page[1].text
    assert submission.resolve_document_anchor(2, 1).excerpt.startswith("However")


async def test_pdf_loader_rejects_garbage_and_empty_text() -> None:
    loader = PdfLoader()
    with pytest.raises(InvalidSourceError):
        await loader.load(PdfSource(filename="x.pdf", content=b"not a pdf"))
    with pytest.raises(InvalidSourceError):
        await loader.load(PdfSource(filename="x.pdf", content=b"%PDF-1.4 broken"))
    with pytest.raises(EmptySourceError):
        await loader.load(PdfSource(filename="blank.pdf", content=build_pdf([[]])))
    with pytest.raises(InvalidSourceError):
        await PdfLoader(max_bytes=10).load(PdfSource(filename="x.pdf", content=build_pdf([["a"]])))


def test_paragraph_splitter_without_blank_lines_uses_sentence_ends() -> None:
    text = (
        "This is a long line of the first paragraph that keeps going\n"
        "and ends here.\n"
        "Second paragraph is here and it is also quite long to fill\n"
        "the line width.\n"
    )
    assert len(split_paragraphs(text)) == 2


# ── GitHub ───────────────────────────────────────────────────────────────


def _client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=handler)


async def test_github_loader_reads_tree_and_filters_source_files() -> None:
    files = {
        "main.py": "def main():\n    return 1\n",
        "src/util.py": "x = {}\n",
        "README.md": "# hi",
        "node_modules/lib/index.js": "var a = 1;",
        "dist/app.min.js": "a",
        "image.png": "png",
    }
    seen: list[str] = []
    async with _client(httpx.MockTransport(fake_github(files, seen=seen))) as client:
        submission = await GithubRepoLoader(client).load(
            GithubSource(url="https://github.com/octo/hello")
        )
    assert seen[0] == "https://api.github.com/repos/octo/hello"
    assert seen[1] == "https://api.github.com/repos/octo/hello/git/trees/main?recursive=1"
    assert [c.path for c in submission.code_chunks] == ["main.py", "src/util.py"]
    assert not any("node_modules" in url or "dist/" in url for url in seen)
    assert submission.title == "octo/hello"
    assert submission.source.label == "https://github.com/octo/hello"
    assert submission.resolve_code_anchor("main.py", 2, 2).snippet[-1].text == "    return 1"
    assert submission.overview is not None and "main.py" in submission.overview.entry_points


async def test_github_loader_respects_subpath_and_limits() -> None:
    files = {f"pkg/m{i}.py": "a = 1\n" * 5 for i in range(5)} | {"other.py": "b = 2\n"}
    seen: list[str] = []
    async with _client(httpx.MockTransport(fake_github(files, seen=seen))) as client:
        loader = GithubRepoLoader(client, limits=GithubLimits(max_files=3))
        submission = await loader.load(
            GithubSource(url="https://github.com/octo/hello/tree/main/pkg")
        )
    assert len(submission.code_chunks) == 3
    assert all(c.path.startswith("pkg/") for c in submission.code_chunks)
    assert not any(url.endswith("/other.py") for url in seen)
    assert submission.title == "octo/hello/pkg"


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (404, SourceNotFoundError),
        (403, SourceUnavailableError),
        (409, EmptySourceError),
        (500, SourceUnavailableError),
    ],
)
async def test_github_loader_maps_http_errors(status: int, error: type[Exception]) -> None:
    async with _client(httpx.MockTransport(lambda r: httpx.Response(status))) as client:
        with pytest.raises(error):
            await GithubRepoLoader(client).load(GithubSource(url="github.com/octo/hello"))


async def test_github_loader_network_failure_and_empty_repo() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    async with _client(httpx.MockTransport(boom)) as client:
        with pytest.raises(SourceUnavailableError):
            await GithubRepoLoader(client).load(GithubSource(url="github.com/octo/hello"))
    async with _client(httpx.MockTransport(fake_github({"README.md": "# only docs"}))) as client:
        with pytest.raises(EmptySourceError):
            await GithubRepoLoader(client).load(GithubSource(url="github.com/octo/hello"))


def test_parse_repo_url() -> None:
    ref = parse_repo_url("https://github.com/octo/hello.git")
    assert (ref.owner, ref.repo, ref.ref, ref.subpath) == ("octo", "hello", None, None)
    ref = parse_repo_url("github.com/octo/hello/tree/dev/src/app/")
    assert (ref.ref, ref.subpath) == ("dev", "src/app")
    with pytest.raises(InvalidSourceError):
        parse_repo_url("https://gitlab.com/octo/hello")


# ── 샘플과 레지스트리 ─────────────────────────────────────────────────────


async def test_samples_and_registry_dispatch() -> None:
    library = SampleLibrary()
    registry = SourceLoaderRegistry().register("sample", library)
    samples = library.list_samples()
    ids = [s.id for s in samples]
    assert "word-count" in ids and "sleep-report" not in ids  # 예전 글 과제는 목록에서 내렸다
    assert {s.id: s.major for s in samples}["word-count"] == "컴퓨터공학"
    code = await registry.load(SampleSource(sample_id="word-count"))
    assert code.material is MaterialKind.CODE
    doc = await registry.load(SampleSource(sample_id="sleep-report"))  # 하위 호환으로 읽힌다
    assert doc.material is MaterialKind.DOCUMENT
    assert {c.page for c in doc.document_chunks} == {1, 2}
    with pytest.raises(SourceNotFoundError):
        await registry.load(SampleSource(sample_id="nope"))
    with pytest.raises(UnsupportedSourceError):
        await registry.load(GithubSource(url="github.com/a/b"))
