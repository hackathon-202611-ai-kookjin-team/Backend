"""리포트 항목의 판단 근거(basis, #27): 시연(대본) 리포트에도 나오고, 인용은 전사본 그대로다."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.api.test_flow import make_client


@pytest.fixture
def client() -> Iterator[TestClient]:
    with make_client() as c:
        yield c


def test_seeded_reports_carry_basis_with_verbatim_quotes(client: TestClient) -> None:
    body = client.post("/api/demo/seed").json()
    completed = [s for s in body["sessions"] if s["status"] == "completed"]
    assert completed
    quoted = 0
    for row in completed:
        report = client.get(f"/api/sessions/{row['id']}/report").json()
        transcripts = [
            a["transcript"]
            for item in report["items"]
            for t in item["turns"]
            for a in t["attempts"]
        ]
        for item in report["items"]:
            basis = item["basis"]
            assert set(basis) == {"level", "level_sentence", "said", "missing", "unasked"}
            assert basis["level"] == item["verdict"]
            assert [x["concept"] for x in basis["said"]] == item["concepts_explained"]
            assert [x["concept"] for x in basis["missing"]] == item["concepts_missing"]
            assert basis["unasked"] == item["concepts_unasked"]
            levels = (item["criterion"] or {}).get("levels") or {}
            assert basis["level_sentence"] == (levels.get(item["verdict"]) or None)
            turn_ids = {t["id"] for t in item["turns"]}
            for said in basis["said"]:
                if said["quote"] is None:
                    assert said["turn_id"] is None
                    continue
                quoted += 1
                assert any(said["quote"] in text for text in transcripts)  # 글자 그대로
                assert said["turn_id"] in turn_ids
                turn = next(t for t in item["turns"] if t["id"] == said["turn_id"])
                counted = next(a for a in turn["attempts"] if a["is_counted"])
                assert said["quote"] in counted["transcript"]
            for missing in basis["missing"]:  # 대본 평가는 물은 구절을 남기지 않는다
                assert (missing["asked_quote"], missing["asked_turn_id"]) == (None, None)
    assert quoted > 0
