"""실제 node HWPX 엔진 통합 테스트.

엔진 파일(build.mjs)이 없으면 건너뛴다. 엔진이 있을 때만 실제 node를 실행한다.
"""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app.domain.handover import (
    Handover,
    HandoverSentence,
    HandoverTask,
    Section,
    handover_to_blocks,
)
from app.infrastructure.ai.hwpx_exporter import NodeHwpxExporter

_ENGINE_DIR = Path("tools/hwpx_engine")


@pytest.mark.skipif(
    not (_ENGINE_DIR / "build.mjs").exists(),
    reason="node engine not present (tools/hwpx_engine/build.mjs 없음)",
)
@pytest.mark.asyncio
async def test_node_engine_produces_valid_hwpx() -> None:
    """node build.mjs를 실제로 실행해 HWPX zip 안에 section0.xml과 업무 이름이 있는지 확인한다."""
    h = Handover(
        id="h1",
        title="엔진 통합 테스트",
        owner_name="홍길동",
        departure_date=date(2026, 12, 31),
        created_at=datetime(2026, 12, 3, 1, 0, tzinfo=UTC),
        owner_token="owner",
        successor_token="succ",
    )
    t1 = HandoverTask(id="t1", name="테스트 업무", order=1)
    h.tasks.append(t1)
    s1 = HandoverSentence(id="s1", task_id="t1", section=Section.PROCEDURE, text="절차 문장입니다.")
    h.sentences.append(s1)

    today = date(2026, 12, 3)
    blocks = handover_to_blocks(h, today)

    exporter = NodeHwpxExporter(engine_dir=_ENGINE_DIR)
    result = await exporter.export_hwpx(blocks)

    # zip 파일인지 확인
    assert result[:2] == b"PK", "HWPX는 zip 형식이어야 합니다"

    # Contents/section0.xml이 있는지 확인
    with zipfile.ZipFile(io.BytesIO(result)) as zf:
        names = zf.namelist()
        assert any("section0" in n for n in names), f"section0.xml 없음: {names}"
        # 업무 이름이 본문 어딘가에 있는지 확인
        content_xml = next((n for n in names if "section0" in n), None)
        if content_xml:
            xml_text = zf.read(content_xml).decode("utf-8", errors="replace")
            assert "테스트 업무" in xml_text, "업무 이름이 XML에 없습니다"
            assert "홍길동" in xml_text, "전임자 이름이 XML에 없습니다"
            assert "발령일" in xml_text, "발령일이 XML에 없습니다"
            assert "업무" in xml_text, "표 머리 '업무'가 XML에 없습니다"
            assert "협의할 사람" in xml_text, "칸 이름 '협의할 사람'이 XML에 없습니다"
            for expected in (
                "인계자",
                "인수자",
                "업무 현황",
                "업무별 인수인계 사항",
                "절차 문장입니다.",
                "(아직 답 없음)",
                "초안 — 전임자 승인 전",
                "위와 같이 인계인수합니다",
                "서명(인)",
            ):
                assert expected in xml_text, f"'{expected}'가 XML에 없습니다"
