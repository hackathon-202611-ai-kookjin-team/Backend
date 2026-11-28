"""사용량 장부: JSON Lines 파일(서버를 다시 켜도 남는다)과 메모리 대역."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path

from app.domain.usage import UsageEntry

logger = logging.getLogger(__name__)


def entry_to_json(entry: UsageEntry) -> str:
    return json.dumps(
        {
            "at": entry.at.isoformat(),
            "model": entry.model,
            "purpose": entry.purpose,
            "input_tokens": entry.input_tokens,
            "output_tokens": entry.output_tokens,
            "cache_creation_input_tokens": entry.cache_creation_input_tokens,
            "cache_read_input_tokens": entry.cache_read_input_tokens,
            "ok": entry.ok,
            "error": entry.error,
            "duration_ms": entry.duration_ms,
            "provider": entry.provider,
            "audio_seconds": entry.audio_seconds,
            "characters": entry.characters,
            "cost_usd": round(entry.cost_usd, 6),
        },
        ensure_ascii=False,
    )


def entry_from_json(line: str) -> UsageEntry:
    raw = json.loads(line)
    return UsageEntry(
        at=datetime.fromisoformat(str(raw["at"])),
        model=str(raw["model"]),
        purpose=str(raw.get("purpose", "")),
        input_tokens=int(raw.get("input_tokens", 0)),
        output_tokens=int(raw.get("output_tokens", 0)),
        cache_creation_input_tokens=int(raw.get("cache_creation_input_tokens", 0)),
        cache_read_input_tokens=int(raw.get("cache_read_input_tokens", 0)),
        ok=bool(raw.get("ok", True)),
        error=str(raw.get("error", "")),
        duration_ms=int(raw.get("duration_ms", 0)),
        provider=str(raw.get("provider", "anthropic")),
        audio_seconds=float(raw.get("audio_seconds", 0.0)),
        characters=int(raw.get("characters", 0)),
    )


class JsonlUsageLedger:
    """`UsageLedger` 구현. 한 줄에 호출 하나. 깨진 줄은 건너뛴다(로그만 남김)."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def record(self, entry: UsageEntry) -> None:
        line = entry_to_json(entry)
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError as exc:  # 장부를 못 써도 인터뷰는 계속돼야 한다
                logger.warning("사용량 장부 기록 실패: %s", exc)

    def entries(self) -> list[UsageEntry]:
        with self._lock:
            if not self._path.exists():
                return []
            lines = self._path.read_text(encoding="utf-8").splitlines()
        out: list[UsageEntry] = []
        for line in lines:
            if not line.strip():
                continue
            try:
                out.append(entry_from_json(line))
            except (ValueError, KeyError, TypeError):
                logger.warning("사용량 장부의 깨진 줄을 건너뜁니다")
        return out


class InMemoryUsageLedger:
    """테스트·장부 끔 설정용."""

    def __init__(self) -> None:
        self._entries: list[UsageEntry] = []

    def record(self, entry: UsageEntry) -> None:
        self._entries.append(entry)

    def entries(self) -> list[UsageEntry]:
        return list(self._entries)
