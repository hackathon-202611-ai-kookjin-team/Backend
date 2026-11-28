"""넘겨줘 대역 전환 감싸기: 실제 구현을 시간 제한으로 부르고, 시간 초과·실패·빈 결과면 대본 대역으로(정리의 빈 결과는
`FallbackHandoverSummarizer` 설명대로 답에 내용이 있어 보일 때만).

포트마다 하나씩이다(업무 뽑기·질문 만들기·꼬리질문·정리). 꼬리질문·정리는 근거 검사 함수(`validate`)를
받는다. 검사에 걸리면 문제 목록을 프롬프트에 넣어 **한 번** 다시 만들고, 또 걸리거나 제한 시간의 절반이
지났으면 대역으로 넘어간다(SPEC 6-2). 대역으로 넘어가도 화면
흐름은 같다.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Protocol

from app.application.handover_ports import (
    DocumentSentence,
    HandoverFollowUpDraft,
    HandoverQuestionDraft,
    HandoverQuestionWriter,
    HandoverSummarizer,
    HandoverVoiceEditor,
    InterviewFollowUp,
    InterviewRequest,
    SentenceDraft,
    SuccessorAnswerer,
    SuccessorReply,
    TaskExtractor,
    UploadedDocument,
)
from app.domain.handover import (
    INTERVIEW_KINDS,
    HandoverDocument,
    HandoverSentence,
    HandoverTask,
    VoiceEditSentenceDraft,
    looks_substantive,
)
from app.infrastructure.ai.claude_handover import (
    basis_texts,
    document_texts,
    follow_up_context,
    follow_up_problems,
    sentence_problems,
)

logger = logging.getLogger(__name__)

FollowUpValidator = Callable[[str, str, str, Sequence[str]], list[str]]
"""꼬리질문 근거 검사 `(prompt, quote, last_answer, context_texts) -> 문제 목록`(`app/domain/grounding.py`)."""
SentenceValidator = Callable[[str, Sequence[str], Sequence[str]], list[str]]
"""정리 문장 하나의 근거 검사 `(text, basis_texts, document_texts) -> 문제 목록`(`app/domain/grounding.py`)."""
QuestionValidator = Callable[[str, str, str], list[str]]
"""질문 근거 검사 `(prompt, anchor_excerpt, page_text) -> 문제 목록`(`app/domain/grounding.py`)."""

MIN_CALL_SEC = 0.5  # 다시 만들 때 남은 시간이 이보다 적어도 이만큼은 준다(바깥 시간 제한이 끊는다)


class _RejectedError(Exception):
    """다시 만들어도 검사에 걸렸다."""


class FollowUpDrafter(Protocol):
    async def propose(
        self,
        request: InterviewRequest,
        problems: Sequence[str] = (),
        *,
        timeout_sec: float | None = None,
    ) -> HandoverFollowUpDraft | None: ...


class SummaryDrafter(Protocol):
    async def propose(
        self,
        request: InterviewRequest,
        problems: Sequence[str] = (),
        *,
        timeout_sec: float | None = None,
    ) -> list[SentenceDraft]: ...


def _why(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return "시간 초과"
    return f"{exc.__class__.__name__}: {exc}"


class FallbackTaskExtractor:
    """`TaskExtractor`: 실제 구현이 시간 안에 업무를 하나라도 내면 그것, 아니면 대역."""

    def __init__(self, live: TaskExtractor, fallback: TaskExtractor, *, timeout_sec: float) -> None:
        self._live = live
        self._fallback = fallback
        self._timeout = timeout_sec

    async def extract(self, documents: Sequence[UploadedDocument]) -> list[str]:
        try:
            names = await asyncio.wait_for(self._live.extract(documents), self._timeout)
        except Exception as exc:
            logger.warning("넘겨줘 업무 뽑기 실패(%s) → 대본 대역", _why(exc))
            names = []
        if names:
            return names
        logger.info("넘겨줘 업무 뽑기: 실제 AI가 업무를 내지 않아 대본 대역으로")
        return await self._fallback.extract(documents)


class FallbackQuestionWriter:
    """`HandoverQuestionWriter`: 실제 구현의 질문을 쓰고, 빠진 (업무, 유형) 자리만 대역 질문으로 채운다.

    실제 구현이 시간 초과·실패·빈 결과면 전부 대역(대역의 day도 그대로). 섞을 때는 day를 지워 유스케이스가
    날짜를 나누게 한다. 순서는 업무 중요도 → 유형(예외·사람·일정·실수·실무).
    `validate`가 있으면 질문마다 근거 검사를 하고, 걸린 질문은 버려 "빠진 자리" 로직이 대역으로 채운다."""

    def __init__(
        self,
        live: HandoverQuestionWriter,
        fallback: HandoverQuestionWriter,
        *,
        timeout_sec: float,
        validate: QuestionValidator | None = None,
    ) -> None:
        self._live = live
        self._fallback = fallback
        self._timeout = timeout_sec
        self._validate = validate

    def _page_text(
        self, draft: HandoverQuestionDraft, documents: Sequence[HandoverDocument]
    ) -> str:
        if draft.anchor is None:
            return ""
        doc = next((d for d in documents if d.id == draft.anchor.document_id), None)
        if doc is None:
            return ""
        idx = draft.anchor.page - 1
        if 0 <= idx < len(doc.page_texts):
            return doc.page_texts[idx]
        return ""

    async def write(
        self, tasks: Sequence[HandoverTask], documents: Sequence[HandoverDocument]
    ) -> list[HandoverQuestionDraft]:
        try:
            drafts = await asyncio.wait_for(self._live.write(tasks, documents), self._timeout)
        except Exception as exc:
            logger.warning("넘겨줘 질문 만들기 실패(%s) → 대본 대역", _why(exc))
            drafts = []
        if not drafts:
            return await self._fallback.write(tasks, documents)
        drafts = [replace(d, day=None) for d in drafts]
        if self._validate is not None:
            passed = []
            for d in drafts:
                excerpt = d.anchor.excerpt if d.anchor else ""
                page_text = self._page_text(d, documents)
                problems = self._validate(d.prompt, excerpt, page_text)
                if problems:
                    logger.info("넘겨줘 질문 근거 검사에 걸려 버림: %s", problems)
                else:
                    passed.append(d)
            drafts = passed
        have = {(d.task_id, d.kind) for d in drafts}
        missing = {(t.id, k) for t in tasks for k in INTERVIEW_KINDS} - have
        if missing:
            logger.info("넘겨줘 질문 만들기: 빠진 %d자리를 대본 대역으로 채움", len(missing))
            for spare in await self._fallback.write(tasks, documents):
                key = (spare.task_id, spare.kind)
                if key in missing:
                    drafts.append(replace(spare, day=None))
                    missing.discard(key)
        rank = {t.id: i for i, t in enumerate(sorted(tasks, key=lambda t: t.order))}
        kinds = {k: i for i, k in enumerate(INTERVIEW_KINDS)}
        return sorted(
            drafts, key=lambda d: (rank.get(d.task_id, len(rank)), kinds.get(d.kind, len(kinds)))
        )


class FallbackInterviewFollowUp:
    """`InterviewFollowUp`: 실제 꼬리질문 → 기본 검사 + `validate` → 걸리면 한 번 다시 → 그래도면 대역.

    실제 구현이 "더 물을 게 없다"(None)고 하면 그대로 None이다(대역으로 넘어가지 않는다)."""

    def __init__(
        self,
        live: FollowUpDrafter,
        fallback: InterviewFollowUp,
        *,
        timeout_sec: float,
        validate: FollowUpValidator | None = None,
    ) -> None:
        self._live = live
        self._fallback = fallback
        self._timeout = timeout_sec
        self._validate = validate

    async def follow_up(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        try:
            return await asyncio.wait_for(self._attempts(request), self._timeout)
        except Exception as exc:
            logger.warning("넘겨줘 꼬리질문 실패(%s) → 대본 대역", _why(exc))
        return await self._fallback.follow_up(request)

    def problems(self, request: InterviewRequest, draft: HandoverFollowUpDraft) -> list[str]:
        problems = follow_up_problems(request, draft)
        if not problems and self._validate is not None:
            last = request.turns[-1].transcript
            problems = self._validate(draft.prompt, draft.quote, last, follow_up_context(request))
        return problems

    async def _attempts(self, request: InterviewRequest) -> HandoverFollowUpDraft | None:
        started = time.monotonic()
        problems: list[str] = []
        for _ in range(2):
            remaining = self._timeout - (time.monotonic() - started)
            draft = await self._live.propose(
                request, problems, timeout_sec=max(remaining, MIN_CALL_SEC)
            )
            if draft is None:
                return None
            problems = self.problems(request, draft)
            if not problems:
                return draft
            logger.info("넘겨줘 꼬리질문 검사에 걸림: %s", problems)
            if time.monotonic() - started > self._timeout / 2:
                break
        raise _RejectedError("; ".join(problems))


class FallbackHandoverSummarizer:
    """`HandoverSummarizer`: 실제 정리 → 문장마다 기본 검사 + `validate` → 하나라도 걸리면 한 번 다시
    → 그래도면 대역(대본 문장이나 답 원문 `raw`). 시간 초과·예외도 대역.

    실제 호출이 성공했는데 빈 목록이면("남길 게 없다") 그대로 믿고 빈 목록을 돌려준다("네 그게 다예요"
    같은 답을 원문으로 남기지 않는다). 다만 방금 답(`request.turns[-1].transcript`)이 내용 있어 보이면
    — 숫자가 있거나, 부서·직책 이름(…과·…팀·…센터, 주무관·팀장·과장 …)이 있거나, 공백·문장부호를 뺀
    길이가 40자를 넘으면(`looks_substantive`) — 노하우를 버리지 않도록 대역으로 넘긴다."""

    def __init__(
        self,
        live: SummaryDrafter,
        fallback: HandoverSummarizer,
        *,
        timeout_sec: float,
        validate: SentenceValidator | None = None,
    ) -> None:
        self._live = live
        self._fallback = fallback
        self._timeout = timeout_sec
        self._validate = validate

    async def summarize(self, request: InterviewRequest) -> list[SentenceDraft]:
        try:
            drafts = await asyncio.wait_for(self._attempts(request), self._timeout)
        except Exception as exc:
            logger.warning("넘겨줘 정리 실패(%s) → 대본 대역", _why(exc))
            return await self._fallback.summarize(request)
        if drafts:
            return drafts
        last = request.turns[-1].transcript if request.turns else ""
        if not looks_substantive(last):
            return []
        logger.info("넘겨줘 정리: 실제 AI가 빈 목록을 냈지만 답에 내용이 있어 대본 대역으로")
        return await self._fallback.summarize(request)

    def problems(self, request: InterviewRequest, drafts: Sequence[SentenceDraft]) -> list[str]:
        problems: list[str] = []
        documents = document_texts(request)
        for draft in drafts:
            found = sentence_problems(request, draft)
            if not found and self._validate is not None:
                found = [
                    f"문장 '{draft.text}': {p}"
                    for p in self._validate(draft.text, basis_texts(request, draft), documents)
                ]
            problems.extend(found)
        return problems

    async def _attempts(self, request: InterviewRequest) -> list[SentenceDraft]:
        started = time.monotonic()
        problems: list[str] = []
        for _ in range(2):
            remaining = self._timeout - (time.monotonic() - started)
            drafts = await self._live.propose(
                request, problems, timeout_sec=max(remaining, MIN_CALL_SEC)
            )
            if not drafts:
                return []
            problems = self.problems(request, drafts)
            if not problems:
                return drafts
            logger.info("넘겨줘 정리 검사에 걸림: %s", problems)
            if time.monotonic() - started > self._timeout / 2:
                break
        raise _RejectedError("; ".join(problems))


SuccessorValidator = Callable[[str, Sequence[str]], list[str]]
"""후임자 답 근거 검사 `(answer, sentence_texts) -> 문제 목록`(`app/domain/grounding.py`)."""


class SuccessorAnswererDrafter(Protocol):
    async def answer(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None: ...


class FallbackSuccessorAnswerer:
    """`SuccessorAnswerer`: 실제 Claude 답 → `validate` 근거 검사 → 걸리면 한 번 다시 → 그래도면 대역.

    실제 답이 None(문장으로 답할 수 없음)이면 그대로 None — 대역으로 넘기지 않는다(지어내지 않음).
    시간 초과·예외 → 대역."""

    def __init__(
        self,
        live: SuccessorAnswererDrafter,
        fallback: SuccessorAnswerer,
        *,
        timeout_sec: float,
        validate: SuccessorValidator | None = None,
    ) -> None:
        self._live = live
        self._fallback = fallback
        self._timeout = timeout_sec
        self._validate = validate

    async def answer(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None:
        try:
            return await asyncio.wait_for(self._attempt(question, sentences), self._timeout)
        except _RejectedError:
            pass
        except Exception as exc:
            logger.warning("넘겨줘 후임자 답 실패(%s) → 대본 대역", _why(exc))
        return await self._fallback.answer(question, sentences)

    async def _attempt(
        self, question: str, sentences: Sequence[DocumentSentence]
    ) -> SuccessorReply | None:
        started = time.monotonic()
        reply = await self._live.answer(question, sentences)
        if reply is None:
            return None
        if self._validate is None:
            return reply
        sentence_texts = [s.text for s in sentences if s.id in set(reply.sentence_ids)]
        problems = self._validate(reply.answer, sentence_texts)
        if not problems:
            return reply
        logger.info("넘겨줘 후임자 답 검사에 걸림: %s", problems)
        if time.monotonic() - started > self._timeout / 2:
            raise _RejectedError("; ".join(problems))
        reply2 = await self._live.answer(question, sentences)
        if reply2 is None:
            return None
        sentence_texts2 = [s.text for s in sentences if s.id in set(reply2.sentence_ids)]
        problems2 = self._validate(reply2.answer, sentence_texts2)
        if not problems2:
            return reply2
        raise _RejectedError("; ".join(problems2))


# ── 말로 고치기 대역 ──────────────────────────────────────────────────────

# "A(이/가) 아니라 B", "A 말고 B", "A를 B로 바꿔" 단순 치환 패턴
# A·B는 낱말 하나(띄어쓰기 없는 덩어리). B 뒤의 조사·끝말(로·으로·이야·야·예요·이고…)은 떼어 낸다.
_SUBST_END = r"(?:으로|로|이야|야|이에요|예요|입니다|이고|고|요)?(?=\s|$|[.,!?~])"
_SUBST_PATTERNS = [
    re.compile(r"(\S+?)(?:이|가)?\s*아니라\s*(\S+?)" + _SUBST_END),
    re.compile(r"(\S+?)(?:은|는|을|를)?\s*말고\s*(\S+?)" + _SUBST_END),
    re.compile(r"(\S+?)(?:을|를)\s*(\S+?)(?:으로|로)\s*바꿔"),
]


_JOSA_PAIRS = {
    "이": ("이", "가"),
    "가": ("이", "가"),
    "을": ("을", "를"),
    "를": ("을", "를"),
    "은": ("은", "는"),
    "는": ("은", "는"),
    "과": ("과", "와"),
    "와": ("과", "와"),
}
_JOSA_END = " \t\n.,!?~)"


def _has_batchim(word: str) -> bool:
    last = word[-1] if word else ""
    return "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 != 0


def _ends_with_rieul(word: str) -> bool:
    last = word[-1] if word else ""
    return "가" <= last <= "힣" and (ord(last) - 0xAC00) % 28 == 8


def _swap_word(text: str, a: str, b: str) -> str:
    """text의 첫 a를 b로 바꾸고, 바로 뒤 조사(이/가·을/를·은/는·과/와·으로/로)를 b에 맞춘다."""
    i = text.index(a)
    rest = text[i + len(a) :]
    for long, short in (("으로", "로"),):
        for josa in (long, short):
            if rest.startswith(josa) and (len(rest) == len(josa) or rest[len(josa)] in _JOSA_END):
                fit = short if (not _has_batchim(b) or _ends_with_rieul(b)) else long
                return text[:i] + b + fit + rest[len(josa) :]
    if rest[:1] in _JOSA_PAIRS and (len(rest) == 1 or rest[1] in _JOSA_END):
        with_b, without_b = _JOSA_PAIRS[rest[0]]
        fit = with_b if _has_batchim(b) else without_b
        return text[:i] + b + fit + rest[1:]
    return text[:i] + b + rest


def _simple_substitute(text: str, instruction: str) -> str | None:
    """단순 치환 패턴으로 A→B 교체. 패턴이 맞지 않거나 A가 없으면 None."""
    for pattern in _SUBST_PATTERNS:
        m = pattern.search(instruction)
        if m:
            a, b = m.group(1).strip(), m.group(2).strip()
            if a and b and a != b and a in text:
                return _swap_word(text, a, b)
    return None


class ScriptedVoiceEditor:
    """`HandoverVoiceEditor` 대본 대역: 단순 치환 패턴으로 A→B 교체.
    패턴이 맞지 않으면 원래 문장 그대로 + `fallback=True` 신호(None 반환)."""

    async def rewrite(
        self,
        task_name: str,
        sentences: list[HandoverSentence],
        answer_transcripts: list[str],
        instruction: str,
    ) -> list[VoiceEditSentenceDraft] | None:
        # 고친 말만 본다. 근거 답을 이어 붙이면 B가 답 글까지 넘어가 문장이 망가진다.
        result = []
        changed = False
        for s in sentences:
            new_text = _simple_substitute(s.text, instruction)
            if new_text is not None:
                result.append(VoiceEditSentenceDraft(section=s.section.value, text=new_text))
                changed = True
            else:
                result.append(VoiceEditSentenceDraft(section=s.section.value, text=s.text))
        return result if changed else None


class VoiceEditorDrafter(Protocol):
    async def rewrite(
        self,
        task_name: str,
        sentences: list[HandoverSentence],
        answer_transcripts: list[str],
        instruction: str,
    ) -> list[VoiceEditSentenceDraft] | None: ...


class FallbackVoiceEditor:
    """`HandoverVoiceEditor`: 실제 AI 고치기 → 근거 검사 → 걸리면 한 번 다시 → 그래도면 대역.
    실제 AI가 None이면 대역(단순 치환). 시간 초과·예외 → 대역."""

    def __init__(
        self,
        live: VoiceEditorDrafter,
        fallback: HandoverVoiceEditor,
        *,
        timeout_sec: float,
        validate: Callable[[str, Sequence[str], Sequence[str]], list[str]] | None = None,
    ) -> None:
        self._live = live
        self._fallback = fallback
        self._timeout = timeout_sec
        self._validate = validate

    async def rewrite(
        self,
        task_name: str,
        sentences: list[HandoverSentence],
        answer_transcripts: list[str],
        instruction: str,
    ) -> list[VoiceEditSentenceDraft] | None:
        try:
            result = await asyncio.wait_for(
                self._attempt(task_name, sentences, answer_transcripts, instruction),
                self._timeout,
            )
        except _RejectedError:
            result = None
        except Exception as exc:
            logger.warning("넘겨줘 말로 고치기 실패(%s) → 대본 대역", _why(exc))
            result = None
        if result is not None:
            return result
        return await self._fallback.rewrite(task_name, sentences, answer_transcripts, instruction)

    async def _attempt(
        self,
        task_name: str,
        sentences: list[HandoverSentence],
        answer_transcripts: list[str],
        instruction: str,
    ) -> list[VoiceEditSentenceDraft] | None:
        started = time.monotonic()
        problems: list[str] = []
        all_sources = [s.text for s in sentences] + answer_transcripts + [instruction]
        for _ in range(2):
            result = await self._live.rewrite(task_name, sentences, answer_transcripts, instruction)
            if result is None:
                return None
            if self._validate is not None:
                new_problems: list[str] = []
                for draft in result:
                    new_problems.extend(
                        self._validate(draft.text, [instruction, *answer_transcripts], all_sources)
                    )
                if new_problems:
                    logger.info("넘겨줘 말로 고치기 검사에 걸림: %s", new_problems)
                    problems = new_problems
                    if time.monotonic() - started > self._timeout / 2:
                        raise _RejectedError("; ".join(problems))
                    continue
            return result
        raise _RejectedError("; ".join(problems))
