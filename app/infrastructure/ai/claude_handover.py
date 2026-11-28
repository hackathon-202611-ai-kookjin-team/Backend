"""넘겨줘 실제 Claude 구현: 업무 뽑기·질문 만들기·꼬리질문·인수인계서 정리.

여기서는 한 번 부르고, 모델 출력을 코드가 확인한다(문서 문장·답 인용이 글자 그대로 있는지 등).
시간 제한·다시 만들기·대본 대역 전환은 감싸기(`handover_fallback.py`)가 맡는다. 꼬리질문·정리는
감싸기가 문제 목록을 넣어 다시 부를 수 있게 `propose(request, problems)`를 따로 둔다.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from typing import Any

from app.application.handover_ports import (
    AnchorDraft,
    BasisDraft,
    DocumentSentence,
    HandoverFollowUpDraft,
    HandoverQuestionDraft,
    InterviewRequest,
    SentenceDraft,
    SuccessorReply,
    UploadedDocument,
)
from app.domain.grounding import contains
from app.domain.handover import (
    INTERVIEW_KINDS,
    MAX_FOLLOW_UPS,
    DocumentKind,
    HandoverDocument,
    HandoverSentence,
    HandoverTask,
    QuestionKind,
    Section,
    VoiceEditSentenceDraft,
    is_none_answer,
)
from app.infrastructure.ai.claude_client import ClaudeJsonClient
from app.infrastructure.ai.prompts import handover as prompts

logger = logging.getLogger(__name__)

MAX_TASKS = 6
TASK_NAME_MAX_CHARS = 40
PAGE_MAX_CHARS = 3_000  # 프롬프트에 싣는 쪽 하나의 글자 수
DOCUMENTS_MAX_CHARS = 24_000  # 프롬프트에 싣는 문서 전체의 글자 수
EXCERPT_MIN_CHARS = 4
QUESTION_MAX_CHARS = 200
FOLLOW_UP_MAX_CHARS = 150
HISTORY_MAX_CHARS = 400
EARLIER_MAX = 12
# 업무 뽑기는 업무분장표·매뉴얼에서. 둘 다 글자가 없으면 다른 문서도 본다.
TASK_SOURCE_KINDS = (DocumentKind.DUTY_TABLE, DocumentKind.MANUAL)

# 쪽·줄 번호("2쪽", "3번째 줄", "p. 4"): 질문에 넣지 않는다(화면이 짚어 준다)
_POSITION = re.compile(
    r"\d+\s*(?:쪽|페이지|번째\s*(?:줄|문단)|줄|행(?![정사위]))|p\.\s*\d+", re.IGNORECASE
)


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def position_problems(text: str, what: str) -> list[str]:
    found = _POSITION.findall(text)
    if not found:
        return []
    return [
        f"{what}에 쪽·줄 번호({', '.join(found)})를 넣지 마세요. 화면이 문서 위치를 짚어 줍니다"
    ]


def _render_pages(header: str, pages: Sequence[str], budget: int) -> tuple[str, int]:
    lines = [header]
    for number, text in enumerate(pages, start=1):
        if budget <= 0:
            lines.append("(이하 생략)")
            break
        body = text.strip()[: min(PAGE_MAX_CHARS, budget)]
        budget -= len(body)
        lines.append(f"<{number}쪽>\n{body or '(글자 없음)'}")
    return "\n".join(lines), budget


# ── 업무 뽑기 ─────────────────────────────────────────────────────────────


class ClaudeTaskExtractor:
    """`TaskExtractor` 구현. 업무분장표·매뉴얼의 쪽 글자에서 업무 이름 3~6개(헷갈릴 순서).

    쪽 글자가 하나도 없으면(쪽 그림 변환 전·실패) 부르지 않고 빈 목록 — 대역이나 직접 입력으로 간다."""

    def __init__(
        self, client: ClaudeJsonClient, *, model: str, timeout_sec: float | None = None
    ) -> None:
        self._client = client
        self._model = model
        self._timeout = timeout_sec

    async def extract(self, documents: Sequence[UploadedDocument]) -> list[str]:
        with_text = [d for d in documents if any(p.strip() for p in d.page_texts)]
        sources = [d for d in with_text if d.kind in TASK_SOURCE_KINDS] or with_text
        if not sources:
            return []
        parts, budget = [], DOCUMENTS_MAX_CHARS
        for doc in sources:
            part, budget = _render_pages(f"[{doc.name} — {doc.kind.value}]", doc.page_texts, budget)
            parts.append(part)
        data = await self._client.complete_json(
            model=self._model,
            system=prompts.TASKS_SYSTEM,
            user=prompts.TASKS_USER.format(documents="\n\n".join(parts)),
            schema=prompts.TASKS_SCHEMA,
            max_tokens=1_000,
            effort="low",
            timeout_sec=self._timeout,
            purpose="넘겨줘 업무 뽑기",
        )
        names: list[str] = []
        for raw in data.get("tasks") or []:
            name = " ".join(str(raw).split())
            if name and len(name) <= TASK_NAME_MAX_CHARS and name not in names:
                names.append(name)
        return names[:MAX_TASKS]


# ── 질문 만들기 ───────────────────────────────────────────────────────────


def find_anchor(
    documents: Sequence[HandoverDocument], document_id: str, page: int, excerpt: str
) -> AnchorDraft | None:
    """excerpt가 그 문서 그 쪽의 글자에 정말 있으면 짚을 곳. 쪽을 잘못 적었으면 같은 문서의 다른 쪽,
    문서를 잘못 적었으면 다른 문서에서 찾는다. 어디에도 없으면 None(띄어쓰기·따옴표 모양은 무시)."""
    excerpt = " ".join(excerpt.split())
    if len(excerpt) < EXCERPT_MIN_CHARS:
        return None
    ordered = sorted(documents, key=lambda d: d.id != document_id)
    for doc in ordered:
        pages = list(enumerate(doc.page_texts, start=1))
        if doc.id == document_id:
            pages.sort(key=lambda p: p[0] != page)
        for number, text in pages:
            if contains(text, excerpt):
                return AnchorDraft(document_id=doc.id, page=number, excerpt=excerpt)
    return None


def question_problems(prompt: str) -> list[str]:
    problems = [] if prompt else ["질문 문장이 비어 있습니다"]
    if len(prompt) > QUESTION_MAX_CHARS:
        problems.append("질문이 너무 깁니다")
    return problems + position_problems(prompt, "질문")


class ClaudeQuestionWriter:
    """`HandoverQuestionWriter` 구현. 업무마다 한 번씩(동시에) 불러 다섯 유형을 하나씩 만든다.

    짚은 문장(`anchor.excerpt`)이 그 쪽 글자에 없으면 anchor만 None으로 두고 질문은 살린다. 쪽·줄 번호가
    든 질문, 같은 유형의 두 번째 질문은 버린다(빈 자리는 감싸기가 대역으로 채운다). day는 넣지 않는다."""

    def __init__(
        self, client: ClaudeJsonClient, *, model: str, timeout_sec: float | None = None
    ) -> None:
        self._client = client
        self._model = model
        self._timeout = timeout_sec

    async def write(
        self, tasks: Sequence[HandoverTask], documents: Sequence[HandoverDocument]
    ) -> list[HandoverQuestionDraft]:
        ordered = sorted(tasks, key=lambda t: t.order)
        results = await asyncio.gather(
            *(self.write_task(task, ordered, documents) for task in ordered),
            return_exceptions=True,
        )
        drafts: list[HandoverQuestionDraft] = []
        for task, result in zip(ordered, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, Exception):
                    raise result
                logger.warning("넘겨줘 질문 만들기 실패(업무 %s): %s", task.name, result)
                continue
            drafts.extend(result)
        return drafts

    async def write_task(
        self,
        task: HandoverTask,
        tasks: Sequence[HandoverTask],
        documents: Sequence[HandoverDocument],
    ) -> list[HandoverQuestionDraft]:
        others = ", ".join(t.name for t in tasks if t.id != task.id) or "(없음)"
        data = await self._client.complete_json(
            model=self._model,
            system=prompts.QUESTIONS_SYSTEM,
            user=prompts.QUESTIONS_USER.format(
                task=task.name,
                other_tasks=others,
                documents=render_documents(documents),
                problems="",
            ),
            schema=prompts.QUESTIONS_SCHEMA,
            max_tokens=3_000,
            effort="medium",
            timeout_sec=self._timeout,
            purpose="넘겨줘 질문 만들기",
        )
        by_kind: dict[QuestionKind, HandoverQuestionDraft] = {}
        for item in data.get("questions") or []:
            draft = _question_draft(task, item, documents)
            if draft is not None and draft.kind not in by_kind:
                by_kind[draft.kind] = draft
        return [by_kind[k] for k in INTERVIEW_KINDS if k in by_kind]


def render_documents(documents: Sequence[HandoverDocument]) -> str:
    parts, budget = [], DOCUMENTS_MAX_CHARS
    for doc in documents:
        if not any(p.strip() for p in doc.page_texts):
            continue
        part, budget = _render_pages(
            f"[문서 id={doc.id} · {doc.name} · {doc.kind.value}]", doc.page_texts, budget
        )
        parts.append(part)
    return (
        "\n\n".join(parts) or "(문서 글자 없음 — 업무 이름만 보고 묻고, anchor.excerpt는 빈 글로)"
    )


def _question_draft(
    task: HandoverTask, item: Any, documents: Sequence[HandoverDocument]
) -> HandoverQuestionDraft | None:
    if not isinstance(item, dict):
        return None
    try:
        kind = QuestionKind(str(item.get("kind", "")))
    except ValueError:
        return None
    if kind not in INTERVIEW_KINDS:
        return None
    prompt = " ".join(str(item.get("prompt", "")).split())
    problems = question_problems(prompt)
    if problems:
        logger.info("넘겨줘 질문 버림(%s): %s", prompt, problems)
        return None
    anchor = None
    raw = item.get("anchor")
    if isinstance(raw, dict):
        try:
            page = int(raw.get("page") or 0)
        except (TypeError, ValueError):
            page = 0
        anchor = find_anchor(
            documents, str(raw.get("document_id", "")), page, str(raw.get("excerpt", ""))
        )
        if anchor is None and str(raw.get("excerpt", "")).strip():
            logger.info("넘겨줘 질문의 짚은 문장이 문서에 없음: %s", raw.get("excerpt"))
    return HandoverQuestionDraft(task_id=task.id, kind=kind, prompt=prompt, anchor=anchor)


# ── 꼬리질문 ──────────────────────────────────────────────────────────────


def follow_up_problems(request: InterviewRequest, draft: HandoverFollowUpDraft) -> list[str]:
    """코드가 하는 기본 검사: 인용이 직전 답에 글자 그대로, 앞에서 쓴 인용이 아님, 질문이 그 인용을 담음,
    한 번에 하나만 물음(물음표 하나)."""
    last = request.turns[-1].transcript if request.turns else ""
    problems = [] if draft.prompt else ["꼬리질문 문장이 비어 있습니다"]
    if not draft.quote:
        problems.append("인용한 표현(quoted_phrase)이 비어 있습니다")
    elif draft.quote not in last:
        problems.append(
            f"인용한 표현 '{draft.quote}'이(가) 직전 답에 글자 그대로 없습니다. 직전 답에서 그대로 옮기세요"
        )
    elif any(t.quote == draft.quote for t in request.turns):
        problems.append(f"'{draft.quote}'은(는) 앞 꼬리질문이 이미 인용했습니다")
    elif draft.prompt and draft.quote not in draft.prompt:
        problems.append("꼬리질문 문장이 인용한 표현을 그대로 담고 있지 않습니다")
    if len(draft.prompt) > FOLLOW_UP_MAX_CHARS:
        problems.append("꼬리질문이 너무 깁니다. 한두 문장으로 줄이세요")
    if draft.prompt.count("?") + draft.prompt.count("？") > 1:
        problems.append("꼬리질문이 한 번에 둘 이상을 묻습니다. 물음표 하나로 하나만 물으세요")
    return problems + position_problems(draft.prompt, "꼬리질문")


def follow_up_context(request: InterviewRequest) -> tuple[str, ...]:
    """꼬리질문 속 사실을 대조할 글: 짚은 문장·그 쪽 글자·본 질문·이 질문의 문답·같은 업무의 앞선 답."""
    texts = (
        request.anchor_excerpt,
        request.anchor_page_text,
        request.question_prompt,
        *(text for t in request.turns for text in (t.prompt, t.transcript)),
        *request.earlier_answers,
    )
    return tuple(t for t in texts if t)


class ClaudeInterviewFollowUp:
    """`InterviewFollowUp` 구현(SPEC 6-2). 구체적인 답·"없어요"류·이미 2번 물었으면 None.

    `follow_up`은 기본 검사(`follow_up_problems`)를 통과한 것만 돌려준다(못 통과하면 None)."""

    def __init__(
        self, client: ClaudeJsonClient, *, model: str, timeout_sec: float | None = None
    ) -> None:
        self._client = client
        self._model = model
        self._timeout = timeout_sec

    async def follow_up(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        draft = await self.propose(request)
        if draft is None:
            return None
        problems = follow_up_problems(request, draft)
        if problems:
            logger.info("넘겨줘 꼬리질문 버림: %s", problems)
            return None
        return draft

    async def propose(
        self,
        request: InterviewRequest,
        problems: Sequence[str] = (),
        *,
        timeout_sec: float | None = None,
    ) -> HandoverFollowUpDraft | None:
        """모델이 더 물을 게 없다고 보면 None. 아니면 검사 전의 꼬리질문."""
        if not request.turns or len(request.turns) - 1 >= MAX_FOLLOW_UPS:
            return None
        last = request.turns[-1]
        if is_none_answer(last.transcript):
            return None
        kind = request.kind.value
        history = "\n".join(
            f"- [{i}] Q: {_clip(t.prompt, HISTORY_MAX_CHARS)}\n  A: {_clip(t.transcript, HISTORY_MAX_CHARS)}"
            for i, t in enumerate(request.turns[:-1])
        )
        earlier = "\n".join(
            f"- {_clip(a, HISTORY_MAX_CHARS)}" for a in request.earlier_answers[-EARLIER_MAX:]
        )
        used = ", ".join(f"'{t.quote}'" for t in request.turns if t.quote)
        data = await self._client.complete_json(
            model=self._model,
            system=prompts.FOLLOW_UP_SYSTEM,
            user=prompts.FOLLOW_UP_USER.format(
                task=request.task_name,
                kind=prompts.KIND_LABELS.get(kind, kind),
                target=prompts.KIND_TARGETS.get(kind, "구체적인 조건·사례"),
                excerpt=request.anchor_excerpt or "(없음)",
                page_text=_clip(request.anchor_page_text, PAGE_MAX_CHARS) or "(없음)",
                earlier=earlier or "(없음)",
                history=history or "(없음 — 직전 질문이 본 질문입니다)",
                last_prompt=last.prompt,
                last_answer=last.transcript,
                used=used or "(없음)",
                problems=_retry(problems),
            ),
            schema=prompts.FOLLOW_UP_SCHEMA,
            max_tokens=600,
            effort="low",
            timeout_sec=timeout_sec or self._timeout,
            purpose="넘겨줘 꼬리질문#2" if problems else "넘겨줘 꼬리질문",
            fast=True,  # 전임자가 기다린다: 재시도 없이, 빠른 차선으로
        )
        if not data.get("need_follow_up"):
            return None
        return HandoverFollowUpDraft(
            prompt=" ".join(str(data.get("prompt", "")).split()),
            quote=str(data.get("quoted_phrase", "")).strip(),
        )


def _retry(problems: Sequence[str]) -> str:
    if not problems:
        return ""
    return prompts.RETRY.format(problems="\n".join(f"- {p}" for p in problems))


# ── 인수인계서 정리 ───────────────────────────────────────────────────────


def sentence_problems(request: InterviewRequest, draft: SentenceDraft) -> list[str]:
    """코드가 하는 기본 검사: 근거 인용이 그 턴 답에 글자 그대로, 이번 답(마지막 턴)을 근거로 가짐."""
    head = f"문장 '{_clip(draft.text, 60)}': "
    if not draft.text.strip():
        return ["문장이 비어 있습니다"]
    if not draft.basis:
        return [head + "근거(basis)가 없습니다"]
    problems = []
    last = len(request.turns) - 1
    for basis in draft.basis:
        if not 0 <= basis.turn <= last:
            problems.append(head + f"턴 {basis.turn}은(는) 없습니다(0~{last})")
        elif not basis.quote or basis.quote not in request.turns[basis.turn].transcript:
            problems.append(
                head + f"근거 '{_clip(basis.quote, 40)}'이(가) 턴 {basis.turn}의 답에 글자 그대로 "
                "없습니다. 답에서 그대로 옮기세요"
            )
    if not problems and all(b.turn != last for b in draft.basis):
        problems.append(
            head + f"이번 답(턴 {last})을 근거로 하지 않습니다 — 앞 턴은 이미 정리됐습니다"
        )
    return problems


def basis_texts(request: InterviewRequest, draft: SentenceDraft) -> tuple[str, ...]:
    """문장 속 사실을 대조할 답: 근거로 든 턴들의 답 전체."""
    turns = sorted({b.turn for b in draft.basis if 0 <= b.turn < len(request.turns)})
    return tuple(request.turns[i].transcript for i in turns)


def document_texts(request: InterviewRequest) -> tuple[str, ...]:
    return tuple(t for t in (request.anchor_excerpt, request.anchor_page_text) if t)


class ClaudeHandoverSummarizer:
    """`HandoverSummarizer` 구현. 방금 답(마지막 턴)을 그 업무의 다섯 칸 문장으로.

    `summarize`는 기본 검사(`sentence_problems`)를 통과한 문장만 돌려준다."""

    def __init__(
        self, client: ClaudeJsonClient, *, model: str, timeout_sec: float | None = None
    ) -> None:
        self._client = client
        self._model = model
        self._timeout = timeout_sec

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]:
        drafts = await self.propose(request)
        kept = []
        for draft in drafts:
            problems = sentence_problems(request, draft)
            if problems:
                logger.info("넘겨줘 정리 문장 버림: %s", problems)
            else:
                kept.append(draft)
        return kept

    async def propose(
        self,
        request: InterviewRequest,
        problems: Sequence[str] = (),
        *,
        timeout_sec: float | None = None,
    ) -> list[SentenceDraft]:
        if not request.turns:
            return []
        index = len(request.turns) - 1
        last = request.turns[-1]
        history = "\n".join(
            f"[턴 {i}] 질문: {t.prompt}\n답: {t.transcript}"
            for i, t in enumerate(request.turns[:-1])
        )
        kind = request.kind.value
        data = await self._client.complete_json(
            model=self._model,
            system=prompts.SUMMARY_SYSTEM,
            user=prompts.SUMMARY_USER.format(
                task=request.task_name,
                kind=prompts.KIND_LABELS.get(kind, kind),
                question=request.question_prompt,
                excerpt=request.anchor_excerpt or "(없음)",
                history=history or "(없음 — 이번 답이 첫 답입니다)",
                index=index,
                last_prompt=last.prompt,
                last_answer=last.transcript,
                problems=_retry(problems),
            ),
            schema=prompts.SUMMARY_SCHEMA,
            max_tokens=2_000,
            effort="low",
            timeout_sec=timeout_sec or self._timeout,
            purpose="넘겨줘 정리#2" if problems else "넘겨줘 정리",
            fast=True,  # 답한 사람이 기다린다
        )
        drafts = []
        for item in data.get("sentences") or []:
            draft = _sentence_draft(item)
            if draft is not None:
                drafts.append(draft)
        return drafts


def _sentence_draft(item: Any) -> SentenceDraft | None:
    if not isinstance(item, dict):
        return None
    try:
        section = Section(str(item.get("section", "")))
    except ValueError:
        return None
    basis = []
    for raw in item.get("basis") or []:
        if not isinstance(raw, dict):
            continue
        try:
            turn = int(raw["turn"])
        except (KeyError, TypeError, ValueError):
            continue
        basis.append(BasisDraft(turn=turn, quote=str(raw.get("quote", "")).strip()))
    text = " ".join(str(item.get("text", "")).split())
    return SentenceDraft(section=section, text=text, basis=tuple(basis))


# ── 후임자 답 ─────────────────────────────────────────────────────────────

SUCCESSOR_MAX_CHARS = 6_000  # 프롬프트에 싣는 인수인계서 문장 전체의 글자 수


class ClaudeSuccessorAnswerer:
    """`SuccessorAnswerer` 구현. 주어진 인수인계서 문장에서만 답하고, 사용한 문장 id를 함께 돌려준다.

    모델이 없는 id를 내면 그 id는 버린다. 남은 근거가 없거나 answer가 null이면 None(넘긴다)."""

    def __init__(
        self, client: ClaudeJsonClient, *, model: str, timeout_sec: float | None = None
    ) -> None:
        self._client = client
        self._model = model
        self._timeout = timeout_sec

    async def answer(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None:
        if not sentences:
            return None
        sentence_map = {s.id: s for s in sentences}
        budget = SUCCESSOR_MAX_CHARS
        lines = []
        for s in sentences:
            line = f"[id={s.id}] ({s.task_name} / {s.section.value}) {s.text}"
            if budget <= 0:
                break
            lines.append(line[:budget])
            budget -= len(line)
        data = await self._client.complete_json(
            model=self._model,
            system=prompts.SUCCESSOR_SYSTEM,
            user=prompts.SUCCESSOR_USER.format(
                question=question,
                sentences="\n".join(lines),
            ),
            schema=prompts.SUCCESSOR_SCHEMA,
            max_tokens=600,
            effort="low",
            timeout_sec=self._timeout,
            purpose="넘겨줘 후임자 답",
            fast=True,
        )
        raw_answer = data.get("answer")
        if not raw_answer:
            return None
        raw_ids = data.get("sentence_ids") or []
        valid_ids = tuple(sid for sid in raw_ids if isinstance(sid, str) and sid in sentence_map)
        if not valid_ids:
            logger.info("넘겨줘 후임자 답: 근거 문장 id가 하나도 맞지 않아 넘김")
            return None
        return SuccessorReply(answer=str(raw_answer), sentence_ids=valid_ids)


# ── 말로 고치기 ───────────────────────────────────────────────────────────


class ClaudeVoiceEditor:
    """`HandoverVoiceEditor` 구현. 선택 문장을 고치는 말에 따라 다시 쓴다.

    `rewrite`는 AI가 `after` 목록을 돌려 주며, Section 값이 맞지 않으면 원래 첫 번째 문장의 section을 쓴다."""

    def __init__(
        self, client: ClaudeJsonClient, *, model: str, timeout_sec: float | None = None
    ) -> None:
        self._client = client
        self._model = model
        self._timeout = timeout_sec

    async def rewrite(
        self,
        task_name: str,
        sentences: list[HandoverSentence],
        answer_transcripts: list[str],
        instruction: str,
    ) -> list[VoiceEditSentenceDraft] | None:
        sentence_lines = "\n".join(f"[id={s.id}] ({s.section.value}) {s.text}" for s in sentences)
        transcripts_text = "\n".join(f"- {t}" for t in answer_transcripts)
        data = await self._client.complete_json(
            model=self._model,
            system=prompts.VOICE_EDIT_SYSTEM,
            user=prompts.VOICE_EDIT_USER.format(
                task_name=task_name,
                sentences=sentence_lines,
                transcripts=transcripts_text or "(없음)",
                instruction=instruction,
                problems="",
            ),
            schema=prompts.VOICE_EDIT_SCHEMA,
            max_tokens=1_000,
            effort="low",
            timeout_sec=self._timeout,
            purpose="넘겨줘 말로 고치기",
            fast=True,
        )
        raw_after = data.get("after")
        if not isinstance(raw_after, list):
            return None
        result: list[VoiceEditSentenceDraft] = []
        for item in raw_after:
            if not isinstance(item, dict):
                continue
            section_str = str(item.get("section", "")).strip()
            text = " ".join(str(item.get("text", "")).split())
            # section 값이 맞지 않으면 원래 첫 번째 문장의 section 사용
            try:
                Section(section_str)
            except ValueError:
                section_str = sentences[0].section.value if sentences else "procedure"
            result.append(VoiceEditSentenceDraft(section=section_str, text=text))
        if not result:
            return None
        return result
