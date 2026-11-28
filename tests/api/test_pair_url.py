"""측면 휴대폰 QR 주소: 설정 > 페어링을 요청한 PC 화면의 주소(Origin) > 기본값."""

from __future__ import annotations

import pytest

from app.api.routers.exam import FALLBACK_PAIR_URL_BASE, pair_url_base, trusted_origin
from tests.api.test_flow import make_client, start

LOCAL = ["http://localhost:5173", "http://127.0.0.1:5173"]
TAILNET = "https://ckg2427-550xed.tail6f4863.ts.net"


@pytest.mark.parametrize(
    ("origin", "expected"),
    [
        (TAILNET, TAILNET),  # 팀 tailnet의 https 주소
        (f"{TAILNET}/", TAILNET),
        ("https://pc.tail6f4863.ts.net:8443", "https://pc.tail6f4863.ts.net:8443"),
        ("http://localhost:5173", "http://localhost:5173"),  # 같은 컴퓨터
        ("http://127.0.0.1:4173", "http://127.0.0.1:4173"),
        # CORS에 없는 사설 주소: 휴대폰 카메라가 http에선 안 켜짐
        ("http://192.168.0.10:5173", None),
        ("http://pc.tail6f4863.ts.net", None),  # ts.net이라도 https가 아니면 카메라가 안 켜짐
        ("https://evil.example", None),
        ("https://ts.net.evil.example", None),
        ("https://user@pc.tail6f4863.ts.net", None),  # 계정이 붙은 값
        (f"{TAILNET}/pair", None),  # Origin에는 경로가 없다
        ("null", None),  # 파일·샌드박스에서 온 요청
        ("", None),
        (None, None),
    ],
)
def test_trusted_origin(origin: str | None, expected: str | None) -> None:
    assert trusted_origin(origin, LOCAL) == expected


def test_cors_origin_is_trusted() -> None:
    assert trusted_origin("http://192.168.0.10:5173", [*LOCAL, "http://192.168.0.10:5173/"]) == (
        "http://192.168.0.10:5173"
    )


def test_pair_url_base_order() -> None:
    assert (
        pair_url_base("https://demo.example/pair/", TAILNET, LOCAL) == "https://demo.example/pair"
    )
    assert pair_url_base(None, TAILNET, LOCAL) == f"{TAILNET}/pair"
    assert pair_url_base(None, "https://evil.example", LOCAL) == FALLBACK_PAIR_URL_BASE
    assert pair_url_base(None, None, LOCAL) == FALLBACK_PAIR_URL_BASE


def test_pairing_qr_follows_the_screen_that_asked() -> None:
    """설정을 비운 공유 백엔드: PC마다 자기 화면 주소로 QR이 나온다."""
    with make_client() as client:
        sid = start(client, mode="demo", exam_mode="pc_side_camera")["id"]
        mine = client.post(f"/api/sessions/{sid}/pairing", headers={"Origin": TAILNET}).json()
        assert mine["pair_url"] == f"{TAILNET}/pair/{mine['pair_token']}"
        other = "https://teammate-mac.tail6f4863.ts.net"
        theirs = client.post(f"/api/sessions/{sid}/pairing", headers={"Origin": other}).json()
        assert theirs["pair_url"] == f"{other}/pair/{theirs['pair_token']}"
        plain = client.post(f"/api/sessions/{sid}/pairing").json()
        assert plain["pair_url"] == f"{FALLBACK_PAIR_URL_BASE}/{plain['pair_token']}"
        # QR로 연 휴대폰은 그대로 교환할 수 있다(주소만 달라졌을 뿐 토큰은 같다)
        assert client.post(f"/api/pair/{mine['pair_token']}").status_code == 200


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_setting_means_auto(value: str) -> None:
    with make_client(pair_url_base=value) as client:
        assert client.app.state.container.settings.pair_url_base is None  # type: ignore[attr-defined]


def test_configured_base_wins_over_screen() -> None:
    with make_client(pair_url_base="https://demo.example/pair") as client:
        sid = start(client, mode="demo", exam_mode="pc_side_camera")["id"]
        body = client.post(f"/api/sessions/{sid}/pairing", headers={"Origin": TAILNET}).json()
        assert body["pair_url"] == f"https://demo.example/pair/{body['pair_token']}"
