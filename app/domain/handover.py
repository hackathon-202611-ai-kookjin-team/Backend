"""넘겨줘 — 인수인계 도메인: 발령일·업무·계획·질문·답·문장·승인 (API.md §8, SPEC §6).

외부 의존이 없다. 날짜는 기관 현지 날짜(`date`)로 다루고, "오늘"은 실제 날짜에 시연용으로 넘긴 날 수
(`day_offset`)를 더한 값이다. 저장되는 데이터클래스의 필드에는 모두 기본값을 둔다(옛 파일을 읽을 수 있게).
"""

from __future__ import annotations

import math
import re
import secrets
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum

from app.domain.errors import (
    DomainError,
    InvalidTransitionError,
    QuestionNotFoundError,
    TurnNotFoundError,
)
from app.domain.grounding import extract_organizations, extract_titles

PREVIEW_DAYS = 3  # 완성일 = 발령일 − 3일. 그 뒤 3일은 후임자 미리보기
MIN_DAYS_BEFORE_DEPARTURE = PREVIEW_DAYS + 1  # 인터뷰할 날이 하루라도 있어야 한다
MAX_FOLLOW_UPS = 2  # 꼬리질문은 질문당 최대 2개
MIN_PER_DAY, MAX_PER_DAY = 1, 10
DEFAULT_PER_DAY = 4
MAX_TITLE_LENGTH = 100
MINUTES_PER_QUESTION = 2  # 오늘 몫 예상 시간(`estimated_minutes`)


# ── 값 ────────────────────────────────────────────────────────────────────


class Phase(StrEnum):
    SETUP = "setup"
    INTERVIEW = "interview"
    REVIEW = "review"
    PREVIEW = "preview"
    MOVED = "moved"


class DocumentKind(StrEnum):
    DUTY_TABLE = "duty_table"
    MANUAL = "manual"
    PREVIOUS_HANDOVER = "previous_handover"
    MEMO_LIST = "memo_list"
    COMPLAINT_LOG = "complaint_log"
    LAW = "law"
    OTHER = "other"


class DocumentStatus(StrEnum):
    READY = "ready"
    FAILED = "failed"


class TasksStatus(StrEnum):
    READY = "ready"
    FAILED = "failed"


class TaskSource(StrEnum):
    DOCUMENT = "document"
    MANUAL = "manual"


class QuestionKind(StrEnum):
    EXCEPTION = "exception"
    PEOPLE = "people"
    SCHEDULE = "schedule"
    MISTAKE = "mistake"
    PRACTICE = "practice"
    REASK = "reask"
    SUCCESSOR = "successor"


INTERVIEW_KINDS: tuple[QuestionKind, ...] = (
    QuestionKind.EXCEPTION,
    QuestionKind.PEOPLE,
    QuestionKind.SCHEDULE,
    QuestionKind.MISTAKE,
    QuestionKind.PRACTICE,
)


class QuestionStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    SKIPPED = "skipped"
    NOT_APPLICABLE = "not_applicable"


OPEN_STATUSES = frozenset({QuestionStatus.PENDING, QuestionStatus.SKIPPED})
DONE_STATUSES = frozenset({QuestionStatus.ANSWERED, QuestionStatus.NOT_APPLICABLE})


class TurnKind(StrEnum):
    MAIN = "main"
    FOLLOW_UP = "follow_up"


class Section(StrEnum):
    PROCEDURE = "procedure"
    EXCEPTIONS = "exceptions"
    PEOPLE = "people"
    SCHEDULE = "schedule"
    MISTAKES = "mistakes"


SECTIONS: tuple[Section, ...] = tuple(Section)

_SECTION_FOR_KIND = {
    QuestionKind.EXCEPTION: Section.EXCEPTIONS,
    QuestionKind.PEOPLE: Section.PEOPLE,
    QuestionKind.SCHEDULE: Section.SCHEDULE,
    QuestionKind.MISTAKE: Section.MISTAKES,
    QuestionKind.PRACTICE: Section.PROCEDURE,
}


def section_for(kind: QuestionKind) -> Section:
    """질문 유형이 채우는 인수인계서 칸. 다시 묻기·후임자 질문은 절차 칸."""
    return _SECTION_FOR_KIND.get(kind, Section.PROCEDURE)


class Role(StrEnum):
    OWNER = "owner"
    SUCCESSOR = "successor"


# ── 오류 ──────────────────────────────────────────────────────────────────


class HandoverNotFoundError(DomainError):
    """인수인계가 없다."""


class HandoverUnauthorizedError(DomainError):
    """토큰이 없다."""


class HandoverForbiddenError(DomainError):
    """다른 인수인계의 토큰이거나, 후임자 토큰으로 전임자 경로를 열었다."""


class DemoOnlyError(DomainError):
    """시연용이 아닌 인수인계에서 다음 날로 넘기기."""


class SentenceNotFoundError(DomainError):
    """인수인계서에 없는 문장."""


