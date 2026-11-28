"""`uv run python -m tools.usage_report [장부 경로]` — AI 사용량 장부 보기(`app.usage_report`와 같다)."""

from __future__ import annotations

import sys

from app.usage_report import main, report

__all__ = ["main", "report"]

if __name__ == "__main__":
    sys.exit(main(sys.argv))
