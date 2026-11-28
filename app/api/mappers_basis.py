"""리포트 항목의 판단 근거: 도메인 `Basis` → 응답."""

from __future__ import annotations

from app.api import schemas_basis as b
from app.domain.assessment import QuestionAssessment
from app.domain.basis import build_basis
from app.domain.session import QuestionProgress


def basis_out(item: QuestionProgress, assessment: QuestionAssessment) -> b.BasisOut:
    basis = build_basis(item, assessment)
    return b.BasisOut(
        level=basis.level.value,
        level_sentence=basis.level_sentence,
        said=[
            b.BasisSaidOut(concept=x.concept, quote=x.quote, turn_id=x.turn_id) for x in basis.said
        ],
        missing=[
            b.BasisMissingOut(
                concept=x.concept, asked_quote=x.asked_quote, asked_turn_id=x.asked_turn_id
            )
            for x in basis.missing
        ],
        unasked=list(basis.unasked),
    )