class AlreadyStartedError(DomainError):
    """이미 인터뷰를 시작했다."""


class NotApprovedYetError(DomainError):
    """승인 전에 후임자 경로를 열었다."""


class GapsRemainError(DomainError):
    """빈 칸이 있는데 확인(accept_gaps) 없이 승인하려 했다. `gaps`는 업무 id → 빈 칸."""

    def __init__(self, gaps: dict[str, list[str]]) -> None:
        self.gaps = gaps
        listed = "; ".join(f"{task}: {', '.join(cells)}" for task, cells in gaps.items())
        super().__init__(f"빈 칸이 있어요 — {listed}")


class DepartureTooSoonError(DomainError):
    """발령일이 너무 가까워 인터뷰할 날이 없다."""


class NoTasksError(DomainError):
    """업무 없이 인터뷰를 시작하려 했다."""


class InvalidHandoverError(DomainError):
    """인수인계를 만들거나 바꿀 수 없는 입력. 메시지는 사용자용 문장."""


class MovedReadOnlyError(DomainError):
    """발령 뒤(`moved` 단계)에 전임자가 쓰기를 시도했다(§8-2·§8-8)."""


class ExportUnavailableError(DomainError):
    """HWPX 엔진 파일이 없어 내보내기를 할 수 없다(503)."""


class ExportFailedError(DomainError):
    """HWPX 내보내기 실패 또는 타임아웃(503)."""


# ── 엔티티 ────────────────────────────────────────────────────────────────


Box = tuple[float, float, float, float]  # 쪽 크기에 대한 0~1 비율(x0, y0, x1, y1), 왼쪽 위 원점
MAX_JOINED_BLOCKS = 3  # 인용이 이어진 블록에 걸치면 이만큼까지 합쳐 본다


@dataclass(slots=True)
class DocumentBlock:
    """쪽 그림 변환이 찾은 글 블록(문단·표·그림) 하나. 질문이 짚는 곳의 상자가 된다."""

    page: int = 1  # 1부터
    block: int = 1  # 그 쪽 안에서 1부터
    kind: str = "text"  # text | table | figure
    box: Box = (0.0, 0.0, 1.0, 1.0)
    text: str = ""


@dataclass(frozen=True, slots=True)
class BlockMatch:
    block: int
    kind: str
    box: Box


@dataclass(slots=True)
class HandoverDocument:
    """올린 문서의 메타 정보. 바이트는 저장소에 `key`로 따로 둔다."""

    id: str = ""
    key: str = ""
    name: str = ""
    kind: DocumentKind = DocumentKind.OTHER
    content_type: str = "application/octet-stream"
    pages: int = 0  # 쪽 그림 변환을 붙이면 채운다
    status: DocumentStatus = DocumentStatus.READY
    # 쪽마다 글자(1쪽이 [0]). 쪽 그림 변환이 채우고, 질문 만들기·근거 검사가 읽는다
    page_texts: list[str] = field(default_factory=list)
    # 쪽 그림 변환이 찾은 글 블록(모든 쪽). 질문의 짚을 곳 상자를 정할 때 쓴다
    blocks: list[DocumentBlock] = field(default_factory=list)

    def find_block(self, page: int, excerpt: str) -> BlockMatch | None:
        """그 쪽에서 `excerpt`가 들어 있는 블록. 띄어쓰기·줄바꿈은 무시하고, 한 블록에 없으면
        이어진 블록 2~3개를 합쳐 본다(상자도 합친다). 못 찾으면 None."""
        needle = _compact(excerpt)
        if not needle:
            return None
        mine = sorted((b for b in self.blocks if b.page == page), key=lambda b: b.block)
        for size in range(1, MAX_JOINED_BLOCKS + 1):
            for start in range(len(mine) - size + 1):
                run = mine[start : start + size]
                if needle in "".join(_compact(b.text) for b in run):
                    first = run[0]
                    kind = first.kind if size == 1 else "text"
                    return BlockMatch(block=first.block, kind=kind, box=_union(b.box for b in run))
        return None


@dataclass(slots=True)
class HandoverTask:
    id: str = ""
    name: str = ""
    order: int = 0  # 1부터. 중요도 순서("후임자가 가장 헷갈릴 업무"가 1)
    source: TaskSource = TaskSource.DOCUMENT


@dataclass(slots=True)
class QuestionAnchor:
    """질문이 짚는 문서의 한 곳. `box`는 쪽 그림 변환이 붙기 전까지 None."""

    document_id: str = ""
    page: int = 1
    excerpt: str = ""
    label: str = ""
    block: int | None = None
    box: tuple[float, float, float, float] | None = None
    region_kind: str = "text"  # 짚은 블록의 종류: text | table | figure


@dataclass(slots=True)
class Turn:
    id: str = ""
    kind: TurnKind = TurnKind.MAIN
    prompt: str = ""
    quote: str | None = None  # 꼬리질문이 인용한 직전 답의 표현(직전 답에 글자 그대로 있음)
    transcript: str | None = None
    answer_id: str | None = None

    @property
    def answered(self) -> bool:
        return self.transcript is not None


