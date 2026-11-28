"""Claude 질문 생성기.

번호 붙은 원문을 주고 구조화 출력으로 질문을 받은 뒤, 모든 앵커·탭 과제가 실제로
제출물에 있는지 검증한다. 틀린 위치가 있으면 문제점을 알려 주고 한 번 더 요청하고,
그래도 모자라면 규칙 기반 생성기로 나머지를 채운다.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Protocol

from app.application.ports import PageImageStore, QuestionBrief, QuestionGenerator
from app.domain.code_lines import normalize_line_citations, statement_text
from app.domain.errors import AnchorNotFoundError, InvalidTapSelectionError
from app.domain.glossary import Glossary
from app.domain.grounding import (
    GROUNDING_FLAG,
    anchor_source_text,
    asked_in,
    check_facts,
    check_question,
    check_tap,
    position_problems,
    question_gives_away,
    submission_text,
    tap_scope_problems,
)
from app.domain.question import Concept, InterjectionDraft, Lens, QuestionDraft
from app.domain.question_quality import (
    LEAK_FLAG,
    TAP_UNRELATED,
    TRIVIA_FLAG,
    SelfRating,
    unmandated_trivia,
)
from app.domain.rubric import Criterion
from app.domain.submission import (
    Anchor,
    CodeAnchor,
    CodeChunk,
    DocumentAnchor,
    MaterialKind,
    RegionAnchor,
    Submission,
    student_label,
)
from app.domain.tap import TapChoice, TapChoiceKind, TapTask
from app.infrastructure.ai.claude_client import (
    ClaudeCallError,
    ClaudeJsonClient,
    UserContent,
    image_block,
)
from app.infrastructure.ai.code_context import render_code_source
from app.infrastructure.ai.heuristic_questions import (
    TAP_MAX_CHOICES,
    TAP_TIME_LIMIT_SEC,
    TAP_WINDOW,
    document_tap_task,
)
from app.infrastructure.ai.interjections import (
    MAX_INTERJECTIONS,
    MIN_INTERJECTIONS,
    build_interjections,
)
from app.infrastructure.ai.page_questions import candidate_blocks, region_tap_task
from app.infrastructure.ai.prompts import questions as prompts

logger = logging.getLogger(__name__)

PAGE_IMAGE_MAX_PX = 1200  # 쪽 그림의 긴 변(비전 입력 비용과 읽기 품질의 균형)
PAGE_IMAGE_MAX_PAGES = 12
BLOCK_TEXT_MAX_CHARS = 300


def render_numbered_source(submission: Submission, max_chars: int) -> tuple[str, bool]:
    """줄·문단 번호가 붙은 원문. 너무 길면 잘라 내고 잘렸는지 알려 준다."""
    parts: list[str] = []
    if submission.material is MaterialKind.CODE:
        for chunk in submission.code_chunks:
            parts.append(f"=== FILE: {chunk.path} ===")
            parts.extend(f"{line.number:>4} | {line.text}" for line in chunk.numbered())
    else:
        parts.extend(f"[p.{c.page} ¶{c.paragraph}] {c.text}" for c in submission.document_chunks)
    text = "\n".join(parts)
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


def render_block_list(submission: Submission) -> str:
    """쪽 상자 목록: `[1-3] table · 1쪽 표 2 — 글자(잘림)`."""
    lines: list[str] = []
    for block in submission.page_blocks:
        text = " ".join(block.text.split())
        if len(text) > BLOCK_TEXT_MAX_CHARS:
            text = text[: BLOCK_TEXT_MAX_CHARS - 1] + "…"
        # 이름표는 위치 번호를 뺀 것으로 보여 준다(모델이 "2쪽 …"을 문장에 옮기지 않게). 위치는 id가 말한다.
        name = student_label(block.label, block.text)
        lines.append(f"[{block.block_id}] {block.kind.value} · {name} — {text}")
    return "\n".join(lines)


def render_criterion(position: int, criterion: Criterion) -> str:
    bp = criterion.blueprint
    lines = [f"{position}. {criterion.title}"]
    if bp.ask:
        lines.append(f"   ask: {bp.ask}")
    lines.append(f"   lens: {bp.lens.value if bp.lens else '(고르세요)'}")
    lines.append(f"   focus: {bp.focus.value}")
    if bp.avoid:
        lines.append(f"   avoid: {bp.avoid}")
    if criterion.levels.understood:
        # 학생이 스스로 말해야 하는 것. 질문이 이것을 먼저 말해 주면 수준을 가를 수 없다.
        lines.append(f"   must_say(질문에 쓰지 말 것): {criterion.levels.understood}")
    if bp.fixed_question:
        lines.append(f"   fixed_question: {bp.fixed_question}")
    return "\n".join(lines)


def render_brief(brief: QuestionBrief | None) -> str:
    if brief is None or not brief.goals:
        return ""
    instructions = brief.instructions or "(없음)"
    if brief.criteria:
        criteria = "\n".join(render_criterion(i, c) for i, c in enumerate(brief.criteria))
        text = prompts.CRITERIA_BRIEF.format(instructions=instructions, criteria=criteria)
    else:
        goals = "\n".join(f"{i}. {goal}" for i, goal in enumerate(brief.goals))
        text = prompts.BRIEF.format(instructions=instructions, goals=goals)
    if brief.is_regeneration:
        where, current = (*brief.exclude, "", "")[:2]
        text += prompts.REGENERATE.format(
            current=current or "(없음)",
            where=where or "(없음)",
            instruction=brief.instruction or "(없음 — 다른 곳을 짚어 새로 만드세요)",
        )
    return text


def _parse_block_id(value: object) -> tuple[int, int]:
    page, _, block = str(value).partition("-")
    try:
        return int(page), int(block)
    except ValueError as exc:
        raise AnchorNotFoundError(f"상자 id '{value}' 형식이 잘못되었습니다") from exc


class QuestionReviewer(Protocol):
    """최종 질문을 한 번 더 점검하는 검증 단계.

    질문마다 더할 표시를 돌려준다. `()`는 통과, `None`은 판정 없음(호출 실패·검토 누락).
    """

    async def assess(
        self,
        submission: Submission,
        drafts: list[QuestionDraft],
        criteria: tuple[Criterion, ...] = (),
    ) -> list[tuple[str, ...] | None]: ...


class ClaudeQuestionGenerator:
    """`QuestionGenerator` 구현(Claude + 검증 + 규칙 기반 대체).

    쪽(pages) 제출물은 쪽 그림(긴 변 1200px 이하)과 상자 목록을 함께 보낸다.
    """

    def __init__(
        self,
        client: ClaudeJsonClient,
        *,
        model: str,
        fallback: QuestionGenerator,
        max_source_chars: int = 80_000,  # 약 2.5만 토큰 — 큰 저장소는 지도+핵심 단위만 보낸다
        images: PageImageStore | None = None,
        verifier: QuestionReviewer | None = None,
    ) -> None:
        self._verifier = verifier
        self._client = client
        self._model = model
        self._fallback = fallback
        self._max_source_chars = max_source_chars
        self._images = images

    def _page_images(self, submission: Submission) -> list[dict[str, Any]]:
        if self._images is None:
            return []
        blocks: list[dict[str, Any]] = []
        for sheet in submission.sheets[:PAGE_IMAGE_MAX_PAGES]:
            portrait = sheet.height > sheet.width
            width = (
                round(PAGE_IMAGE_MAX_PX * sheet.width / sheet.height)
                if portrait
                else PAGE_IMAGE_MAX_PX
            )
            png = self._images.get(sheet.image_key, width)
            if png is not None:
                blocks.append(image_block(png))
        return blocks

    def _request(
        self, submission: Submission, count: int, brief: QuestionBrief | None
    ) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
        """(글 프롬프트, 앞에 붙일 이미지 블록, 스키마)."""
        brief_text = render_brief(brief)
        if submission.material is MaterialKind.PAGES:
            text = prompts.PAGES_INSTRUCTIONS.format(
                count=count, blocks=render_block_list(submission)
            )
            return text + brief_text, self._page_images(submission), prompts.PAGES_SCHEMA
        source, truncated = render_code_source(submission, self._max_source_chars)
        if truncated:
            logger.warning(
                "질문 생성: 원문이 %d자를 넘어 앞부분만 보냅니다", self._max_source_chars
            )
        is_code = submission.material is MaterialKind.CODE
        template = prompts.CODE_INSTRUCTIONS if is_code else prompts.DOCUMENT_INSTRUCTIONS
        schema = prompts.CODE_SCHEMA if is_code else prompts.DOCUMENT_SCHEMA
        return template.format(count=count, source=source) + brief_text, [], schema

    async def generate(
        self, submission: Submission, count: int, brief: QuestionBrief | None = None
    ) -> list[QuestionDraft]:
        # 쪽 그림을 줄이는 일(쪽마다 수십 ms)이 다른 요청을 멈추지 않게 스레드에서 한다.
        base_user, images, schema = await asyncio.to_thread(self._request, submission, count, brief)
        goal_count = len(brief.goals) if brief else 0
        # 짚을 곳이 질문 수보다 적은 짧은 제출물: 같은 곳을 다른 기준·다른 각도로 다시 물을 수 있게 한다.
        short = anchor_capacity(submission) < count
        if short:
            base_user += prompts.SHORT_SUBMISSION

        def content(text: str) -> UserContent:
            return [*images, {"type": "text", "text": text}] if images else text

        pool: list[Candidate] = []
        chosen: list[Candidate] = []
        user = base_user
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                data = await self._client.complete_json(
                    model=self._model,
                    system=prompts.SYSTEM,
                    user=content(user),
                    schema=schema,
                    max_tokens=16_000,
                    effort="medium",
                    purpose=f"질문 생성#{attempt}",
                )
            except ClaudeCallError as exc:
                logger.warning("질문 생성 실패(%s) → 규칙 기반으로 대체", exc)
                break
            found, problems = self._validate(
                submission,
                data.get("questions", []),
                goal_count,
                brief.criteria if brief else (),
                instructions=brief.instructions if brief else "",
            )
            pool.extend(found)
            chosen = select_candidates(pool, count, goal_count, allow_reuse=short)
            if len(chosen) >= count and all(c.clean and not c.rating.weak for c in chosen):
                break
            if attempt < MAX_ATTEMPTS:
                missing = count - len(chosen)
                problems += [
                    f"- {c.label}: {'; '.join((*c.soft, *c.leaks, *c.tap_notes))}"
                    for c in chosen
                    if c.soft or c.leaks or c.tap_notes
                ]
                if missing > 0:
                    problems.append(f"- 쓸 수 있는 후보가 {missing}자리 모자랍니다")
                logger.info("질문 생성: 문제 %d건 → 재요청", len(problems))
                user = base_user + prompts.RETRY_SUFFIX.format(problems="\n".join(problems))

        valid = [c.finalize(submission) for c in chosen]
        if valid and self._verifier is not None:
            criteria = brief.criteria if brief else ()
            valid = await self._verify_with_swap(submission, chosen, valid, pool, criteria)
        from_claude = len(valid)
        if from_claude >= count:
            return valid[:count]
        fillers = await self._fallback.generate(submission, count, brief)
        for strict in (True, False):  # 먼저 각도까지 다른 것, 그래도 모자라면 기준만 다른 것
            for draft in fillers:
                if len(valid) >= count:
                    break
                if draft not in valid and _fits(
                    draft, valid, goal_count, allow_reuse=short, same_lens_ok=not strict
                ):
                    valid.append(draft)
        logger.info("질문 생성: 규칙 기반으로 %d개 보충", len(valid) - from_claude)
        return valid[:count]

    async def _verify_with_swap(
        self,
        submission: Submission,
        chosen: list[Candidate],
        drafts: list[QuestionDraft],
        pool: list[Candidate],
        criteria: tuple[Criterion, ...] = (),
    ) -> list[QuestionDraft]:
        """검증 단계를 돌리고, 표시가 붙은 질문은 같은 자리의 다른 후보로 바꿔 본다.

        대안은 결정적 검사를 깨끗하게 통과하고(근거 soft 문제 없음, 약하지 않음) 검증도 표시 없이
        통과해야 한다. 아직 검증받지 않은 대안들은 한 번의 추가 검증 호출로 함께 점검한다.
        대안이 없거나 대안도 표시가 붙으면(또는 판정이 없으면) 원래 질문을 표시를 단 채 둔다.
        """
        assert self._verifier is not None
        raw = await self._verifier.assess(submission, drafts, criteria)
        settled = [settle_tap_verdict(submission, d, v) for d, v in zip(drafts, raw, strict=True)]
        drafts = [d for d, _ in settled]
        verdicts = [v for _, v in settled]
        reviewed = [_add_flags(d, v) if v else d for d, v in zip(drafts, verdicts, strict=True)]
        flagged = [i for i, v in enumerate(verdicts) if v]
        if not flagged:
            return reviewed
        alternatives = alternative_candidates(pool, chosen, flagged)
        for i in flagged:
            if i not in alternatives:
                logger.info(
                    "질문 검증: %s 표시 %s → 쓸 대안 후보가 없어 표시를 단 채 둡니다",
                    chosen[i].label,
                    verdicts[i],
                )
        if not alternatives:
            return reviewed
        order = list(alternatives)
        alt_drafts = [alternatives[i].finalize(submission) for i in order]
        alt_raw = await self._verifier.assess(submission, alt_drafts, criteria)
        alt_settled = [
            settle_tap_verdict(submission, d, v) for d, v in zip(alt_drafts, alt_raw, strict=True)
        ]
        alt_drafts = [d for d, _ in alt_settled]
        alt_verdicts = [v for _, v in alt_settled]
        for i, alt, verdict in zip(order, alt_drafts, alt_verdicts, strict=True):
            if verdict == ():
                logger.info(
                    "질문 검증: %s 표시 %s → 대안 %s(검증 통과)로 바꿨습니다: %s",
                    chosen[i].label,
                    verdicts[i],
                    alternatives[i].label,
                    alt.prompt,
                )
                reviewed[i] = alt
            else:
                why = f"대안도 표시 {verdict}" if verdict else "대안 검증 판정 없음"
                logger.info(
                    "질문 검증: %s 표시 %s → %s, 원래 질문을 표시를 단 채 둡니다",
                    chosen[i].label,
                    verdicts[i],
                    why,
                )
        return reviewed

    def _validate(
        self,
        submission: Submission,
        items: list[dict[str, Any]],
        goal_count: int = 0,
        criteria: tuple[Criterion, ...] = (),
        *,
        instructions: str = "",
    ) -> tuple[list[Candidate], list[str]]:
        """후보마다 위치·근거·지엽 여부를 확인한다. hard 문제·지엽 후보는 버리고 이유를 남긴다.

        질문이 답을 미리 말하는 후보(`leaks`)는 버리지 않되 깨끗하지 않은 후보로 둔다 — 같은 자리의 다른
        후보가 먼저 뽑히고, 뽑힐 수밖에 없으면 이유를 알려 다시 만들게 하고, 그래도 남으면 표시를 붙인다."""
        found: list[Candidate] = []
        problems: list[str] = []
        for index, item in enumerate(items, start=1):
            label = f"{index}번 후보"
            try:
                if submission.material is MaterialKind.CODE:
                    draft, tap_problems, tap_notes = self._code_draft(submission, item)
                elif submission.material is MaterialKind.PAGES:
                    draft, tap_problems, tap_notes = self._page_draft(submission, item)
                else:
                    draft, tap_problems, tap_notes = self._document_draft(submission, item)
            except (
                AnchorNotFoundError,
                InvalidTapSelectionError,
                KeyError,
                TypeError,
                ValueError,
            ) as exc:
                problems.append(f"- {label}: {exc}")
                continue
            draft = _with_lens_and_goal(draft, item, goal_count)
            rating = _rating(item)
            goal = draft.goal_index
            mandate = criteria[goal].mandate if goal is not None and goal < len(criteria) else ""
            reasons = unmandated_trivia(draft.prompt, mandate)  # 교수가 시킨 유형은 버리지 않는다
            if rating.trivia or reasons:
                why = ", ".join(reasons) or "스스로 지엽적이라고 표시"
                logger.info("질문 후보 버림(지엽적: %s): %s", why, draft.prompt)
                problems.append(f"- {label}: 지엽적인 질문({why}) — 과제의 핵심을 물으세요")
                continue
            grounding = check_question(submission, draft.anchor, draft.prompt, draft.evidence)
            if grounding.hard:
                logger.info("질문 후보 버림(근거 없음): %s %s", draft.prompt, grounding.hard)
                problems.append(f"- {label}: {'; '.join(grounding.hard)}")
                continue
            draft = _grounded_extras(submission, draft)
            leaks = question_gives_away(
                draft.prompt,
                draft.concepts[0].keywords if draft.concepts else (),
                anchor_source_text(submission, draft.anchor),
                whole=submission_text(submission),
                allowed=(mandate, instructions),  # 교수가 정한 말(기준·ask·고정 질문·안내문)
            )
            if leaks:
                logger.info("질문 후보가 답을 미리 말함: %s %s", draft.prompt, leaks)
            found.append(
                Candidate(
                    draft=replace(draft, evidence=grounding.evidence),
                    rating=rating,
                    leaks=tuple(leaks),
                    soft=(*grounding.soft, *tap_problems),
                    tap_ok=not tap_problems and not tap_notes,
                    tap_notes=tuple(tap_notes),
                    label=label,
                    weight_reason=str(item.get("weight_reason") or ""),
                )
            )
        return found, problems

    @staticmethod
    def _interjections(
        submission: Submission, item: dict[str, Any], anchor: Anchor, concepts: tuple[Concept, ...]
    ) -> tuple[InterjectionDraft, ...]:
        drafts = tuple(
            InterjectionDraft(
                trigger_terms=tuple(str(t).strip() for t in raw["trigger_terms"] if str(t).strip()),
                prompt=str(raw["prompt"]).strip(),
            )
            for raw in item.get("interjections", [])
            if isinstance(raw, dict) and raw.get("trigger_terms") and raw.get("prompt")
        )[:MAX_INTERJECTIONS]
        if len(drafts) >= MIN_INTERJECTIONS:
            return drafts
        return build_interjections(anchor, concepts, Glossary.from_submission(submission))

    @staticmethod
    def _concepts(item: dict[str, Any]) -> tuple[Concept, ...]:
        """기대 개념. 질문 문장이 묻지 않는 것은 뺀다 — 평가가 묻지 않은 것을 빠졌다고 적지 않게.

        모델은 개념마다 그것이 답하는 질문 문장의 구절(`asked_by`)을 댄다. 그 구절이 질문 문장에
        글자 그대로 없으면 그 개념은 질문 밖의 것이다. 하나도 남지 않으면 후보를 버리고 다시 만든다.
        """
        prompt = " ".join(str(item["prompt"]).split())
        raw = [c for c in item["concepts"] if c.get("label") and c.get("keywords")]
        if not raw:
            raise KeyError("concepts가 비어 있습니다")
        in_scope = [
            c for c in raw if "asked_by" not in c or asked_in(str(c["asked_by"]), (prompt,))
        ]
        for c in raw:
            if c not in in_scope:
                logger.info(
                    "기대 개념 뺌(질문이 묻지 않음): %s | 댄 구절=%r | 질문=%s",
                    c["label"],
                    c.get("asked_by"),
                    prompt,
                )
        if not in_scope:
            raise KeyError(
                "concepts가 질문 문장과 이어지지 않습니다 — asked_by는 prompt의 구절을 글자 그대로"
            )
        return tuple(
            Concept(label=str(c["label"]), keywords=tuple(str(k) for k in c["keywords"] if k))
            for c in in_scope
        )

    def _code_draft(
        self, submission: Submission, item: dict[str, Any]
    ) -> tuple[QuestionDraft, list[str], list[str]]:
        """(초안, 탭 과제의 근거 문제, 탭 과제가 질문과 이어지지 않는 점).

        둘째는 없는 사실을 말한 것이라 질문에 "근거 확인 필요"가 붙는다. 셋째는 질문의 흠이 아니다 —
        탭 과제만 질문이 짚은 곳을 다시 찾는 과제로 바꾼다."""
        anchor = submission.resolve_code_anchor(
            str(item["path"]),
            int(item["line_start"]),
            int(item["line_end"]),
            int(item["highlight_line"]),
        )
        chunk = next(c for c in submission.code_chunks if c.path == anchor.path)
        tap = item["tap_task"]
        correct = int(tap["correct_line"])
        if not chunk.contains(correct):
            raise AnchorNotFoundError(f"탭 정답 {correct}행이 {anchor.path}에 없습니다")
        lines = code_tap_lines(chunk, correct, map(int, tap["choice_lines"]))
        task = TapTask(
            prompt=str(tap["prompt"]),
            time_limit_sec=TAP_TIME_LIMIT_SEC,
            choice_kind=TapChoiceKind.LINE,
            choices=tuple(
                TapChoice(id=str(n), label=f"{n}행", text=chunk.line(n).rstrip()) for n in lines
            ),
            correct=frozenset({str(correct)}),
        )
        concepts = self._concepts(item)
        # 정답 줄이 여러 줄 문장에 속하면 그 문장 전체가 정답 자리의 글이다(이어 쓴 줄에만 있는 이름도 그 문장의 것)
        tap_problems = check_tap(statement_text(chunk, correct), task.prompt, _target_quote(tap))
        tap_notes = tap_scope_problems(anchor, correct, chunk.line(correct), task.prompt)
        draft = _draft(self, submission, item=item, anchor=anchor, concepts=concepts, task=task)
        return _with_statement_lines(submission, draft), tap_problems, tap_notes

    def _page_draft(
        self, submission: Submission, item: dict[str, Any]
    ) -> tuple[QuestionDraft, list[str], list[str]]:
        page, number = _parse_block_id(item["block_id"])
        anchor = submission.resolve_region_anchor(page, number)
        block = submission.page_block(page, number)
        tap = item["tap_task"]
        target_page, target_number = _parse_block_id(tap["correct_block_id"])
        target = submission.page_block(target_page, target_number)
        concepts = self._concepts(item)
        task = region_tap_task(submission, block, target, str(tap["prompt"]))
        tap_problems = check_tap(f"{target.text}\n{target.label}", task.prompt, _target_quote(tap))
        tap_problems += position_problems(submission, task.prompt, "탭 과제")
        # 질문이 묻는 내용은 질문 상자나 그 곁(같은 쪽)에 있다. 다른 쪽의 상자는 질문과 이어지지 않는다.
        tap_notes = (
            ["탭 정답 상자가 질문 상자와 다른 쪽에 있습니다"] if target.page != block.page else []
        )
        draft = _draft(self, submission, item=item, anchor=anchor, concepts=concepts, task=task)
        return draft, tap_problems, tap_notes

    def _document_draft(
        self, submission: Submission, item: dict[str, Any]
    ) -> tuple[QuestionDraft, list[str], list[str]]:
        anchor = submission.resolve_document_anchor(int(item["page"]), int(item["paragraph"]))
        tap = item["tap_task"]
        page, _, paragraph = str(tap["correct_id"]).partition("-")
        try:
            target = next(
                c
                for c in submission.document_chunks
                if c.page == int(page) and c.paragraph == int(paragraph)
            )
        except (StopIteration, ValueError) as exc:
            raise AnchorNotFoundError(f"탭 정답 문단 {tap['correct_id']}이 없습니다") from exc
        anchor_chunk = next(
            c
            for c in submission.document_chunks
            if c.page == anchor.page and c.paragraph == anchor.paragraph
        )
        concepts = self._concepts(item)
        task = document_tap_task(submission, target, str(tap["prompt"]), anchor_chunk)
        tap_problems = check_tap(target.text, task.prompt, _target_quote(tap))
        tap_problems += position_problems(submission, task.prompt, "탭 과제")
        draft = _draft(self, submission, item=item, anchor=anchor, concepts=concepts, task=task)
        return draft, tap_problems, []


def _with_statement_lines(submission: Submission, draft: QuestionDraft) -> QuestionDraft:
    """학생에게 읽히는 문장들의 줄 번호: 여러 줄 문장의 이어 쓴 줄을 가리켰으면 그 문장의 첫 줄로."""
    anchor = draft.anchor
    if not isinstance(anchor, CodeAnchor):
        return draft

    def fix(text: str) -> str:
        return normalize_line_citations(text, submission.code_chunks, anchor.path)

    return replace(
        draft,
        prompt=fix(draft.prompt),
        tap_task=replace(draft.tap_task, prompt=fix(draft.tap_task.prompt)),
        follow_up_hint=fix(draft.follow_up_hint) if draft.follow_up_hint else None,
        interjections=tuple(replace(i, prompt=fix(i.prompt)) for i in draft.interjections),
    )


def _with_lens_and_goal(
    draft: QuestionDraft, item: dict[str, Any], goal_count: int
) -> QuestionDraft:

    raw_lens = item.get("lens")
    lens = Lens(raw_lens) if raw_lens in {x.value for x in Lens} else None
    raw_goal = item.get("goal_index")
    goal = int(raw_goal) if isinstance(raw_goal, int) and 0 <= raw_goal < goal_count else None
    raw_flags = item.get("review_flags")
    flags = tuple(
        " ".join(str(f).split())[:120]
        for f in (raw_flags if isinstance(raw_flags, list) else [])
        if str(f).strip()
    )
    return replace(draft, lens=lens, goal_index=goal, flags=flags)


def code_tap_lines(chunk: CodeChunk, correct: int, suggested: Iterable[int]) -> list[int]:
    """코드 탭 과제의 보기 줄: 정답 줄과 그 앞뒤 줄들(빈 줄 제외) + 모델이 고른 줄.

    보기가 서너 줄뿐이면 소거로 맞힐 수 있다. 정답 줄의 이웃을 함께 보여 주어, 그 줄이 무슨 일을
    하는지 알아야 고를 수 있게 한다. 많으면 정답에 가까운 줄부터 남긴다."""
    near = {
        n
        for n in range(correct - TAP_WINDOW, correct + TAP_WINDOW + 1)
        if chunk.contains(n) and chunk.line(n).strip()
    }
    lines = near | {n for n in suggested if chunk.contains(n)} | {correct}
    keep = sorted(lines, key=lambda n: (n != correct, abs(n - correct), n))[:TAP_MAX_CHOICES]
    return sorted(keep)


def settle_tap_verdict(
    submission: Submission, draft: QuestionDraft, verdict: tuple[str, ...] | None
) -> tuple[QuestionDraft, tuple[str, ...] | None]:
    """검증 단계가 탭 과제를 질문과 무관하다고 보았으면, 질문이 짚은 곳을 다시 찾는 과제로 바꾼다.

    탭 과제의 문제는 질문의 문제가 아니므로 표시는 지운다(질문을 다른 후보로 바꾸지 않는다)."""
    if not verdict or TAP_UNRELATED not in verdict:
        return draft, verdict
    replacement = safe_tap(submission, draft.anchor)
    logger.info(
        "질문 검증: 탭 과제가 질문과 무관 → 짚은 곳을 다시 찾는 과제로 바꿈: %s",
        draft.tap_task.prompt,
    )
    fixed = replace(draft, tap_task=replacement) if replacement is not None else draft
    return fixed, tuple(flag for flag in verdict if flag != TAP_UNRELATED)


MAX_ATTEMPTS = 2  # 생성 호출 상한(검증 호출은 따로 한 번, 표시가 붙으면 대안 검증 한 번 더)
SAFE_TAP_PROMPT = "방금 질문이 가리킨 곳을 다시 찾아 눌러 보세요"
SAFE_CODE_TAP_PROMPT = "방금 질문에서 강조해 보여 준 줄을 다시 찾아 눌러 보세요"


def _target_quote(tap: dict[str, Any]) -> str:
    return " ".join(str(tap.get("target_quote") or "").split())


def _draft(
    generator: ClaudeQuestionGenerator,
    submission: Submission,
    *,
    item: dict[str, Any],
    anchor: Anchor,
    concepts: tuple[Concept, ...],
    task: TapTask,
) -> QuestionDraft:
    raw_evidence = item.get("evidence")
    evidence = tuple(
        " ".join(str(q).split())
        for q in (raw_evidence if isinstance(raw_evidence, list) else [])
        if str(q).strip()
    )
    return QuestionDraft(
        prompt=" ".join(str(item["prompt"]).split()),
        topic=str(item["topic"]),
        intent=str(item["intent"]),
        anchor=anchor,
        concepts=concepts,
        tap_task=task,
        follow_up_hint=str(item.get("follow_up_hint") or "") or None,
        interjections=generator._interjections(submission, item, anchor, concepts),
        evidence=evidence,
    )


def _clamp_rating(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return 3
    try:
        number = int(float(value))
    except ValueError:
        return 3
    return max(1, min(5, number))


def _rating(item: dict[str, Any]) -> SelfRating:
    return SelfRating(
        importance=_clamp_rating(item.get("importance", 3)),
        authorship=_clamp_rating(item.get("authorship", 3)),
        trivia=item.get("trivia") is True,
    )


_NOTE_TO_PROFESSOR = re.compile(
    r"물어\s*보(?:세요|게|도록)|물으세요|묻(?:는다|기)\b|"
    r"(?:말|설명|비교|확인|구분|연결|대답)하게\s*(?:하세요|해\s*보세요|한다)|"
    r"(?:보게|들게|짚게|말해\s*보게|나누게)\s*(?:하세요|해\s*보세요|한다)|"
    r"(?:는지|인지)\s*(?:확인|본다|봄|점검)|확인\s*$|하게\s*함\s*$"
)
_STUDENT_FACING_END = re.compile(r"(?:요|까|죠|나요|가요|세요|시오|습니다)\s*[.?!]?\s*$")


def reads_as_question_to_student(text: str) -> bool:
    """학생에게 그대로 읽어 줄 문장인가(교수에게 하는 메모 "…물어보세요", "…확인"이 아닌가)."""
    sentence = " ".join(text.split())
    return bool(_STUDENT_FACING_END.search(sentence)) and not _NOTE_TO_PROFESSOR.search(sentence)


def _grounded_extras(submission: Submission, draft: QuestionDraft) -> QuestionDraft:
    """끼어들기·예비 꼬리질문도 학생에게 읽히는 문장이다 — 없는 사실을 말하면 뺀다."""
    sources = (anchor_source_text(submission, draft.anchor), submission_text(submission))

    def grounded(text: str) -> bool:
        facts = check_facts(text, sources, submission=submission, anchor=draft.anchor)
        return not facts.hard and not position_problems(submission, text, "문장")

    interjections = tuple(i for i in draft.interjections if grounded(i.prompt))
    if len(interjections) < MIN_INTERJECTIONS:
        built = build_interjections(
            draft.anchor, draft.concepts, Glossary.from_submission(submission)
        )
        interjections = (*interjections, *(i for i in built if grounded(i.prompt)))
    hint = draft.follow_up_hint
    if not hint or not grounded(hint) or not reads_as_question_to_student(hint):
        hint = None  # 없으면 꼬리질문 대체 경로가 안전한 일반 질문을 쓴다
    return replace(draft, interjections=interjections[:MAX_INTERJECTIONS], follow_up_hint=hint)


def safe_tap(submission: Submission, anchor: Anchor) -> TapTask | None:
    """근거가 맞지 않는 탭 과제 대신 쓰는 과제: 질문이 짚은 곳 자체를 다시 찾게 한다."""
    if isinstance(anchor, RegionAnchor):
        block = submission.page_block(anchor.page, anchor.block)
        return region_tap_task(submission, block, block, SAFE_TAP_PROMPT)
    if isinstance(anchor, CodeAnchor):
        chunk = next(
            (
                c
                for c in submission.code_chunks
                if c.path == anchor.path and c.contains(anchor.line_start)
            ),
            None,
        )
        if chunk is None:
            return None
        # 질문이 강조해 보여 준 줄(그 질문의 핵심 줄). 강조 줄이 범위 밖이면 범위의 첫 줄.
        key_line = (
            anchor.highlight_line
            if anchor.line_start <= anchor.highlight_line <= anchor.line_end
            and chunk.contains(anchor.highlight_line)
            else anchor.line_start
        )
        return TapTask(
            prompt=SAFE_CODE_TAP_PROMPT,
            time_limit_sec=TAP_TIME_LIMIT_SEC,
            choice_kind=TapChoiceKind.LINE,
            choices=tuple(
                TapChoice(id=str(n), label=f"{n}행", text=chunk.line(n).rstrip())
                for n in code_tap_lines(chunk, key_line, ())
            ),
            correct=frozenset({str(key_line)}),
        )
    if isinstance(anchor, DocumentAnchor):
        target = next(
            (
                c
                for c in submission.document_chunks
                if c.page == anchor.page and c.paragraph == anchor.paragraph
            ),
            None,
        )
        return document_tap_task(submission, target, SAFE_TAP_PROMPT) if target else None
    return None


@dataclass(frozen=True, slots=True)
class Candidate:
    """검증을 통과한(hard 문제 없는) 질문 후보와 자기 평가."""

    draft: QuestionDraft
    rating: SelfRating
    soft: tuple[str, ...] = ()
    tap_ok: bool = True
    label: str = ""
    # 질문 문장이 답을 미리 말하는 점(결정적 검사). 근거 문제(`soft`)와 다른 표시가 붙는다.
    leaks: tuple[str, ...] = ()
    # 탭 과제가 질문과 이어지지 않는 점(범위 밖의 줄, 글자를 그대로 읽어 줌). 질문의 흠은 아니다.
    tap_notes: tuple[str, ...] = ()
    weight_reason: str = ""

    @property
    def clean(self) -> bool:
        return not self.soft and not self.leaks

    def rank(self) -> tuple[bool, bool, int]:
        return (self.clean, not self.rating.weak, self.rating.score)

    def finalize(self, submission: Submission) -> QuestionDraft:
        """남은 약점을 표시로 드러내고, 근거 없는 탭 과제는 안전한 과제로 바꾼다."""
        draft = self.draft
        flags = list(draft.flags)
        if self.soft:
            flags.append(GROUNDING_FLAG)
        if self.leaks:
            flags.append(LEAK_FLAG)
        if self.rating.weak:
            flags.append(TRIVIA_FLAG)
        if not self.tap_ok:
            replacement = safe_tap(submission, draft.anchor)
            if replacement is not None:
                draft = replace(draft, tap_task=replacement)
        return replace(draft, flags=tuple(dict.fromkeys(flags)))


def anchor_key(anchor: Anchor) -> tuple[object, ...]:
    """같은 곳인지 판단하는 열쇠(강조 줄·발췌만 다른 앵커는 같은 곳)."""
    if isinstance(anchor, CodeAnchor):
        return ("code", anchor.path, anchor.line_start, anchor.line_end)
    if isinstance(anchor, RegionAnchor):
        return ("region", anchor.page, anchor.block)
    return ("doc", anchor.page, anchor.paragraph)


def _add_flags(draft: QuestionDraft, flags: tuple[str, ...]) -> QuestionDraft:
    return replace(draft, flags=tuple(dict.fromkeys((*draft.flags, *flags))))


def alternative_candidates(
    pool: list[Candidate], chosen: list[Candidate], flagged: list[int]
) -> dict[int, Candidate]:
    """검증에서 표시가 붙은 질문(`chosen`의 번호)마다 바꿔 넣을 후보.

    같은 질문 자리(goal_index)의 고르지 않은 후보 가운데, 결정적 검사에서 깨끗하고 약하지 않으며
    다른 질문과 위치가 겹치지 않는 가장 좋은 후보. 없으면 그 번호는 빠진다.
    """
    used = {anchor_key(c.draft.anchor) for c in chosen}
    taken: set[tuple[object, ...]] = set()
    found: dict[int, Candidate] = {}
    for index in flagged:
        current = chosen[index]
        blocked = (used - {anchor_key(current.draft.anchor)}) | taken
        options = [
            c
            for c in pool
            if c not in chosen
            and c.clean
            and not c.rating.weak
            and c.draft.goal_index == current.draft.goal_index
            and c.draft.prompt != current.draft.prompt
            and anchor_key(c.draft.anchor) not in blocked
        ]
        best = max(options, key=lambda c: c.rank(), default=None)
        if best is not None:
            found[index] = best
            taken.add(anchor_key(best.draft.anchor))
    return found


def anchor_capacity(submission: Submission) -> int:
    """서로 다른 질문을 걸 수 있는 곳의 수(코드는 줄 범위라 사실상 제한이 없다)."""
    if submission.material is MaterialKind.PAGES:
        return len(candidate_blocks(submission))
    if submission.material is MaterialKind.DOCUMENT:
        return len(submission.document_chunks)
    return 10_000


def _fits(
    draft: QuestionDraft,
    chosen: list[QuestionDraft],
    goal_count: int,
    *,
    allow_reuse: bool,
    same_lens_ok: bool = False,
) -> bool:
    """이미 고른 질문들과 함께 써도 되나. 보통은 서로 다른 곳만. 짧은 제출물(`allow_reuse`)이면
    같은 곳이라도 겨냥한 기준과 각도(lens)가 모두 다르면 된다(`same_lens_ok`면 기준만 달라도)."""
    same_place = [d for d in chosen if anchor_key(d.anchor) == anchor_key(draft.anchor)]
    if not same_place:
        return True
    if not allow_reuse:
        return False
    return not any(
        d.prompt == draft.prompt
        or (d.lens == draft.lens and not (same_lens_ok and goal_count > 0))
        or (goal_count > 0 and d.goal_index == draft.goal_index)
        for d in same_place
    )


def select_candidates(
    pool: list[Candidate], count: int, goal_count: int, *, allow_reuse: bool = False
) -> list[Candidate]:
    """질문 자리(goal_index)마다 가장 좋은 후보 하나, 위치는 겹치지 않게. 모자라면 남은 좋은 순.

    `allow_reuse`(짚을 곳이 질문 수보다 적은 제출물)면 그래도 모자란 자리를, 이미 짚은 곳을
    다른 기준·다른 각도로 묻는 후보로 채운다.
    """
    ranked = sorted(pool, key=lambda c: c.rank(), reverse=True)
    chosen: list[Candidate] = []
    used: set[tuple[object, ...]] = set()
    for slot in range(min(goal_count, count)):
        best = next(
            (
                c
                for c in ranked
                if c.draft.goal_index == slot and anchor_key(c.draft.anchor) not in used
            ),
            None,
        )
        if best is not None:
            chosen.append(best)
            used.add(anchor_key(best.draft.anchor))
    filled = {c.draft.goal_index for c in chosen}
    for candidate in ranked:
        if len(chosen) >= count:
            break
        if candidate in chosen or anchor_key(candidate.draft.anchor) in used:
            continue
        if goal_count and candidate.draft.goal_index in filled:
            continue  # 같은 자리의 둘째 후보보다 빈 자리를 먼저
        chosen.append(candidate)
        used.add(anchor_key(candidate.draft.anchor))
        filled.add(candidate.draft.goal_index)
    for candidate in ranked:  # 그래도 모자라면 같은 자리의 다른 위치 후보
        if len(chosen) >= count:
            break
        if candidate not in chosen and anchor_key(candidate.draft.anchor) not in used:
            chosen.append(candidate)
            used.add(anchor_key(candidate.draft.anchor))
    if allow_reuse:
        _fill_by_reuse(chosen, ranked, count, goal_count)
    return chosen[:count]


def _fill_by_reuse(
    chosen: list[Candidate], ranked: list[Candidate], count: int, goal_count: int
) -> None:
    """짧은 제출물: 모자란 자리를, 이미 짚은 곳을 다른 기준·다른 각도로 묻는 후보로 채운다."""
    for candidate in ranked:
        if len(chosen) >= count:
            break
        if candidate not in chosen and _fits(
            candidate.draft, [c.draft for c in chosen], goal_count, allow_reuse=True
        ):
            chosen.append(candidate)
