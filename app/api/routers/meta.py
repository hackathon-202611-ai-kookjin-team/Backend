"""상태 확인."""

from __future__ import annotations

from fastapi import APIRouter

from app.api import schemas as s
from app.api.deps import ContainerDep

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/health", response_model=s.HealthOut)
def health(container: ContainerDep) -> s.HealthOut:
    status = container.ai_status
    return s.HealthOut(
        ai=s.AiStatusOut(
            transcriber=status.transcriber,
            speech=status.speech,
            handover=status.handover,
        ),
        warnings=list(container.warnings),
    )
