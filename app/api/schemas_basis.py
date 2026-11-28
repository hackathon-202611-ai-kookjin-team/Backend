"""리포트 항목의 판단 근거(`basis`) 응답. 인용은 모두 원문 그대로, 찾지 못하면 null."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class BasisSaidOut(BaseModel):
    concept: str
    quote: str | None = Field(
        description="그 개념을 말한 학생의 문장(전사본 그대로). 못 찾으면 null"
    )
    turn_id: str | None = Field(description="그 문장이 나온 턴")


class BasisMissingOut(BaseModel):
    concept: str
    asked_quote: str | None = Field(
        description="그 내용을 물은 질문 구절(질문 문장 그대로). 예전 평가·규칙 기반·대본은 null"
    )
    asked_turn_id: str | None = Field(
        description="그 구절이 든 본 질문·꼬리질문의 턴. 끼어들기·수준 문장에만 있으면 null"
    )


class BasisOut(BaseModel):
    level: Literal["understood", "partial", "not_explained"] = Field(description="AI 제안 판정")
    level_sentence: str | None = Field(
        description="그 수준에 해당하는 교수의 수준 문장(질문이 든 기준 사본). 없거나 비면 null"
    )
    said: list[BasisSaidOut]
    missing: list[BasisMissingOut]
    unasked: list[str] = Field(description="concepts_unasked 그대로(참고일 뿐 흠이 아님)")
