"""생성기가 내놓은 질문 초안을 교수의 루브릭 기준·출제 틀에 맞춘다.

- 기준마다 질문 하나(위치 기준 `goal_index`로 짝을 짓고, 모자라면 남은 초안 중 focus가 맞는 것 —
  이때는 "기준과 맞지 않을 수 있음" 표시를 붙인다)
- 출제 틀의 `lens`가 있으면 그 각도, `fixed_question`이 있으면 그 문장 그대로
- 검수 표시(`flags`): 생성기 자기 점검 + 규칙 검사(focus·avoid·고정 질문)
- 근거 확인(`ground_draft`): 어떤 생성기(Claude·규칙·대본)가 만들었든 결정적 검사를 늘 돌린다 —
  확인된 인용만 `evidence`에 남기고, 없는 사실·탭 정답 불일치는 "근거 확인 필요",
  지엽적 유형은 "지엽적일 수 있음" 표시를 붙인다(조용히 통과시키지 않는다).
- 바로 응시(`unflagged_draft`): 교수가 미리 보지 않는 응시에는 "근거 확인 필요" 질문을 내보내지 않고
  같은 곳의 인용 없는 문장으로 바꾼다. 검수 후 응시·미리 보기는 표시를 단 채 교수에게 보인다.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from app.application.ports import PlainQuestionWriter
from app.domain.grounding import GROUNDING_FLAG, check_question, check_tap, tap_target_text
from app.domain.question import QuestionDraft
from app.domain.question_quality import TRIVIA_FLAG, unmandated_trivia
from app.domain.rubric import ALIGNMENT_FLAG, Criterion, focus_matches, review_flags
from app.domain.submission import Submission

logger = logging.getLogger(__name__)


def grounding_flags(
    submission: Submission, draft: QuestionDraft, criterion: Criterion | None = None
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(확인된 인용, 붙일 표시). 교수의 기준이 시킨 유형은 지엽적이라고 표시하지 않는다."""
    result = check_question(submission, draft.anchor, draft.prompt, draft.evidence)
    tap_problems = check_tap(
        tap_target_text(submission, draft.anchor, draft.tap_task), draft.tap_task.prompt
    )
    flags: list[str] = []
    if result.hard or tap_problems or not result.evidence:
        flags.append(GROUNDING_FLAG)
        logger.info("근거 확인 필요: %s", [*result.problems, *tap_problems])
    if unmandated_trivia(draft.prompt, criterion.mandate if criterion else ""):
        flags.append(TRIVIA_FLAG)
    return result.evidence, tuple(flags)


def ground_draft(
    submission: Submission, draft: QuestionDraft, criterion: Criterion | None = None
) -> QuestionDraft:
    """결정적 근거 검사를 돌려 `evidence`를 확인된 인용으로 바꾸고 표시를 더한다."""
    evidence, flags = grounding_flags(submission, draft, criterion)
    return replace(draft, evidence=evidence, flags=tuple(dict.fromkeys((*draft.flags, *flags))))


def unflagged_draft(
    submission: Submission,
    draft: QuestionDraft,
    criterion: Criterion | None,
    writer: PlainQuestionWriter,
) -> QuestionDraft:
    """교수가 미리 보지 않는 응시(바로 응시)에 내보낼 질문: "근거 확인 필요"가 붙은 질문은 쓰지 않는다.

    `draft`는 `ground_draft`를 거친 것. 표시가 없으면 그대로, 있으면 같은 곳·같은 각도의 인용 없는
    문장으로 바꾼다(검수 표시는 새 문장으로 다시 계산). 교수가 정한 고정 질문은 문장을 바꾸지 않고
    근거 인용·탭 과제만 안전한 것으로 바꾼다 — 그 문장 자체가 걸리면 표시는 남는다.
    """
    if GROUNDING_FLAG not in draft.flags:
        return draft
    plain = writer.plain(submission, draft)
    fixed = criterion.blueprint.fixed_question if criterion else None
    if fixed:
        plain = replace(plain, prompt=fixed)
    plain = replace(plain, flags=review_flags(plain.prompt, plain.anchor, criterion))
    safe = ground_draft(submission, plain, criterion)
    logger.warning(
        "근거 확인 필요 질문을 내보내지 않고 인용 없는 문장으로 바꿈: %r → %r%s",
        draft.prompt,
        safe.prompt,
        " (표시가 남음)" if GROUNDING_FLAG in safe.flags else "",
    )
    return safe


def apply_blueprint(draft: QuestionDraft, criterion: Criterion) -> QuestionDraft:
    blueprint = criterion.blueprint
    prompt = blueprint.fixed_question or draft.prompt
    flags = tuple(dict.fromkeys((*draft.flags, *review_flags(prompt, draft.anchor, criterion))))
    return replace(
        draft,
        prompt=prompt,
        lens=blueprint.lens or draft.lens,
        goal_index=criterion.index,
        flags=flags,
    )


def fit_to_criteria(
    drafts: list[QuestionDraft], criteria: tuple[Criterion, ...]
) -> list[tuple[QuestionDraft, Criterion]]:
    """기준 순서대로 (초안, 기준) 짝. 초안이 모자라면 짝지은 데까지만 돌려준다."""
    remaining = list(drafts)
    chosen: dict[int, QuestionDraft] = {}
    for position in range(len(criteria)):
        match = next((d for d in remaining if d.goal_index == position), None)
        if match is not None:
            chosen[position] = match
            remaining.remove(match)
    for position, criterion in enumerate(criteria):
        if position in chosen or not remaining:
            continue
        # 이 기준을 겨냥해 만든 초안이 없다: 남은 초안 가운데 focus가 맞는 것, 없으면 아무거나 쓴다.
        focus = criterion.blueprint.focus
        match = next((d for d in remaining if focus_matches(focus, d.anchor)), None)
        borrowed = match is None or match.goal_index is not None
        match = match or remaining[0]
        remaining.remove(match)
        if borrowed:
            # 다른 기준용으로 만든 질문이거나 focus도 맞지 않는다. 조용히 넘기지 않고 표시한다.
            logger.info(
                "기준 %d(%s)용 질문이 없어 다른 초안(goal_index=%s)을 씀: %s",
                position,
                criterion.title,
                match.goal_index,
                match.prompt,
            )
            match = replace(match, flags=tuple(dict.fromkeys((*match.flags, ALIGNMENT_FLAG))))
        chosen[position] = match
    fitted: list[tuple[QuestionDraft, Criterion]] = []
    for position, criterion in enumerate(criteria):
        if position not in chosen:
            break
        fitted.append((apply_blueprint(chosen[position], criterion), criterion))
    return fitted