@dataclass(slots=True)
class HandoverQuestion:
    id: str = ""
    task_id: str = ""
    kind: QuestionKind = QuestionKind.EXCEPTION
    scheduled_date: date | None = None
    order: int = 0  # 같은 날 안의 순서(작을수록 앞). 맨 앞에 넣을 때는 가장 작은 값보다 작게
    anchor: QuestionAnchor | None = None
    turns: list[Turn] = field(default_factory=list)
    status: QuestionStatus = QuestionStatus.PENDING
    reask_of: str | None = None  # 원래 문장 id (reask 질문일 때)

    @property
    def prompt(self) -> str:
        return self.turns[0].prompt if self.turns else ""

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    @property
    def is_done(self) -> bool:
        return self.status in DONE_STATUSES

    def follow_up_count(self) -> int:
        return sum(1 for t in self.turns if t.kind is TurnKind.FOLLOW_UP)

    def can_follow_up(self) -> bool:
        return self.follow_up_count() < MAX_FOLLOW_UPS

    def turn(self, turn_id: str) -> Turn:
        for t in self.turns:
            if t.id == turn_id:
                return t
        raise TurnNotFoundError(f"질문 {self.id}에 턴 {turn_id}가 없습니다")

    def turn_index(self, turn_id: str) -> int:
        return next(i for i, t in enumerate(self.turns) if t.id == turn_id)

    def add_follow_up(self, prompt: str, quote: str) -> Turn:
        """방금 답한 턴의 인용으로 꼬리질문을 더한다. 인용이 직전 답에 글자 그대로 있어야 한다."""
        last = self.turns[-1] if self.turns else None
        if last is None or last.transcript is None or quote not in last.transcript:
            raise InvalidTransitionError("꼬리질문의 인용이 직전 답에 없습니다")
        if not self.can_follow_up():
            raise InvalidTransitionError("꼬리질문은 질문당 최대 2개입니다")
        turn = Turn(
            id=f"{self.id}-t{len(self.turns) + 1}",
            kind=TurnKind.FOLLOW_UP,
            prompt=prompt,
            quote=quote,
        )
        self.turns.append(turn)
        return turn


@dataclass(slots=True)
class DocumentChanges:
    """답 하나가 인수인계서에 낸 변화. 같은 답을 다시 보내면 이 값을 그대로 돌려준다."""

    task_id: str = ""
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    dropped: int = 0  # 근거 검사에서 버린 AI 문장 수
    raw: int = 0  # 원문 그대로 넣은 문장 수


@dataclass(slots=True)
class HandoverAnswer:
    id: str = ""
    question_id: str = ""
    turn_id: str = ""
    transcript: str = ""
    has_audio: bool = False
    audio_key: str | None = None
    duration_ms: int | None = None
    client_attempt_id: str | None = None
    answered_at: datetime | None = None
    changes: DocumentChanges | None = None
    masked: bool = False
    pii_check: bool = False


@dataclass(slots=True)
class SentenceBasis:
    answer_id: str = ""
    question_id: str = ""
    turn_id: str = ""
    quote: str = ""
    start_ms: int | None = None  # 녹음 안의 위치. 타자 답이면 None
    end_ms: int | None = None


@dataclass(slots=True)
class HandoverSentence:
    id: str = ""
    task_id: str = ""
    section: Section = Section.PROCEDURE
    text: str = ""
    basis: list[SentenceBasis] = field(default_factory=list)
    edited: bool = False
    original_text: str | None = None
    raw: bool = False
    masked: bool = False
    pii_check: bool = False
    changed_after_approval: bool = False
    added_on: date | None = None

    def edit(self, text: str, *, approved: bool) -> None:
        """전임자가 직접 고친다. 근거는 그대로, 처음 고칠 때의 문장을 `original_text`에 남긴다."""
        if self.original_text is None:
            self.original_text = self.text
        self.text = text
        self.edited = True
        self.raw = False
        self.masked = False
        self.pii_check = False
        if approved:
            self.changed_after_approval = True


@dataclass(slots=True)
class VoiceEditSentenceDraft:
    """말로 고치기 AI가 제안한 문장(section·text만; 근거·id는 반영 단계에서 붙인다)."""

    section: str
    text: str


@dataclass(slots=True)
class VoiceEditProposal:
    """말로 고치기 제안(POST voice-edit 응답). `applied`가 True이면 이미 반영됐다."""

    id: str = ""
    task_id: str = ""
    instruction: str = ""  # 받아쓰기 결과
    sentence_ids: list[str] = field(default_factory=list)  # 선택한 문장 ids
    before: list[HandoverSentence] = field(default_factory=list)  # 선택 당시 스냅샷
    after: list[VoiceEditSentenceDraft] = field(default_factory=list)
    fallback: bool = False
    audio_id: str | None = None  # 저장된 녹음 id
    created_at: datetime | None = None
    applied: bool = False
    client_attempt_id: str | None = None  # 중복 제안 방지(기본값 있어야 옛 파일 호환)


