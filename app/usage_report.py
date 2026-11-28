"""AI 사용량 장부를 터미널에서 본다(사용량은 API로 내보내지 않는다).

    uv run python -m app.usage_report            # 설정(NEOMGYEOJWO_USAGE_LEDGER_PATH)의 장부
    uv run python -m app.usage_report 경로.jsonl   # 다른 장부 파일
    docker compose exec backend uv run --no-sync python -m app.usage_report   # 도커(이미지에 app만 들어 있다)

`python -m tools.usage_report`도 같은 일을 한다(저장소에서 돌릴 때).
금액은 추정치다(이 서버가 장부에 적은 호출만). 실제 잔액은 각 콘솔(Billing)에서 확인한다.
"""

from __future__ import annotations

import sys
from pathlib import Path

from app.config import get_settings
from app.domain.usage import PurposeTotal, UsageSummary
from app.infrastructure.usage_ledger import JsonlUsageLedger


def _row(total: PurposeTotal) -> str:
    extra = f"  소리 {total.audio_seconds:,.0f}초" if total.audio_seconds else ""
    failed = f"  실패 {total.failed_calls}" if total.failed_calls else ""
    return (
        f"  {total.purpose:<22} {total.calls:>5}회  ${total.cost_usd:>9.4f}"
        f"  입력 {total.input_tokens:>9,}  출력 {total.output_tokens:>8,}{extra}{failed}"
    )


def report(path: Path, credit_start_usd: float) -> str:
    summary = UsageSummary.of(JsonlUsageLedger(path).entries(), credit_start_usd)
    lines = [f"장부: {path}"]
    if summary.first_at and summary.last_at:
        lines.append(
            f"기간: {summary.first_at:%Y-%m-%d %H:%M} ~ {summary.last_at:%Y-%m-%d %H:%M} (UTC)"
        )
    lines.append(
        f"Anthropic: {summary.calls}회(실패 {summary.totals.failed_calls})  "
        f"추정 ${summary.estimated_spend_usd:.4f}  "
        f"남은 금액(시작 ${summary.credit_start_usd:.0f} 기준) ${summary.estimated_remaining_usd:.4f}"
    )
    lines += [_row(t) for t in summary.by_purpose]
    lines.append("  모델별")
    lines += [_row(t) for t in summary.by_model]
    speech = summary.speech_totals
    lines.append(
        f"OpenAI 음성: {speech.calls}회(실패 {speech.failed_calls})  "
        f"추정 ${speech.cost_usd:.4f}  소리 {speech.audio_seconds:,.0f}초"
    )
    lines += [_row(t) for t in summary.speech_by_purpose]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    settings = get_settings()
    path = Path(argv[1]) if len(argv) > 1 else Path(settings.usage_ledger_path or "")
    if not path.name or not path.exists():
        print(f"장부 파일이 없어요: {path or '(NEOMGYEOJWO_USAGE_LEDGER_PATH가 비어 있음)'}")
        return 1
    print(report(path, settings.credit_start_usd))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
