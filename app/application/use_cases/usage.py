"""사용량·추정 비용 조회."""

from __future__ import annotations

from app.application.ports import UsageLedger
from app.domain.usage import UsageSummary


class GetUsage:
    def __init__(self, ledger: UsageLedger, *, credit_start_usd: float) -> None:
        self._ledger = ledger
        self._credit_start = credit_start_usd

    def execute(self) -> UsageSummary:
        return UsageSummary.of(self._ledger.entries(), self._credit_start)