class ProposalNotFoundError(DomainError):
    """말로 고치기 제안이 없다."""


class ProposalStaleError(DomainError):
    """제안 뒤 선택 문장이 바뀌거나 지워졌다."""


class AskStatus(StrEnum):
    ANSWERED = "answered"
    FORWARDED = "forwarded"


@dataclass(slots=True)
class SuccessorAsk:
    """후임자가 인수인계서에 물은 것."""

    id: str = ""
    question: str = ""
    status: AskStatus = AskStatus.FORWARDED
    answer: str | None = None
    sentence_ids: list[str] = field(default_factory=list)
    forwarded_question_id: str | None = None
    asked_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PlanSummary:
    questions_per_day: int
    suggested_per_day: int
    total_questions: int
    answered: int
    days: int
    finish_date: date | None


@dataclass(slots=True)
class Handover:
    id: str = ""
    title: str = ""
    owner_name: str = ""
    departure_date: date | None = None
    created_at: datetime | None = None
    owner_token: str = ""
    successor_token: str = ""
    demo: bool = False
    demo_seed: bool = False  # 시드가 만든 것(다시 시드할 때 바꿔 끼운다)
    day_offset: int = 0
    started_on: date | None = None
    questions_per_day: int = DEFAULT_PER_DAY
    tasks_status: TasksStatus = TasksStatus.READY
    documents: list[HandoverDocument] = field(default_factory=list)
    tasks: list[HandoverTask] = field(default_factory=list)
    questions: list[HandoverQuestion] = field(default_factory=list)
    answers: list[HandoverAnswer] = field(default_factory=list)
    sentences: list[HandoverSentence] = field(default_factory=list)
    asks: list[SuccessorAsk] = field(default_factory=list)
    voice_edit_proposals: list[VoiceEditProposal] = field(default_factory=list)
    approved_at: datetime | None = None
    next_numbers: dict[str, int] = field(default_factory=dict)
    version: int = 0

    # ── id ──
    def new_id(self, prefix: str) -> str:
        """이 인수인계 안에서만 쓰는 짧은 id(q1, a19, s31 …)."""
        number = self.next_numbers.get(prefix, 0) + 1
        self.next_numbers[prefix] = number
        return f"{prefix}{number}"

    # ── 날짜와 단계 ──
    @property
    def complete_by(self) -> date | None:
        if self.departure_date is None:
            return None
        return self.departure_date - timedelta(days=PREVIEW_DAYS)

    @property
    def approved(self) -> bool:
        return self.approved_at is not None

    def today(self, real_today: date) -> date:
        return real_today + timedelta(days=self.day_offset)

    def day_index(self, today: date) -> int:
        """인터뷰 몇째 날인가(1부터). 시작 전이면 0."""
        if self.started_on is None:
            return 0
        return (today - self.started_on).days + 1

    def phase(self, today: date) -> Phase:
        """§8-2 표."""
        if self.approved:
            if self.departure_date is not None and today >= self.departure_date:
                return Phase.MOVED
            return Phase.PREVIEW
        if self.started_on is None:
            return Phase.SETUP
        complete_by = self.complete_by
        if (complete_by is not None and today >= complete_by) or not self._open_interview():
            return Phase.REVIEW
        return Phase.INTERVIEW

    def _open_interview(self) -> list[HandoverQuestion]:
        return [q for q in self.questions if q.is_open and q.kind is not QuestionKind.SUCCESSOR]

    # ── 찾기 ──
    def question(self, question_id: str) -> HandoverQuestion:
        for q in self.questions:
            if q.id == question_id:
                return q
        raise QuestionNotFoundError(f"인수인계 {self.id}에 질문 {question_id}가 없습니다")

    def task(self, task_id: str) -> HandoverTask | None:
        return next((t for t in self.tasks if t.id == task_id), None)

    def sentence(self, sentence_id: str) -> HandoverSentence:
        for s in self.sentences:
            if s.id == sentence_id:
                return s
        raise SentenceNotFoundError(f"문장 {sentence_id}가 없습니다")

    def answer(self, answer_id: str) -> HandoverAnswer | None:
        return next((a for a in self.answers if a.id == answer_id), None)

    def voice_edit_proposal(self, proposal_id: str) -> VoiceEditProposal:
        for p in self.voice_edit_proposals:
            if p.id == proposal_id:
                return p
        raise ProposalNotFoundError(f"제안 {proposal_id}가 없습니다")

    def queue(self) -> list[HandoverQuestion]:
        """날짜순, 같은 날 안에서는 순서대로."""
        return sorted(self.questions, key=lambda q: (q.scheduled_date or date.max, q.order))

    def questions_on(self, day: date) -> list[HandoverQuestion]:
        return [q for q in self.queue() if q.scheduled_date == day]

    # ── 토큰 ──
    def role_for(self, token: str) -> Role | None:
        """토큰이 누구의 것인가. 시간 차로 값이 새지 않게 비교한다."""
        given = token.encode("utf-8", "replace")
        if _same(given, self.owner_token):
            return Role.OWNER
        if _same(given, self.successor_token):
            return Role.SUCCESSOR
        return None

    # ── 진행률 ──
    def progress(self, task_id: str | None = None) -> int:
        """답했거나 "해당 없음"인 질문의 비율(0~100). 후임자가 넘긴 질문은 세지 않는다."""
        mine = [
            q
            for q in self.questions
            if q.kind is not QuestionKind.SUCCESSOR and (task_id is None or q.task_id == task_id)
        ]
        if not mine:
            return 0
        return round(100 * sum(1 for q in mine if q.is_done) / len(mine))

    def plan(self, today: date) -> PlanSummary:
        per_day = self.questions_per_day
        interview = [q for q in self.questions if q.kind is not QuestionKind.SUCCESSOR]
        if self.started_on is None:
            total = len(self.tasks) * len(INTERVIEW_KINDS)
            remaining = total
            days = math.ceil(total / per_day) if total else 0
            finish = today + timedelta(days=days - 1) if days else None
        else:
            total = len(interview)
            remaining = sum(1 for q in interview if q.is_open)
            dates = [q.scheduled_date for q in interview if q.scheduled_date is not None]
            finish = max(dates) if dates else None
            days = (finish - self.started_on).days + 1 if finish else 0
        complete_by = self.complete_by
        days_left = max(1, (complete_by - today).days) if complete_by else 1
        suggested = min(MAX_PER_DAY, max(MIN_PER_DAY, math.ceil(remaining / days_left)))
        return PlanSummary(
            questions_per_day=per_day,
            suggested_per_day=suggested,
            total_questions=total,
            answered=sum(1 for q in interview if q.is_done),
            days=days,
            finish_date=finish,
        )

    # ── 계획·시작 ──
    def set_tasks(self, entries: list[tuple[str | None, str]]) -> None:
        """업무 목록을 교체한다(setup 단계에서만). entries = [(id | None, name), ...]."""
        if self.started_on is not None:
            raise AlreadyStartedError("인터뷰를 시작한 뒤에는 업무를 고칠 수 없어요.")
        if not entries:
            raise NoTasksError("업무가 없어요.")
        existing = {t.id: t for t in self.tasks}
        result: list[HandoverTask] = []
        for order, (task_id, raw_name) in enumerate(entries, start=1):
            name = raw_name.strip()
            if not 1 <= len(name) <= 50:
                raise InvalidHandoverError("업무 이름은 1~50자로 써 주세요.")
            if task_id is not None and task_id not in existing:
                raise InvalidHandoverError(f"없는 업무 id예요: {task_id}")
            if task_id is not None:
                t = existing[task_id]
                t.name = name
                t.order = order
                result.append(t)
            else:
                result.append(
                    HandoverTask(
                        id=self.new_id("t"),
                        name=name,
                        order=order,
                        source=TaskSource.MANUAL,
                    )
                )
        # 중복 이름 제거(뒤에 오는 것 제거)
        seen: set[str] = set()
        deduped: list[HandoverTask] = []
        for t in result:
            if t.name not in seen:
                seen.add(t.name)
                deduped.append(t)
        for order, t in enumerate(deduped, start=1):
            t.order = order
        self.tasks = deduped

    def skip(self, question_id: str, reason: str, today: date) -> HandoverQuestion:
        """질문을 나중에(skipped) 또는 해당 없음(not_applicable)으로 처리한다."""
        q = self.question(question_id)
        if not q.is_open:
            raise InvalidTransitionError("이미 끝난 질문이에요.")
        if reason == "later":
            q.status = QuestionStatus.SKIPPED
            if self.phase(today) is not Phase.REVIEW:
                next_day = today + timedelta(days=1)
                q.scheduled_date = next_day
                others = [x.order for x in self.questions if x.id != q.id]
                q.order = (min(others) - 1) if others else 0
        elif reason == "not_applicable":
            q.status = QuestionStatus.NOT_APPLICABLE
        else:
            raise InvalidHandoverError(f"알 수 없는 이유예요: {reason}")
        return q

    def change_plan(self, per_day: int, today: date) -> None:
        """하루 질문 수를 바꾼다. 내일 몫부터 다시 나눈다(오늘 몫은 그대로)."""
        if not MIN_PER_DAY <= per_day <= MAX_PER_DAY:
            raise InvalidHandoverError(
                f"하루 질문 수는 {MIN_PER_DAY}~{MAX_PER_DAY}개로 정해 주세요."
            )
        self.questions_per_day = per_day
        if self.started_on is None:
            return
        later = [
            q for q in self.queue() if q.is_open and q.scheduled_date and q.scheduled_date > today
        ]
        distribute(later, today + timedelta(days=1), per_day)

    def start(self, questions: Sequence[HandoverQuestion], today: date) -> None:
        """질문을 받아 인터뷰를 시작한다. 날짜가 비어 있는 질문이 하나라도 있으면 전부 오늘부터 나눈다."""
        if self.started_on is not None:
            raise AlreadyStartedError("이미 인터뷰를 시작했어요.")
        if not self.tasks:
            raise NoTasksError("업무가 없어요.")
        self.questions = list(questions)
        self.started_on = today
        if any(q.scheduled_date is None for q in self.questions):
            distribute(self.queue_by_order(), today, self.questions_per_day)

    def queue_by_order(self) -> list[HandoverQuestion]:
        return sorted(self.questions, key=lambda q: q.order)

    def roll_over(self, today: date) -> bool:
        """오늘 전에 배정됐는데 아직 답하지 않은 질문이 있으면, 남은 질문을 오늘부터 다시 나눈다.

        밀린 질문이 오늘 몫 맨 앞에 오고 뒤 질문이 하루씩 밀린다(하루 몫 수는 그대로). 바뀌었으면 True.
        """
        if self.started_on is None:
            return False
        overdue = any(
            q.is_open and q.scheduled_date is not None and q.scheduled_date < today
            for q in self.questions
        )
        if not overdue:
            return False
        pending = [q for q in self.queue() if q.is_open]
        pending.sort(key=lambda q: q.status is not QuestionStatus.SKIPPED)
        done_today = sum(
            1
            for q in self.questions
            if q.scheduled_date == today and not q.is_open and q.kind is not QuestionKind.SUCCESSOR
        )
        distribute(pending, today, self.questions_per_day, self.questions_per_day - done_today)
        return True

    def put_first_today(self, question: HandoverQuestion, today: date) -> None:
        """오늘 몫 맨 앞에 넣는다(후임자가 넘긴 질문)."""
        orders = [q.order for q in self.questions]
        question.order = (min(orders) - 1) if orders else 0
        question.scheduled_date = today
        self.questions.append(question)

    # ── 인수인계서 ──
    def task_sentences(self, task_id: str) -> list[HandoverSentence]:
        return [s for s in self.sentences if s.task_id == task_id]

    def gaps(self, task_id: str) -> list[Section]:
        """아직 문장이 없는 칸."""
        filled = {s.section for s in self.task_sentences(task_id)}
        return [section for section in SECTIONS if section not in filled]

    def all_gaps(self) -> dict[str, list[str]]:
        found = {t.id: [str(g) for g in self.gaps(t.id)] for t in self.ordered_tasks()}
        return {task: cells for task, cells in found.items() if cells}

    def ordered_tasks(self) -> list[HandoverTask]:
        return sorted(self.tasks, key=lambda t: t.order)

    def remove_sentence(self, sentence_id: str) -> None:
        self.sentence(sentence_id)
        self.sentences = [s for s in self.sentences if s.id != sentence_id]

    def approve(self, *, accept_gaps: bool, now: datetime) -> None:
        """후임자에게 넘긴다. 빈 칸이 있으면 전임자가 확인(accept_gaps)해야 한다."""
        if self.approved:
            return
        if self.started_on is None:
            raise InvalidTransitionError("인터뷰를 시작하기 전에는 승인할 수 없어요.")
        gaps = self.all_gaps()
        if gaps and not accept_gaps:
            raise GapsRemainError(gaps)
        self.approved_at = now


