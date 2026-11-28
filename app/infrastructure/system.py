"""시스템 어댑터: 시계와 id 생성기."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class RandomIdGenerator:
    """URL에 넣기 좋은 짧은 무작위 id(예: "s_3fK9xQ2b")."""

    def __init__(self, prefix: str = "") -> None:
        self._prefix = prefix

    def new_id(self) -> str:
        return f"{self._prefix}{secrets.token_urlsafe(6).replace('-', 'x').replace('_', 'y')}"


class SecureTokenGenerator:
    """페어링·업로드 인증용 긴 토큰(192비트)."""

    def new_token(self) -> str:
        return secrets.token_urlsafe(24)
