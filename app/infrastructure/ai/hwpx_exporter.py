"""HWPX 내보내기 어댑터.

`NodeHwpxExporter`: `node build.mjs <blocks.json> <out.hwpx>`를 비동기로 실행한다.
`FakeHwpxExporter`: 테스트·시연용으로 `b"FAKE_HWPX"`를 반환한다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path

from app.domain.handover import ExportFailedError, ExportUnavailableError

logger = logging.getLogger(__name__)


class NodeHwpxExporter:
    """로컬 node.js 엔진으로 HWPX를 생성한다.

    엔진 파일(`build.mjs`) 또는 런타임 파일(`rhwp.js`)이 없으면 `ExportUnavailableError`,
    실패·타임아웃이면 `ExportFailedError`를 낸다.
    """

    def __init__(
        self,
        engine_dir: str | Path,
        runtime_dir: str | Path | None = None,
        node: str = "node",
        timeout_sec: float = 30.0,
    ) -> None:
        self._engine_dir = Path(engine_dir)
        if runtime_dir is None:
            self._runtime_dir = Path.home() / ".local/share/handover-rhwp/runtime"
        else:
            self._runtime_dir = Path(runtime_dir)
        self._node = node
        self._timeout_sec = timeout_sec

    @property
    def _build_mjs(self) -> Path:
        return self._engine_dir / "build.mjs"

    @property
    def _rhwp_js(self) -> Path:
        return self._runtime_dir / "rhwp.js"

    async def export_hwpx(self, blocks: list[dict[str, object]]) -> bytes:
        if not self._build_mjs.exists():
            raise ExportUnavailableError(f"HWPX 엔진 파일이 없어요: {self._build_mjs}")
        if not self._rhwp_js.exists():
            raise ExportUnavailableError(f"HWPX 런타임 파일이 없어요: {self._rhwp_js}")

        with tempfile.TemporaryDirectory() as tmp:
            blocks_path = Path(tmp) / "blocks.json"
            out_path = Path(tmp) / "out.hwpx"
            blocks_path.write_text(json.dumps(blocks, ensure_ascii=False), encoding="utf-8")

            env = dict(os.environ)
            env["TALKDOC_RHWP_RUNTIME"] = str(self._runtime_dir)

            try:
                proc = await asyncio.create_subprocess_exec(
                    self._node,
                    str(self._build_mjs),
                    str(blocks_path),
                    str(out_path),
                    env=env,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    _, stderr = await asyncio.wait_for(
                        proc.communicate(), timeout=self._timeout_sec
                    )
                except TimeoutError as exc:
                    proc.kill()
                    await proc.wait()
                    raise ExportFailedError(
                        f"HWPX 내보내기가 {self._timeout_sec}초 안에 끝나지 않았어요."
                    ) from exc
            except FileNotFoundError as exc:
                raise ExportUnavailableError(
                    f"node 실행 파일을 찾을 수 없어요: {self._node}"
                ) from exc
            except ExportFailedError:
                raise
            except Exception as exc:
                raise ExportFailedError(f"HWPX 내보내기 중 오류가 생겼어요: {exc}") from exc

            if proc.returncode != 0:
                detail = stderr.decode("utf-8", errors="replace") if stderr else ""
                logger.warning("hwpx engine 실패(code=%d): %s", proc.returncode, detail[:500])
                raise ExportFailedError(f"HWPX 엔진이 실패했어요(코드 {proc.returncode}).")

            if not out_path.exists():
                raise ExportFailedError("HWPX 엔진이 파일을 만들지 않았어요.")

            return out_path.read_bytes()


class FakeHwpxExporter:
    """테스트·시연용 가짜 내보내기. 항상 `b\"FAKE_HWPX\"`를 반환한다."""

    async def export_hwpx(self, _blocks: list[dict[str, object]]) -> bytes:
        return b"FAKE_HWPX"
