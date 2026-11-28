"""HTTP 공통 응답 스키마(pydantic). 넘겨줘 경로의 스키마는 `schemas_handover.py`에 있다."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class AiStatusOut(BaseModel):
    transcriber: Literal["live", "fake"] = Field(
        description="서버 음성 인식. fake면 녹음 답은 브라우저 받아쓰기(device_transcript)를 쓴다"
    )
    speech: Literal["live", "off"] = Field(
        default="off", description="질문 읽어 주기(음성 합성). off면 모든 speech_url이 null이다"
    )
    handover: Literal["live", "fake"] = Field(
        default="fake",
        description="넘겨줘 업무 뽑기·질문·꼬리질문·정리. live여도 실패·시간 초과면 그때만 대본 대역",
    )


class HealthOut(BaseModel):
    status: Literal["ok"] = "ok"
    ai: AiStatusOut
    warnings: list[str] = Field(
        default_factory=list, description="운영자가 알아야 할 설정 문제(없으면 빈 배열)"
    )