# ── 규칙 ──────────────────────────────────────────────────────────────────


def distribute(
    questions: Iterable[HandoverQuestion],
    first_day: date,
    per_day: int,
    first_day_room: int | None = None,
) -> None:
    """질문을 순서대로 하루 `per_day`개씩 날짜에 배분한다. 첫날은 `first_day_room`개만."""
    day = first_day
    room = per_day if first_day_room is None else first_day_room
    for question in questions:
        while room <= 0:
            day += timedelta(days=1)
            room = per_day
        question.scheduled_date = day
        room -= 1


def check_departure(departure: date, today: date) -> None:
    if departure < today + timedelta(days=MIN_DAYS_BEFORE_DEPARTURE):
        raise DepartureTooSoonError(
            f"발령일은 오늘부터 {MIN_DAYS_BEFORE_DEPARTURE}일 뒤 이후여야 해요."
        )


_ANSWER_NOISE = re.compile(r"[\s.,!?~…·'\"]+")
_NONE_ANSWER = re.compile(
    r"^(?:네|예|아니요|아뇨|음|글쎄요)?"
    r"(?:딱히|특별히|따로|별로|전혀|더는|더|이제|그다지)?"
    r"(?:(?:그런|정해진|기억나는|생각나는|특별한|별다른|다른|덧붙일|더할)"
    r"(?:건|거|게|것은|것도|일은|일도|점은)?)?"
    r"(?:딱히|특별히|따로|별로|전혀|더는|더)?"
    r"(?:없어요|없습니다|없음|없었어요|없었습니다|없네요|없는데요|없어|없다)$"
)
_CLOSING_ANSWER = re.compile(
    r"^(?:네|예|음|아|글쎄요)*"
    r"(?:"
    r"(?:그게|이게)(?:다|전부)(?:예요|에요|이에요|입니다|요|임)?"
    r"|(?:딱)?그정도(?:예요|에요|입니다|요|임)?"
    r"|이상(?:이에요|입니다|이요|임)"
    r"|맞아요|맞습니다|그래요|그렇습니다|그렇죠"
    r"|(?:잘)?모르겠(?:어요|습니다|네요)"
    r"|(?:잘)?기억이(?:잘)?안나(?:요|네요|는데요)|기억이(?:잘)?안납니다"
    r"|(?:그건|그거는|그것도|그건뭐)?(?:그때그때|상황마다|경우마다|사람마다|때마다)"
    r"(?:달라요|다릅니다|다르죠|달라서요)"
    r"|케이스바이케이스(?:예요|에요|입니다|죠|요)?"
    r")?$"
)


