"""질문 검증 단계: 같은 모델을 낮은 effort로 한 번 더 불러 근거·중요도·지엽 여부와, 질문이 답을
미리 말하는지를 점검한다.

모델을 낮추지 않는다(같은 모델, effort="low"). 결정적 검사(`app.domain.grounding`)는 이와 별개로
항상 돈다. 이 단계는 질문마다 더할 표시(flags)만 판정하고 질문을 지우지 않는다 — 실패하면 그대로
둔다. 표시가 붙은 질문을 다른 후보로 바꿀지는 생성기(`ClaudeQuestionGenerator`)가 정한다.
"""

from __future__ import annotations

import logging
from dataclasses import replace

from app.domain.grounding import GROUNDING_FLAG, anchor_source_text, tap_target_text
from app.domain.question import QuestionDraft
from app.domain.question_quality import LEAK_FLAG, TAP_UNRELATED, TRIVIA_FLAG
from app.domain.rubric import ALIGNMENT_FLAG, Criterion
from app.domain.submission import DocumentAnchor, RegionAnchor, Submission
from app.infrastructure.ai.claude_client import ClaudeCallError, ClaudeJsonClient
from app.infrastructure.ai.claude_evaluator import submission_context
from app.infrastructure.ai.prompts import verification as prompts

logger = logging.getLogger(__name__)
ANCHOR_MAX_CHARS = 2_500
TAP_TARGET_MAX_CHARS = 300
WHOLE_MAX_CHARS = 10_000


class ClaudeQuestionVerifier:
    """`QuestionReviewer` 구현."""

    def __init__(self, client: ClaudeJsonClient, *, model: str) -> None:
        self._client = client
        self._model = model

    async def review(
        self,
        submission: Submission,
        drafts: list[QuestionDraft],
        criteria: tuple[Criterion, ...] = (),
    ) -> list[QuestionDraft]:
        """검증이 더한 표시를 붙여 돌려준다(질문은 지우지 않는다)."""
        verdicts = await self.assess(submission, drafts, criteria)
        return [with_flags(d, v) if v else d for d, v in zip(drafts, verdicts, strict=True)]

    async def assess(
        self,
        submission: Submission,
        drafts: list[QuestionDraft],
        criteria: tuple[Criterion, ...] = (),
    ) -> list[tuple[str, ...] | None]:
        """질문마다 검증이 더할 표시. `()`는 통과, `None`은 판정 없음(호출 실패·검토 누락).

        `criteria`(루브릭 기준, 질문의 `goal_index`로 찾는다)를 함께 보여 준다 — 교수가 시킨 대로
        물은 질문을 지엽적이라고 하지 않고, 기준을 벗어난 질문은 "기준과 맞지 않을 수 있음"으로 표시한다.
        """
        if not drafts:
            return []
        targets = [criterion_of(d, criteria) for d in drafts]
        items = "\n".join(
            prompts.ITEM.format(
                index=i,
                where=d.anchor.describe(),
                anchor_text=anchor_source_text(submission, d.anchor)[:ANCHOR_MAX_CHARS],
                criterion=render_criterion(criterion),
                prompt=d.prompt,
                expected=" / ".join(c.label for c in d.concepts) or "(없음)",
                evidence=" / ".join(d.evidence) or "(없음)",
                tap_prompt=d.tap_task.prompt,
                tap_target=" ".join(tap_target_text(submission, d.anchor, d.tap_task).split())[
                    :TAP_TARGET_MAX_CHARS
                ],
            )
            for i, (d, criterion) in enumerate(zip(drafts, targets, strict=True))
        )
        user = prompts.USER.format(
            whole=submission_context(submission, WHOLE_MAX_CHARS), questions=items
        )
        try:
            data = await self._client.complete_json(
                model=self._model,
                system=prompts.SYSTEM,
                user=user,
                schema=prompts.SCHEMA,
                max_tokens=4_000,
                effort="low",
                purpose="질문 검증",
            )
        except ClaudeCallError as exc:
            logger.warning("질문 검증 실패(%s) → 결정적 검사 결과만 씁니다", exc)
            return [None] * len(drafts)
        verdicts: list[tuple[str, ...] | None] = [None] * len(drafts)
        for raw in data.get("reviews", []):
            if not isinstance(raw, dict):
                continue
            index = raw.get("index")
            if not isinstance(index, int) or not 0 <= index < len(drafts):
                continue
            flags: list[str] = []
            criterion = targets[index]
            mandated = criterion is not None and bool(criterion.blueprint.fixed_question)
            if raw.get("grounded") is False:
                flags.append(GROUNDING_FLAG)
            # 교수가 문장까지 정한 고정 질문은 지엽 여부를 따지지 않는다(교수의 선택이다).
            if not mandated and (raw.get("trivia") is True or raw.get("important") is False):
                flags.append(TRIVIA_FLAG)
            if criterion is not None and not mandated and raw.get("aligned") is False:
                flags.append(ALIGNMENT_FLAG)
            # 교수가 문장까지 정한 고정 질문은 문장을 문제 삼지 않는다.
            if not mandated and raw.get("gives_away") is True:
                flags.append(LEAK_FLAG)
            # 질문이 짚은 곳을 다시 찾게 하는 과제는 그 자체로 질문과 이어져 있다(모델 판정을 보지 않는다).
            if raw.get("tap_related") is False and not is_anchor_tap(drafts[index]):
                flags.append(TAP_UNRELATED)
            if flags:
                note = " ".join(str(raw.get("note") or "").split())[:80]
                logger.info("질문 검증 표시 #%d %s: %s", index, flags, note)
            verdicts[index] = (*(verdicts[index] or ()), *flags)
        return verdicts


def criterion_of(draft: QuestionDraft, criteria: tuple[Criterion, ...]) -> Criterion | None:
    index = draft.goal_index
    return criteria[index] if index is not None and 0 <= index < len(criteria) else None


def render_criterion(criterion: Criterion | None) -> str:
    if criterion is None:
        return ""
    blueprint = criterion.blueprint
    text = prompts.CRITERION.format(
        title=criterion.title, ask=blueprint.ask or "(없음)", avoid=blueprint.avoid or "(없음)"
    )
    return text + (prompts.FIXED if blueprint.fixed_question else "")


def is_anchor_tap(draft: QuestionDraft) -> bool:
    """탭 과제의 정답이 질문이 짚은 곳 자체인가(쪽 상자·문단). 코드는 줄 하나를 짚으므로 해당 없음."""
    anchor = draft.anchor
    if isinstance(anchor, RegionAnchor):
        return draft.tap_task.correct == frozenset({f"{anchor.page}-{anchor.block}"})
    if isinstance(anchor, DocumentAnchor):
        return draft.tap_task.correct == frozenset({f"{anchor.page}-{anchor.paragraph}"})
    return False


def with_flags(draft: QuestionDraft, flags: tuple[str, ...]) -> QuestionDraft:
    """표시는 더하기만 한다(중복 없이, 순서 유지). 탭 과제 판정은 질문의 표시가 아니다."""
    kept = (flag for flag in flags if flag != TAP_UNRELATED)
    return replace(draft, flags=tuple(dict.fromkeys((*draft.flags, *kept))))
