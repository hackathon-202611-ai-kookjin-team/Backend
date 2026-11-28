"""넘겨줘 내용 없는 답 판별: "없어요"류(`is_none_answer`), 맺기만 하는 답(`is_closing_answer`),
정리할 내용이 있어 보이는 답(`looks_substantive`)."""

from __future__ import annotations

import pytest

from app.domain.handover import is_closing_answer, is_none_answer, looks_substantive

SUBSTANTIVE_NEGATIVES = [
    "예외는 없어요. 다만 도로 점용이면 건설과로 넘겨요.",
    "없어요. 그런데 작년에는 3건 있었어요.",
    "그때그때 달라요. 급한 민원이면 먼저 처리해요.",
    "네, 건축과로 보내요.",
    "그 정도예요. 나머지는 김 주무관이 알아요.",
    "잘 모르겠어요, 건설과에 물어보세요.",
]


@pytest.mark.parametrize(
    "text",
    [
        "없어요",
        "아니요, 없어요.",
        "딱히 정해진 건 없어요",
        "따로 정해진 건 없어요.",
        "특별히 없어요",
        "그런 건 없었어요",
        "따로 없어요",
        "더는 없어요",
        "더 없어요!",
        "기억나는 건 없어요",
        "그런 일은 없었습니다.",
        "딱히 없습니다",
    ],
)
def test_none_answers(text: str) -> None:
    assert is_none_answer(text)


@pytest.mark.parametrize(
    "text",
    [*SUBSTANTIVE_NEGATIVES, "보통은 없어요", "건축과는 없어요", "네 그게 다예요", "그 정도예요"],
)
def test_not_none_answers(text: str) -> None:
    assert not is_none_answer(text)


@pytest.mark.parametrize(
    "text",
    [
        "네 그게 다예요.",
        "그게 다예요",
        "그게 전부예요",
        "그 정도예요.",
        "그 정도입니다",
        "네",
        "네, 네.",
        "네 맞아요",
        "이상이에요",
        "잘 모르겠어요",
        "기억이 잘 안 나요",
        "그건 그때그때 달라요.",
        "상황마다 달라요",
        "케이스 바이 케이스예요",
    ],
)
def test_closing_answers(text: str) -> None:
    assert is_closing_answer(text)


@pytest.mark.parametrize(
    "text",
    [*SUBSTANTIVE_NEGATIVES, "", "  ", "없어요", "보통은 건축과로 보내요", "그 정도예요 3건"],
)
def test_not_closing_answers(text: str) -> None:
    assert not is_closing_answer(text)


@pytest.mark.parametrize(
    "text",
    [
        "작년엔 12건이었어요",
        "건설과로 넘겨요",
        "도로관리팀이 해요",
        "김 주무관한테 물어봐요",
        "팀장님께 먼저 보고해요",
        "민원인이 서류를 늦게 내면 접수는 일단 받아 두고 보완 요청을 먼저 보낸 다음에 처리 기한을 다시 잡아서 알려 드려요",
    ],
)
def test_substantive_answers(text: str) -> None:
    assert looks_substantive(text)


@pytest.mark.parametrize(
    "text", ["그 정도예요", "그건 그때그때 달라요", "딱히 정해진 건 없어요", "네 맞아요"]
)
def test_not_substantive_answers(text: str) -> None:
    assert not looks_substantive(text)