def _answer_compact(text: str) -> str:
    return _ANSWER_NOISE.sub("", text)


def is_none_answer(text: str) -> bool:
    """ "없어요"류 답인가(그러면 꼬리질문을 더 내지 않는다).

    답 전체가 "없다"는 말일 때만이다("딱히 정해진 건 없어요"). "예외는 없어요. 다만 …"처럼 앞뒤에
    내용이 붙으면 아니다."""
    return bool(_NONE_ANSWER.match(_answer_compact(text)))


def is_closing_answer(text: str) -> bool:
    """내용 없이 맺거나 받기만 하는 답인가("네 그게 다예요", "그 정도예요", "그건 그때그때 달라요").

    답 전체가 그 말일 때만이다. 인수인계서에 문장을 남기지 않는다(본 질문이면 꼬리질문은 낼 수 있다)."""
    compact = _answer_compact(text)
    return bool(compact) and bool(_CLOSING_ANSWER.match(compact))


SUBSTANTIVE_MIN_CHARS = 40


def looks_substantive(text: str) -> bool:
    """정리할 내용이 있어 보이는 답인가: 숫자, 부서·직책 이름, 또는 (공백·문장부호를 뺀) 40자 넘음.

    실제 AI가 "남길 게 없다"(빈 목록)고 해도 이런 답이면 대역으로 넘겨 노하우를 버리지 않는다."""
    if any(ch.isdigit() for ch in text):
        return True
    if extract_organizations(text) or extract_titles(text):
        return True
    return len(_answer_compact(text)) > SUBSTANTIVE_MIN_CHARS


