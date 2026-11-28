"""개인정보 가림 단위 테스트 (SPEC 6-4). 네트워크 없음."""

from __future__ import annotations

import pytest

from app.domain.privacy import mask_text

# ── 가려야 하는 것 ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "민원인이 010-1234-5678로 연락 달래요",
        "010 1234 5678로 보내 주세요",
        "번호는 02-345-6789입니다",
    ],
)
def test_phone_is_masked(text: str) -> None:
    r = mask_text(text)
    assert r.masked
    assert "010-1234-5678" not in r.text
    assert "02-345-6789" not in r.text


def test_email_is_masked() -> None:
    r = mask_text("연락처는 hong@example.com 입니다")
    assert r.masked
    assert "@" not in r.text


def test_rrn_is_masked() -> None:
    r = mask_text("주민번호 900101-1234567 확인")
    assert r.masked
    assert "900101" not in r.text


def test_long_number_is_masked() -> None:
    r = mask_text("계좌는 123456789012 입니다")
    assert r.masked


# ── 직함 붙은 이름 → 가리지 않고 pii_check ──────────────────────


def test_titled_name_not_masked_but_pii_check() -> None:
    r = mask_text("도로관리팀 박지훈 주무관한테 물어봐요")
    assert not r.masked
    assert r.pii_check
    assert "박지훈" in r.text


def test_titled_name_with_phone_both_flags() -> None:
    r = mask_text("박지훈 주무관 번호는 010-1234-5678입니다")
    assert r.masked
    assert r.pii_check
    assert "박지훈" in r.text
    assert "010-1234-5678" not in r.text


# ── 가리면 안 되는 것 ───────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        "제9조에 따라 처리합니다",
        "14일 이내에 답변 드립니다",
        "2026. 1. 2. 기준",
        "예산은 300만원입니다",
        "3층 302호에서 접수",
        "1월 15일까지 제출",
    ],
)
def test_dates_amounts_articles_not_masked(text: str) -> None:
    r = mask_text(text)
    assert not r.masked, f"잘못 가림: {text!r} → {r.text!r}"
    assert not r.pii_check


# ── 시연 데이터에 가림 없음 ──────────────────────────────────────


def test_demo_data_not_masked() -> None:
    """시연 시나리오 샘플 문장들에서 가림이 0이어야 한다."""
    demo_sentences = [
        "위반건축물 처리 절차는 현장 조사 후 시정 명령을 발부합니다",
        "건축물대장에 위반건축물 표시를 등재합니다",
        "이행강제금은 연 2회 부과할 수 있습니다",
        "자진 철거 시 이행강제금 감경 적용이 가능합니다",
        "이의신청은 처분 통보 후 90일 이내 가능합니다",
    ]
    for sentence in demo_sentences:
        r = mask_text(sentence)
        assert not r.masked, f"시연 문장이 잘못 가려짐: {sentence!r} → {r.text!r}"
        assert not r.pii_check


# ── 빈 문자열 ───────────────────────────────────────────────────


def test_empty_text() -> None:
    r = mask_text("")
    assert r.text == ""
    assert not r.masked
    assert not r.pii_check


# ── 같은 번호 → 같은 자리표시 ───────────────────────────────────


def test_same_number_same_placeholder() -> None:
    r = mask_text("010-1234-5678 그리고 010-1234-5678")
    # 원본 번호가 남아 있으면 안 된다
    assert "010-1234-5678" not in r.text
    assert r.masked
    # 두 번 등장한 같은 번호는 같은 자리표시로 치환되므로 결과가 동일하다
    parts = r.text.split()
    masked_parts = [p for p in parts if "****" in p]
    assert len(masked_parts) == 2
    assert masked_parts[0] == masked_parts[1]
