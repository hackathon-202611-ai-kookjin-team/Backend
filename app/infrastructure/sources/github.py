"""공개 GitHub 저장소 로더 — 큰 저장소도 "지도 먼저, 내용은 고른 것만".

흐름(API 호출 3번 + 원문 내려받기 최대 `max_files`+2번):

1. `GET /repos/{o}/{r}` — 브랜치를 지정하지 않았으면 기본 브랜치를 알아낸다.
2. `GET /repos/{o}/{r}/git/trees/{branch}?recursive=1` — 트리 전체(경로·크기)를 한 번에 받는다.
   GitHub가 `truncated: true`를 주면(항목 10만 개·7MB 초과) 받은 만큼으로 지도를 만들고
   개요에 그렇게 적는다.
3. 동시에: commits API(작성자·최근 메시지), README·package.json 원문.
4. `repo_map.select_units`로 고른 파일 원문을 두 차례에 나눠 내려받는다. 1차는 트리만 보고
   (진입점·크기·깊이·키워드), 2차는 1차 파일의 import로 "많이 import되는 모듈"을 알아낸 뒤
   남은 자리를 채운다. 원문은 `raw.githubusercontent.com`에서 받는다 — API 한도(비인증 시간당
   60회)를 쓰지 않는다. 동시 요청 수는 `fetch_concurrency`로 묶는다.

얕은 clone 대신 trees API를 쓴 이유: git 실행 파일·디스크가 필요 없고, 트리 전체가 요청 한 번이며,
기존 HTTP 타임아웃·공개 저장소 정책 안에서 돈다. 예전 zipball 방식은 20만 줄 저장소면
수십 MB를 다 받은 뒤 30개만 골랐다 — 이제는 고른 파일만 받는다.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote

import httpx

from app.application.errors import (
    EmptySourceError,
    InvalidSourceError,
    SourceNotFoundError,
    SourceUnavailableError,
)
from app.application.sources import GithubSource
from app.domain.submission import CodeChunk, MaterialKind, SourceKind, SourceRef, Submission
from app.infrastructure.sources.repo_map import (
    COMMIT_UNAVAILABLE,
    ModuleIndex,
    RepoMap,
    TreeFile,
    build_overview,
    build_repo_map,
    find_readme,
    parse_tree,
    score_file,
    select_units,
    summarize_commits,
    summarize_dependencies,
)

logger = logging.getLogger(__name__)

_REPO_URL = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/"
    r"(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?"
    r"(?:/tree/(?P<ref>[^/]+)(?:/(?P<subpath>.+?))?)?/?$"
)
_PY_MAIN_GUARD = re.compile(r"^if\s+__name__\s*==\s*['\"]__main__['\"]", re.M)
COMMITS_PER_PAGE = 100
README_MAX_BYTES = 60_000


@dataclass(frozen=True, slots=True)
class RepoRef:
    owner: str
    repo: str
    ref: str | None
    subpath: str | None

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"


def parse_repo_url(url: str) -> RepoRef:
    match = _REPO_URL.match(url.strip())
    if match is None:
        raise InvalidSourceError("github.com/<owner>/<repo> 형식의 공개 저장소 주소가 필요합니다")
    return RepoRef(
        owner=match["owner"],
        repo=match["repo"],
        ref=match["ref"],
        subpath=match["subpath"].strip("/") if match["subpath"] else None,
    )


@dataclass(frozen=True, slots=True)
class GithubLimits:
    """`max_files`: 내용을 실을 파일 수(예전 뜻 그대로). 나머지는 지도에만 오른다."""

    max_files: int = 30
    max_fetch_bytes: int = 600_000  # 내용을 받을 파일 크기 합(트리의 size 기준)
    max_file_bytes: int = 120_000  # 이보다 큰 소스 파일은 생성물로 보고 뺀다
    max_lines_per_file: int = 800
    max_total_lines: int = 8_000
    fetch_concurrency: int = 8


class GithubRepoLoader:
    """`SourceLoader[GithubSource]` 구현. HTTP 클라이언트는 주입받는다(테스트에서 mock)."""

    API_BASE = "https://api.github.com"
    RAW_BASE = "https://raw.githubusercontent.com"

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        token: str | None = None,
        limits: GithubLimits | None = None,
    ) -> None:
        self._client = client
        self._token = token
        self._limits = limits or GithubLimits()

    async def load(self, request: GithubSource) -> Submission:
        return await self.load_with_keywords(request)

    async def load_with_keywords(
        self, request: GithubSource, keywords: Sequence[str] = ()
    ) -> Submission:
        """`keywords`(과제·평가 기준 낱말)가 경로에 든 파일을 더 먼저 고른다."""
        repo = parse_repo_url(request.url)
        ref = repo.ref or await self._default_branch(repo)
        tree = await self._api_json(
            f"/repos/{repo.owner}/{repo.repo}/git/trees/{quote(ref, safe='')}?recursive=1", repo
        )
        files, skipped, truncated = parse_tree(
            tree, subpath=repo.subpath, max_file_bytes=self._limits.max_file_bytes
        )
        by_path = {f.path: f for f in files}
        readme_path = find_readme(files)
        package_path = min(
            (p for p in by_path if PurePosixPath(p).name == "package.json"), key=len, default=None
        )
        commits, readme, package_json = await asyncio.gather(
            self._commit_note(repo, ref),
            self._fetch_text(repo, ref, readme_path, README_MAX_BYTES),
            self._fetch_text(repo, ref, package_path),
        )
        repo_map = build_repo_map(
            files,
            skipped=skipped,
            truncated=truncated,
            package_json=package_json,
            package_dir=PurePosixPath(package_path).parent.as_posix() if package_path else "",
        )
        if not repo_map.source_files:
            raise EmptySourceError("저장소에서 읽을 수 있는 소스 파일을 찾지 못했습니다")

        contents, import_counts = await self._fetch_selected(repo, ref, repo_map, keywords)
        if not contents:
            raise EmptySourceError("저장소에서 읽을 수 있는 소스 파일을 찾지 못했습니다")
        order = sorted(
            contents,
            key=lambda p: (-score_file(by_path[p], repo_map, keywords, import_counts), p),
        )
        chunks = self._chunks(order, contents, repo)
        if not chunks:
            raise EmptySourceError("저장소에서 읽을 수 있는 소스 파일을 찾지 못했습니다")
        dependencies = summarize_dependencies(ModuleIndex(repo_map.files), contents)
        main_guards = [p for p in order if p.endswith(".py") and _PY_MAIN_GUARD.search(contents[p])]
        overview = build_overview(
            repo_map,
            selected=[c.path for c in chunks],
            dependencies=dependencies,
            readme=readme,
            commit_note=commits,
            extra_entry_points=main_guards,
        )
        label = f"https://github.com/{repo.full_name}"
        return Submission(
            title=repo.full_name + (f"/{repo.subpath}" if repo.subpath else ""),
            source=SourceRef(kind=SourceKind.GITHUB, label=label),
            material=MaterialKind.CODE,
            chunks=tuple(chunks),
            overview=overview,
        )

    # ── 고르기·내려받기 ──────────────────────────────────────────────────

    async def _fetch_selected(
        self, repo: RepoRef, ref: str, repo_map: RepoMap, keywords: Sequence[str]
    ) -> tuple[dict[str, str], Mapping[str, int]]:
        limits = self._limits
        first_quota = limits.max_files if limits.max_files <= 3 else (limits.max_files * 2) // 3
        first = select_units(
            repo_map, keywords, max_files=first_quota, max_bytes=limits.max_fetch_bytes
        )
        contents = await self._fetch_many(repo, ref, first)
        index = ModuleIndex(repo_map.files)
        import_counts = summarize_dependencies(index, contents).import_counts
        room = limits.max_files - len(first)  # 실패한 내려받기도 자리를 쓴다(요청 수 상한)
        used = sum(f.size for f in first)
        if room > 0:
            second = select_units(
                repo_map,
                keywords,
                max_files=room,
                max_bytes=limits.max_fetch_bytes - used,
                import_counts=import_counts,
                exclude=[f.path for f in first],
            )
            contents.update(await self._fetch_many(repo, ref, second))
            import_counts = summarize_dependencies(index, contents).import_counts
        return contents, import_counts

    async def _fetch_many(
        self, repo: RepoRef, ref: str, files: Iterable[TreeFile]
    ) -> dict[str, str]:
        gate = asyncio.Semaphore(max(1, self._limits.fetch_concurrency))

        async def one(f: TreeFile) -> tuple[str, str | None]:
            async with gate:
                return f.path, await self._fetch_text(repo, ref, f.path)

        results = await asyncio.gather(*(one(f) for f in files))
        return {path: text for path, text in results if text is not None}

    def _chunks(
        self, order: Sequence[str], contents: Mapping[str, str], repo: RepoRef
    ) -> list[CodeChunk]:
        chunks: list[CodeChunk] = []
        total_lines = 0
        for path in order:
            if total_lines >= self._limits.max_total_lines:
                logger.info("%s: 줄 상한 도달, 나머지 생략", repo.full_name)
                break
            lines = contents[path].splitlines()[: self._limits.max_lines_per_file]
            lines = lines[: self._limits.max_total_lines - total_lines]
            if not any(line.strip() for line in lines):
                continue
            chunks.append(CodeChunk(path=path, lines=tuple(lines)))
            total_lines += len(lines)
        return chunks

    # ── HTTP ────────────────────────────────────────────────────────────

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "seolmyeong-backend"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    async def _default_branch(self, repo: RepoRef) -> str:
        info = await self._api_json(f"/repos/{repo.owner}/{repo.repo}", repo)
        branch = info.get("default_branch")
        return branch if isinstance(branch, str) and branch else "HEAD"

    async def _api_json(self, path: str, repo: RepoRef) -> Mapping[str, Any]:
        try:
            response = await self._client.get(
                self.API_BASE + path, headers=self._headers(), follow_redirects=True
            )
        except httpx.HTTPError as exc:
            raise SourceUnavailableError("GitHub에 연결하지 못했습니다") from exc
        if response.status_code == 404:
            raise SourceNotFoundError(
                f"{repo.full_name} 저장소를 찾을 수 없습니다(공개 저장소인지 확인)"
            )
        if response.status_code == 409:
            raise EmptySourceError("빈 저장소입니다")
        if response.status_code in (403, 429):
            raise SourceUnavailableError("GitHub 요청 한도를 넘었습니다. 잠시 후 다시 시도")
        if response.status_code >= 400:
            raise SourceUnavailableError(f"GitHub 응답 오류({response.status_code})")
        try:
            data = response.json()
        except ValueError as exc:
            raise SourceUnavailableError("GitHub 응답을 읽지 못했습니다") from exc
        if not isinstance(data, Mapping):
            raise SourceUnavailableError("GitHub 응답 형식이 예상과 다릅니다")
        return data

    async def _commit_note(self, repo: RepoRef, ref: str) -> str:
        """작성자별 커밋 수·최근 메시지. 실패하면 지어내지 않고 '확인할 수 없음'."""
        params = {"per_page": str(COMMITS_PER_PAGE), "sha": ref}
        if repo.subpath:
            params["path"] = repo.subpath
        try:
            response = await self._client.get(
                f"{self.API_BASE}/repos/{repo.owner}/{repo.repo}/commits",
                params=params,
                headers=self._headers(),
                follow_redirects=True,
            )
            if response.status_code != 200:
                return COMMIT_UNAVAILABLE
            return summarize_commits(response.json(), per_page=COMMITS_PER_PAGE)
        except (httpx.HTTPError, ValueError):
            return COMMIT_UNAVAILABLE

    async def _fetch_text(
        self, repo: RepoRef, ref: str, path: str | None, max_bytes: int | None = None
    ) -> str | None:
        """원문 한 파일(UTF-8). 없거나 실패하거나 너무 크면 None — 그 파일만 빠진다."""
        if path is None:
            return None
        url = f"{self.RAW_BASE}/{repo.owner}/{repo.repo}/{quote(ref, safe='')}/{quote(path)}"
        limit = max_bytes or self._limits.max_file_bytes * 2
        try:
            response = await self._client.get(url, headers=self._headers(), follow_redirects=True)
        except httpx.HTTPError:
            logger.info("%s: %s 내려받기 실패", repo.full_name, path)
            return None
        if response.status_code != 200:
            return None
        body = response.content[:limit] if max_bytes else response.content
        if len(body) > limit:
            return None
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            return body.decode("utf-8", errors="ignore") if max_bytes else None