NONE_SENTENCE = "없음(전임자 답)"


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _union(boxes: Iterable[Box]) -> Box:
    listed = list(boxes)
    return (
        min(b[0] for b in listed),
        min(b[1] for b in listed),
        max(b[2] for b in listed),
        max(b[3] for b in listed),
    )


def _same(given: bytes, expected: str) -> bool:
    if not given or not expected:
        return False
    return secrets.compare_digest(given, expected.encode("utf-8"))


# ── HWPX 블록 생성 ────────────────────────────────────────────────────────


DRAFT_LINE = "초안 — 전임자 승인 전"
NO_ANSWER = "(아직 답 없음)"
SECTION_LABELS: dict[Section, str] = {
    Section.PROCEDURE: "절차",
    Section.EXCEPTIONS: "예외와 판단 기준",
    Section.PEOPLE: "협의할 사람",
    Section.SCHEDULE: "연간 일정",
    Section.MISTAKES: "자주 하는 실수",
}
_EXPORT_TZ = timezone(timedelta(hours=9))  # 기관 현지 날짜(Asia/Seoul)
_FACE = "맑은 고딕"


def _dotted(day: date) -> str:
    """공문서 날짜 표기: 2026. 12. 3."""
    return f"{day.year}. {day.month}. {day.day}."


def _sentence_line(sentence: HandoverSentence) -> str:
    """후임자 화면과 같은 문장(이미 가려진 글)에 표시를 글로 붙인다."""
    text = sentence.text
    if sentence.raw:
        text += " (정리 안 됨)"
    elif sentence.edited:
        text += " (전임자 수정)"
    if sentence.changed_after_approval:
        text += " (승인 후 바뀜)"
    return f"• {text}"


def _section_text(handover: Handover, task_id: str, section: Section) -> str:
    lines = [_sentence_line(s) for s in handover.task_sentences(task_id) if s.section is section]
    return "\n".join(lines) if lines else NO_ANSWER


