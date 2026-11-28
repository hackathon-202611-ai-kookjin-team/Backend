"""Claude 호출 공용부: 구조화 출력(JSON 스키마)으로 요청하고 dict로 돌려준다."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Literal, cast

import anthropic
from anthropic.types import Message, MessageParam, OutputConfigParam
from anthropic.types.beta import BetaMessage, BetaMessageParam, BetaOutputConfigParam

from app.application.ports import UsageLedger
from app.domain.usage import UsageEntry

logger = logging.getLogger(__name__)

Effort = Literal["low", "medium", "high", "xhigh", "max"]
UserContent = str | list[dict[str, Any]]
"""사용자 메시지: 글 하나, 또는 내용 블록 목록(예: 쪽 그림 `{"type": "image", ...}` + 글)."""


def image_block(png: bytes) -> dict[str, Any]:
    """PNG 바이트 → base64 이미지 내용 블록."""
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/png",
            "data": base64.standard_b64encode(png).decode("ascii"),
        },
    }


SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# 서버 측 거절 폴백을 지원하지 않는 모델(Haiku 계열)은 일반 엔드포인트로 보낸다.
_NO_SERVER_FALLBACK_PREFIXES = ("claude-haiku",)


class ClaudeCallError(Exception):
    """Claude 호출이 실패했거나(네트워크·API 오류), 쓸 수 있는 JSON을 주지 않았다."""


RETRY_DELAYS_SEC = (1.5, 4.0)  # 재시도 사이 기다림 — 한 호출은 많아야 3번 시도한다
RETRY_AFTER_CAP_SEC = 20.0
DEFAULT_MAX_CONCURRENCY = 8


def is_retryable(exc: anthropic.APIError) -> bool:
    """잠깐 뒤 다시 하면 될 가능성이 있는 실패: 한도(429)·과부하(529)·서버 오류·시간 초과·연결 끊김."""
    if isinstance(exc, anthropic.APITimeoutError | anthropic.APIConnectionError):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and (status in (408, 409, 429) or status >= 500)


def _retry_after(exc: anthropic.APIError) -> float | None:
    response = getattr(exc, "response", None)
    raw = response.headers.get("retry-after") if response is not None else None
    try:
        return min(float(raw), RETRY_AFTER_CAP_SEC) if raw else None
    except (TypeError, ValueError):
        return None


class ClaudeJsonClient:
    """모든 Claude 호출이 지나는 한 곳: 동시 호출 수 제한, 재시도, 사용량 기록.

    - 동시 호출: 반 전체가 같이 끝내면 평가 호출이 한꺼번에 쏟아진다. 차선마다 `max_concurrency`개까지만
      동시에 보내고 나머지는 줄을 세운다. 차선은 둘이다 — 오래 걸리는 일(질문 생성·검증·평가)과
      학생이 기다리는 빠른 일(`fast=True`: 꼬리질문). 꼬리질문이 60초짜리 생성 뒤에 줄 서지 않게 한다.
    - 재시도: 한도·과부하·시간 초과는 조금 기다렸다 다시 보낸다(최대 3번, SDK 자체 재시도는 끈다).
      `fast=True`는 재시도하지 않고, 줄 서는 시간도 `timeout_sec`를 넘지 않는다.
    - 실패·시간 초과도 장부에 남긴다(`ok=False`, `error`).
    """

    def __init__(
        self,
        client: anthropic.AsyncAnthropic,
        *,
        server_fallback: bool = True,
        ledger: UsageLedger | None = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        retry_delays_sec: tuple[float, ...] = RETRY_DELAYS_SEC,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._server_fallback = server_fallback
        self._ledger = ledger
        self._slow_lane = asyncio.Semaphore(max(1, max_concurrency))
        self._fast_lane = asyncio.Semaphore(max(1, max_concurrency))
        self._retry_delays = retry_delays_sec
        self._sleep = sleep

    def _record(
        self, response: Message | BetaMessage, model: str, purpose: str, duration_ms: int
    ) -> None:
        """응답의 `usage`를 장부에 적는다(거절·잘림도 비용이 드므로 적는다)."""
        if self._ledger is None:
            return
        usage = response.usage
        self._ledger.record(
            UsageEntry(
                at=datetime.now(UTC),
                model=str(getattr(response, "model", "") or model),
                purpose=purpose,
                input_tokens=int(usage.input_tokens or 0),
                output_tokens=int(usage.output_tokens or 0),
                cache_creation_input_tokens=int(usage.cache_creation_input_tokens or 0),
                cache_read_input_tokens=int(usage.cache_read_input_tokens or 0),
                ok=response.stop_reason not in ("refusal", "max_tokens"),
                error=str(response.stop_reason)
                if response.stop_reason in ("refusal", "max_tokens")
                else "",
                duration_ms=duration_ms,
            )
        )

    def _record_failure(self, model: str, purpose: str, error: str, duration_ms: int) -> None:
        """응답이 없던 호출(한도·과부하·시간 초과·연결 끊김). 토큰은 알 수 없어 0으로 적는다."""
        if self._ledger is None:
            return
        self._ledger.record(
            UsageEntry(
                at=datetime.now(UTC),
                model=model,
                purpose=purpose,
                input_tokens=0,
                output_tokens=0,
                ok=False,
                error=error,
                duration_ms=duration_ms,
            )
        )

    async def _create(
        self,
        client: anthropic.AsyncAnthropic,
        *,
        model: str,
        system: str,
        user: UserContent,
        schema: dict[str, Any],
        max_tokens: int,
        effort: Effort,
    ) -> Message | BetaMessage:
        if self._server_fallback and not model.startswith(_NO_SERVER_FALLBACK_PREFIXES):
            # 안전 분류기가 거절하면 같은 호출 안에서 서버가 대체 모델로 다시 시도한다.
            beta_messages = cast(list[BetaMessageParam], [{"role": "user", "content": user}])
            beta_config: BetaOutputConfigParam = {
                "effort": effort,
                "format": {"type": "json_schema", "schema": schema},
            }
            return await client.beta.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=beta_messages,
                output_config=beta_config,
                betas=[SERVER_FALLBACK_BETA],
                fallbacks="default",
            )
        messages = cast(list[MessageParam], [{"role": "user", "content": user}])
        config: OutputConfigParam = {
            "effort": effort,
            "format": {"type": "json_schema", "schema": schema},
        }
        return await client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            output_config=config,
        )

    async def _enter(self, lane: asyncio.Semaphore, wait_sec: float | None, purpose: str) -> None:
        try:
            await asyncio.wait_for(lane.acquire(), timeout=wait_sec)
        except TimeoutError as exc:
            raise ClaudeCallError(f"{purpose}: 동시 호출이 많아 차례가 오지 않았습니다") from exc

    async def complete_json(
        self,
        *,
        model: str,
        system: str,
        user: UserContent,
        schema: dict[str, Any],
        max_tokens: int,
        effort: Effort,
        timeout_sec: float | None = None,
        purpose: str = "",
        fast: bool = False,
    ) -> dict[str, Any]:
        options: dict[str, Any] = {"max_retries": 0}  # 재시도는 여기서 한다(차선을 비워 주려고)
        if timeout_sec:
            options["timeout"] = timeout_sec
        client = self._client.with_options(**options)
        lane = self._fast_lane if fast else self._slow_lane
        attempts = 1 if fast else len(self._retry_delays) + 1
        response: Message | BetaMessage | None = None
        for attempt in range(attempts):
            started = time.perf_counter()
            await self._enter(lane, timeout_sec if fast else None, purpose)
            try:
                response = await self._create(
                    client,
                    model=model,
                    system=system,
                    user=user,
                    schema=schema,
                    max_tokens=max_tokens,
                    effort=effort,
                )
                break
            except anthropic.APIError as exc:
                name = exc.__class__.__name__
                elapsed = round((time.perf_counter() - started) * 1000)
                self._record_failure(model, purpose, name, elapsed)
                if attempt + 1 >= attempts or not is_retryable(exc):
                    raise ClaudeCallError(f"{purpose} 호출 실패: {name}") from exc
                delay = _retry_after(exc) or self._retry_delays[attempt] * (1 + random.random() / 4)
                logger.warning(
                    "Claude %s %s → %.1f초 뒤 다시 시도(%d/%d)",
                    purpose,
                    name,
                    delay,
                    attempt + 2,
                    attempts,
                )
            finally:
                lane.release()
                logger.info(
                    "Claude %s model=%s %.0fms",
                    purpose,
                    model,
                    (time.perf_counter() - started) * 1000,
                )
            await self._sleep(delay)
        assert response is not None
        duration_ms = round((time.perf_counter() - started) * 1000)

        self._record(response, model, purpose, duration_ms)
        if response.stop_reason == "refusal":
            raise ClaudeCallError(f"{purpose}: 모델이 요청을 거절했습니다")
        if response.stop_reason == "max_tokens":
            raise ClaudeCallError(f"{purpose}: 출력이 max_tokens에서 잘렸습니다")
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None:
            raise ClaudeCallError(f"{purpose}: 텍스트 응답이 없습니다")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ClaudeCallError(f"{purpose}: JSON이 아닌 응답") from exc
        if not isinstance(data, dict):
            raise ClaudeCallError(f"{purpose}: 객체가 아닌 JSON")
        return data
