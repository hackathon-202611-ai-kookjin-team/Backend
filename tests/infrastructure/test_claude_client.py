"""Claude 호출 공용부: 동시 호출 제한(두 차선), 한도·과부하·시간 초과 재시도, 실패도 장부에."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient, is_retryable
from app.infrastructure.usage_ledger import InMemoryUsageLedger

REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


def status_error(status: int, **headers: str) -> anthropic.APIStatusError:
    cls = {429: anthropic.RateLimitError, 529: anthropic.OverloadedError}.get(
        status, anthropic.BadRequestError
    )
    return cls("x", response=httpx2.Response(status, request=REQUEST, headers=headers), body=None)


def ok_response() -> Any:
    return SimpleNamespace(
        model="claude-sonnet-5-5",
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text='{"a": 1}')],
        usage=SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            cache_creation_input_tokens=0,
            cache_read_input_tokens=0,
        ),
    )


class ScriptedAnthropic:
    """준비한 응답·예외를 차례로 낸다. 동시에 몇 개가 들어와 있었는지도 센다."""

    def __init__(self, *outcomes: Any, hold_sec: float = 0.0) -> None:
        self.outcomes = list(outcomes)
        self.hold_sec = hold_sec
        self.calls = 0
        self.in_flight = 0
        self.peak = 0
        self.options: list[dict[str, Any]] = []
        self.messages = self
        self.beta = SimpleNamespace(messages=self)

    def with_options(self, **options: Any) -> ScriptedAnthropic:
        self.options.append(options)
        return self

    async def create(self, **_: Any) -> Any:
        self.calls += 1
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(self.hold_sec)
            outcome = self.outcomes.pop(0) if self.outcomes else ok_response()
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        finally:
            self.in_flight -= 1


def make(
    sdk: ScriptedAnthropic, **kw: Any
) -> tuple[ClaudeJsonClient, InMemoryUsageLedger, list[float]]:
    ledger = InMemoryUsageLedger()
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    client = ClaudeJsonClient(sdk, ledger=ledger, sleep=sleep, **kw)  # type: ignore[arg-type]
    return client, ledger, slept


async def call(client: ClaudeJsonClient, purpose: str = "답변 평가", **kw: Any) -> dict[str, Any]:
    return await client.complete_json(
        model="claude-sonnet-5-5", system="s", user="u", schema={}, max_tokens=10,
        effort="low", purpose=purpose, **kw,
    )  # fmt: skip


def test_only_transient_failures_are_retryable() -> None:
    assert is_retryable(status_error(429)) and is_retryable(status_error(529))
    assert is_retryable(anthropic.APITimeoutError(REQUEST))
    assert is_retryable(anthropic.APIConnectionError(request=REQUEST))
    assert not is_retryable(status_error(400))


async def test_rate_limit_and_overload_are_retried_with_backoff_and_logged_in_the_ledger() -> None:
    sdk = ScriptedAnthropic(status_error(429), status_error(529), ok_response())
    client, ledger, slept = make(sdk)
    assert await call(client) == {"a": 1}
    assert sdk.calls == 3 and len(slept) == 2 and 1.5 <= slept[0] < slept[1] <= 5.0
    assert all(o == {"max_retries": 0} for o in sdk.options)  # SDK 자체 재시도는 끈다
    entries = ledger.entries()
    assert [(e.ok, e.error) for e in entries] == [
        (False, "RateLimitError"),
        (False, "OverloadedError"),
        (True, ""),
    ]
    assert (
        entries[0].input_tokens == 0 and entries[0].cost_usd == 0 and entries[2].input_tokens == 10
    )


async def test_retries_are_bounded_and_honor_retry_after() -> None:
    sdk = ScriptedAnthropic(*(status_error(429, **{"retry-after": "3"}) for _ in range(5)))
    client, ledger, slept = make(sdk)
    with pytest.raises(ClaudeCallError, match="RateLimitError"):
        await call(client)
    assert sdk.calls == 3 and slept == [3.0, 3.0]  # 세 번 보내고 그만둔다
    assert len(ledger.entries()) == 3 and not any(e.ok for e in ledger.entries())


async def test_timeouts_are_retried_but_bad_requests_are_not() -> None:
    sdk = ScriptedAnthropic(anthropic.APITimeoutError(REQUEST), ok_response())
    client, ledger, _ = make(sdk)
    assert await call(client, timeout_sec=60) == {"a": 1}
    assert ledger.entries()[0].error == "APITimeoutError" and sdk.options[0]["timeout"] == 60
    bad = ScriptedAnthropic(status_error(400), ok_response())
    client, ledger, slept = make(bad)
    with pytest.raises(ClaudeCallError):
        await call(client)
    assert bad.calls == 1 and slept == []


async def test_fast_calls_never_retry_so_a_waiting_student_is_not_kept_long() -> None:
    sdk = ScriptedAnthropic(anthropic.APITimeoutError(REQUEST), ok_response())
    client, ledger, slept = make(sdk)
    with pytest.raises(ClaudeCallError):
        await call(client, "꼬리질문", timeout_sec=6, fast=True)
    assert sdk.calls == 1 and slept == [] and ledger.entries()[0].error == "APITimeoutError"


async def test_concurrency_is_capped_per_lane_and_fast_calls_do_not_queue_behind_slow_ones() -> (
    None
):
    sdk = ScriptedAnthropic(hold_sec=0.02)
    client, ledger, _ = make(sdk, max_concurrency=2)
    await asyncio.gather(*(call(client) for _ in range(7)))
    assert sdk.peak == 2 and len(ledger.entries()) == 7
    # 느린 차선이 꽉 찬 동안에도 꼬리질문은 바로 나간다
    slow = ScriptedAnthropic(hold_sec=0.2)
    client, _, _ = make(slow, max_concurrency=1)
    blocked = [asyncio.create_task(call(client)) for _ in range(2)]
    await asyncio.sleep(0.01)
    started = asyncio.get_running_loop().time()
    await call(client, "꼬리질문", timeout_sec=6, fast=True)
    assert asyncio.get_running_loop().time() - started < 0.35 and slow.peak == 2
    await asyncio.gather(*blocked)


async def test_a_fast_call_gives_up_instead_of_queueing_past_its_timeout() -> None:
    sdk = ScriptedAnthropic(hold_sec=0.2)
    client, _, _ = make(sdk, max_concurrency=1)
    first = asyncio.create_task(call(client, "꼬리질문", timeout_sec=6, fast=True))
    await asyncio.sleep(0.01)
    with pytest.raises(ClaudeCallError, match="차례"):
        await call(client, "꼬리질문", timeout_sec=0.05, fast=True)
    assert await first == {"a": 1} and sdk.calls == 1