def handover_to_blocks(handover: Handover, today: date) -> list[dict[str, object]]:
    """인수인계서를 사무인계인수서 서식의 HWPX 블록 목록으로 바꾼다. 외부 의존 없는 순수 함수.

    블록 형식은 tools/hwpx_engine/build.mjs 머리 주석을 따른다.
    1쪽: 제목, (승인 전이면) 초안 표시, 기본 정보 표, 업무 현황 표.
    2쪽부터: 업무마다 구분|내용 표, 맺음말, 날짜, 서명 표, 꼬리말.
    """
    approved = handover.approved_at is not None
    approved_day = (
        _dotted(handover.approved_at.astimezone(_EXPORT_TZ).date())
        if handover.approved_at
        else "승인 전"
    )
    departure = _dotted(handover.departure_date) if handover.departure_date else "미정"
    tasks = handover.ordered_tasks()

    blocks: list[dict[str, object]] = [
        {
            "type": "style",
            "title": {"face": _FACE, "size": 2200, "bold": True},
            "heading": {"face": _FACE, "size": 1250, "bold": True},
            "body": {"face": _FACE, "size": 1000},
            "header_fill": "#e6ebf2",
            "margins_mm": {"left": 20, "right": 20, "top": 20, "bottom": 18},
            "line_spacing": 150,
            "header_mm": 8,
            "footer_mm": 8,
            "trim_end": True,
        },
        {"type": "title", "text": "사 무 인 계 인 수 서", "align": "center"},
        {"type": "meta", "text": "IT다 인수인계서", "align": "center"},
    ]
    if not approved:
        blocks.append({"type": "paragraph", "text": DRAFT_LINE, "bold": True, "align": "center"})

    # 기본 정보 (라벨|값|라벨|값)
    blocks.append({"type": "heading", "text": "기본 정보", "keep_next": True})
    blocks.append(
        {
            "type": "table",
            "widths": [1.2, 2.3, 1.2, 2.3],
            "row_heights_mm": [9] * 4,
            "cell_align": "left",
            "rows": [
                ["업무", handover.title, "", ""],
                ["인계자", handover.owner_name, "인수자", ""],
                ["발령일", departure, "인계인수일", approved_day],
                ["작성일", _dotted(today), "상태", "승인 완료" if approved else "초안(승인 전)"],
            ],
            "roles": [["label", "text", "label", "text"]] * 4,
            "merges": [[0, 1, 0, 3]],
        }
    )

    # 1. 업무 현황
    summary_rows: list[list[str]] = []
    for number, task in enumerate(tasks, start=1):
        filled = len(handover.task_sentences(task.id))
        gaps = len(handover.gaps(task.id))
        summary_rows.append([str(number), task.name, f"{filled}문장", f"{gaps}칸"])
    blocks.append({"type": "heading", "text": "1. 업무 현황", "keep_next": True})
    blocks.append(
        {
            "type": "table",
            "widths": [0.7, 4.6, 1.3, 1.1],
            "row_heights_mm": [8] * (len(summary_rows) + 1),
            "cell_align": "left",
            "rows": [["순번", "업무", "정리된 내용", "빈 칸"], *summary_rows],
            "roles": [["header"] * 4, *[["text"] * 4] * len(summary_rows)],
            "aligns": [[], *[["center", "left", "center", "center"]] * len(summary_rows)],
        }
    )
    blocks.append({"type": "page_break"})

    # 2. 업무별 인수인계 사항
    blocks.append({"type": "heading", "text": "2. 업무별 인수인계 사항", "keep_next": True})
    for number, task in enumerate(tasks, start=1):
        blocks.append(
            {"type": "heading", "text": f"2-{number}. {task.name}", "size": 11, "keep_next": True}
        )
        blocks.append(
            {
                "type": "table",
                "widths": [1, 4],
                "row_heights_mm": [8] * (len(SECTIONS) + 1),
                "cell_align": "left",
                "rows": [
                    ["구분", "내용"],
                    *[
                        [SECTION_LABELS[section], _section_text(handover, task.id, section)]
                        for section in SECTIONS
                    ],
                ],
                "roles": [["header", "header"], *[["label", "text"]] * len(SECTIONS)],
            }
        )

    # 맺음말과 서명
    blocks.append({"type": "paragraph", "text": ""})
    blocks.append(
        {
            "type": "paragraph",
            "text": "위와 같이 인계인수합니다.",
            "align": "center",
            "keep_next": True,
        }
    )
    blocks.append(
        {
            "type": "paragraph",
            "text": f"{today.year}년 {today.month}월 {today.day}일",
            "align": "center",
            "keep_next": True,
        }
    )
    blocks.append({"type": "paragraph", "text": "", "keep_next": True})
    blocks.append(
        {
            "type": "table",
            "widths": [1.1, 2.2, 1.4, 1.6, 1.6],
            "row_heights_mm": [8, 12, 12, 12],
            "cell_align": "left",
            "rows": [
                ["구분", "소속", "직위", "성명", "서명(인)"],
                ["인계자", "", "", handover.owner_name, ""],
                ["인수자", "", "", "", ""],
                ["입회자", "", "", "", ""],
            ],
            "roles": [["header"] * 5, *[["label", "text", "text", "text", "text"]] * 3],
            "aligns": [[], *[["center"] * 5] * 3],
        }
    )
    blocks.append(
        {
            "type": "meta",
            "text": "IT다로 작성 · 문장마다 전임자의 답이 근거로 남아 있습니다",
            "align": "right",
        }
    )
    return blocks
