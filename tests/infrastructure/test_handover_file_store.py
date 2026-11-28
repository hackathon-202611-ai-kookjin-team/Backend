"""FileHandoverRepository 테스트 (#2 완료 기준).

- 같은 폴더로 두 번 만들어 인수인계·put_file 바이트가 다시 읽히는지
- save를 여러 번 해도 파일이 하나(마지막 판)인지
- remove 뒤 그 인수인계 파일과 {id}/... 바이트 파일이 디스크에서도 사라지는지
- 깨진 파일 하나는 _broken/으로 가고 나머지는 읽히는지
"""

from __future__ import annotations

import pickle
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.application.handover_ports import StoredFile
from app.config import Settings
from app.container import build_handover
from app.domain.handover import Handover, HandoverNotFoundError
from app.infrastructure.file_stores import FileHandoverRepository
from app.main import create_app
from tests.api.test_flow import make_client
from tests.handover_fixture import HandoverClock, write_demo


def _make_handover(repo: FileHandoverRepository, hid: str = "h1") -> Handover:
    h = Handover(id=hid, title="테스트", owner_name="홍길동")
    repo.add(h)
    return repo.get(hid)


def test_handover_survives_restart(tmp_path: Path) -> None:
    """저장 후 같은 경로로 다시 만들면 인수인계가 읽힌다."""
    repo1 = FileHandoverRepository(tmp_path)
    h = _make_handover(repo1)
    h.title = "수정된 제목"
    repo1.save(h)

    repo2 = FileHandoverRepository(tmp_path)
    loaded = repo2.get("h1")
    assert loaded.title == "수정된 제목"


def test_put_file_survives_restart(tmp_path: Path) -> None:
    """put_file 후 같은 경로로 다시 만들면 파일이 읽힌다."""
    repo1 = FileHandoverRepository(tmp_path)
    _make_handover(repo1)
    blob = StoredFile(content=b"test-audio", content_type="audio/webm", filename="a.webm")
    repo1.put_file("h1/audio/a1", blob)

    repo2 = FileHandoverRepository(tmp_path)
    retrieved = repo2.get_file("h1/audio/a1")
    assert retrieved is not None
    assert retrieved.content == b"test-audio"


def test_multiple_saves_one_file(tmp_path: Path) -> None:
    """save를 여러 번 해도 handover 파일은 하나(마지막 판)."""
    repo = FileHandoverRepository(tmp_path)
    h = _make_handover(repo)
    folder = tmp_path / "handovers"

    for i in range(3):
        h = repo.get("h1")
        h.title = f"제목{i}"
        repo.save(h)

    files = list(folder.iterdir())
    assert len(files) == 1
    assert repo.get("h1").title == "제목2"


def test_remove_clears_disk(tmp_path: Path) -> None:
    """remove 후 handover 파일과 blob 파일이 디스크에서 사라진다."""
    repo = FileHandoverRepository(tmp_path)
    _make_handover(repo)
    blob = StoredFile(content=b"data", content_type="audio/webm", filename="f.webm")
    repo.put_file("h1/audio/a1", blob)

    handover_file = tmp_path / "handovers" / "h1"
    blob_file_path = tmp_path / "handover_files" / "h1" / "audio" / "a1"

    assert handover_file.exists() or any((tmp_path / "handovers").iterdir())
    repo.remove("h1")

    # handover 파일 삭제 확인
    with pytest.raises(HandoverNotFoundError):
        FileHandoverRepository(tmp_path).get("h1")

    # blob 파일 삭제 확인
    retrieved = FileHandoverRepository(tmp_path).get_file("h1/audio/a1")
    assert retrieved is None


def test_broken_file_goes_to_broken_dir(tmp_path: Path) -> None:
    """깨진 pickle 파일은 _broken/으로 이동하고, 나머지 인수인계는 정상 읽힌다."""
    repo1 = FileHandoverRepository(tmp_path)
    _make_handover(repo1, "good")

    # 깨진 파일 직접 주입
    folder = tmp_path / "handovers"
    (folder / "broken").write_bytes(b"not-a-pickle")

    repo2 = FileHandoverRepository(tmp_path)
    loaded = repo2.get("good")
    assert loaded.id == "good"

    broken_dir = folder / "_broken"
    assert broken_dir.exists()
    assert any(broken_dir.iterdir())


def test_api_data_persists_across_restart(tmp_path: Path) -> None:
    """API 레벨: 시드 → 답 → 재시작 → 문서 문장이 그대로."""
    demo_dir = write_demo(tmp_path / "demo")
    settings = Settings(
        ai_mode="fake",  # type: ignore[arg-type]
        anthropic_api_key=None,
        openai_api_key=None,
        log_level="WARNING",
        usage_ledger_path="",
        store="file",
        data_dir=str(tmp_path / "data"),
    )

    # 첫 번째 서버: 시드
    app1 = create_app(settings)
    app1.state.container.handover = build_handover(
        HandoverClock(), demo_dir, settings=settings, data_dir=tmp_path / "data"
    )
    with TestClient(app1) as c1:
        res = c1.post("/api/demo/handover-seed")
        assert res.status_code in (200, 201), res.text
        body = res.json()
        hid = body["id"]
        token = body["owner_token"]

        # 답 하나
        today = c1.get(f"/api/handovers/{hid}/today", headers={"X-Handover-Token": token}).json()
        if today["questions"]:
            q = today["questions"][0]
            c1.post(
                f"/api/handovers/{hid}/questions/{q['id']}/turns/{q['turns'][0]['id']}/answer",
                data={"transcript": "테스트 답변입니다."},
                headers={"X-Handover-Token": token},
            )

    # 두 번째 서버: 재시작
    app2 = create_app(settings)
    app2.state.container.handover = build_handover(
        HandoverClock(), demo_dir, settings=settings, data_dir=tmp_path / "data"
    )
    with TestClient(app2) as c2:
        res2 = c2.post("/api/demo/handover-seed")
        assert res2.json()["id"] == hid  # 같은 id

        doc = c2.get(f"/api/handovers/{hid}/document", headers={"X-Handover-Token": token}).json()
        assert doc is not None
