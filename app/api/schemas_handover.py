"""넘겨줘 요청·응답 스키마(API.md §8). 필드 이름은 §8 그대로다."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

PhaseValue = Literal["setup", "interview", "review", "preview", "moved"]
DocumentKindValue = Literal[
    "duty_table", "manual", "previous_handover", "memo_list", "complaint_log", "law", "other"
]
QuestionKindValue = Literal[
    "exception", "people", "schedule", "mistake", "practice", "reask", "successor"
]
QuestionStatusValue = Literal["pending", "answered", "skipped", "not_applicable"]
SectionValue = Literal["procedure", "exceptions", "people", "schedule", "mistakes"]


# ── 요청 ──


class PlanIn(BaseModel):
    questions_per_day: int = Field(ge=1, le=10)


class TaskIn(BaseModel):
    id: str | None = None
    name: str = Field(min_length=1, max_length=50)


class SetTasksIn(BaseModel):
    tasks: list[TaskIn]


class ReaskIn(BaseModel):
    note: str = Field(default="", max_length=500)


class SkipIn(BaseModel):
    reason: Literal["later", "not_applicable"]


class SentenceEditIn(BaseModel):
    text: str = Field(description="빈 글이면 그 문장을 지운다(204)")


class ApproveIn(BaseModel):
    accept_gaps: bool = False


class SuccessorAskIn(BaseModel):
    question: str = Field(min_length=1, max_length=500)


# ── Handover ──


class HandoverDocumentOut(BaseModel):
    id: str
    name: str
    kind: DocumentKindValue
    pages: int
    status: Literal["ready", "failed"]


class HandoverTaskOut(BaseModel):
    id: str
    name: str
    order: int
    source: Literal["document", "manual"]
    progress: int


class PlanOut(BaseModel):
    questions_per_day: int
    suggested_per_day: int
    total_questions: int
    answered: int
    days: int
    finish_date: date | None


class HandoverOut(BaseModel):
    id: str
    title: str
    owner_name: str
    departure_date: date | None
    complete_by: date | None
    today: date
    day_index: int
    phase: PhaseValue
    demo: bool
    documents: list[HandoverDocumentOut]
    tasks_status: Literal["ready", "failed"]
    tasks: list[HandoverTaskOut]
    plan: PlanOut
    progress: int
    owner_token: str | None = None
    successor_token: str | None = None
    successor_url: str | None = None
    approved_at: datetime | None = None
    created_at: datetime | None


# ── 오늘의 질문 ──


class AnchorOut(BaseModel):
    kind: Literal["region"] = "region"
    document_id: str
    page: int
    block: int | None
    region_kind: Literal["text", "table", "figure"] = "text"
    box: list[float] | None
    label: str
    excerpt: str


class TurnOut(BaseModel):
    id: str
    kind: Literal["main", "follow_up"]
    prompt: str
    quote: str | None
    status: Literal["pending", "answered"]
    transcript: str | None
    speech_url: str


class TodayQuestionOut(BaseModel):
    id: str
    task_id: str
    task_name: str
    kind: QuestionKindValue
    status: QuestionStatusValue
    scheduled_date: date | None
    anchor: AnchorOut | None
    turns: list[TurnOut]


class TodayOut(BaseModel):
    today: date
    day_index: int
    estimated_minutes: int
    done: int
    total: int
    questions: list[TodayQuestionOut]


class DocumentChangesOut(BaseModel):
    task_id: str
    added: list[str]
    updated: list[str]
    dropped: int
    raw: int


class AnswerOut(BaseModel):
    question_id: str
    turn_id: str
    answer_id: str
    transcript: str
    masked: bool = False
    pii_check: bool = False
    next_turn: TurnOut | None
    question_done: bool
    document_changes: DocumentChangesOut | None
    progress: int


# ── 인수인계서 ──


class BasisOut(BaseModel):
    answer_id: str
    question_id: str
    turn_id: str
    quote: str
    start_ms: int | None
    end_ms: int | None


class SentenceOut(BaseModel):
    id: str
    text: str
    basis: list[BasisOut]
    edited: bool
    original_text: str | None
    raw: bool
    masked: bool
    pii_check: bool
    changed_after_approval: bool
    added_on: date | None
    is_new_today: bool


class SectionsOut(BaseModel):
    procedure: list[SentenceOut]
    exceptions: list[SentenceOut]
    people: list[SentenceOut]
    schedule: list[SentenceOut]
    mistakes: list[SentenceOut]


class DocumentTaskOut(BaseModel):
    task_id: str
    name: str
    progress: int
    sections: SectionsOut
    gaps: list[SectionValue]


class ApprovalNotesOut(BaseModel):
    gaps: int
    raw_sentences: int
    pii_check_sentences: int
    audio_pii_notice: bool = True


class HandoverDocumentViewOut(BaseModel):
    handover_id: str
    today: date
    progress: int
    approved_at: datetime | None
    approval_notes: ApprovalNotesOut | None = None
    tasks: list[DocumentTaskOut]


# ── 후임자 ──


class SuccessorSentenceOut(BaseModel):
    id: str
    text: str
    basis: list[BasisOut]
    edited: bool
    raw: bool
    masked: bool
    pii_check: bool
    changed_after_approval: bool
    added_on: date | None
    is_new_today: bool


class SuccessorSectionsOut(BaseModel):
    procedure: list[SuccessorSentenceOut]
    exceptions: list[SuccessorSentenceOut]
    people: list[SuccessorSentenceOut]
    schedule: list[SuccessorSentenceOut]
    mistakes: list[SuccessorSentenceOut]


class SuccessorDocumentTaskOut(BaseModel):
    task_id: str
    name: str
    progress: int
    sections: SuccessorSectionsOut
    gaps: list[SectionValue]


class SuccessorDocumentOut(BaseModel):
    handover_id: str
    today: date
    progress: int
    approved_at: datetime | None
    tasks: list[SuccessorDocumentTaskOut]


class AskBasisOut(BaseModel):
    answer_id: str
    quote: str
    start_ms: int | None
    end_ms: int | None


class SuccessorAskOut(BaseModel):
    status: Literal["answered", "forwarded"]
    answer: str | None
    sentences: list[str]
    basis: list[AskBasisOut]
    forwarded_question_id: str | None


class AskedOut(BaseModel):
    question_id: str
    question: str
    status: Literal["pending", "answered"]
    asked_at: datetime | None


# ── 말로 고치기 ──


class VoiceEditSentenceDraftOut(BaseModel):
    section: SectionValue
    text: str


class VoiceEditBeforeOut(BaseModel):
    id: str
    section: SectionValue
    text: str


class VoiceEditProposalOut(BaseModel):
    proposal_id: str
    task_id: str
    instruction: str
    before: list[VoiceEditBeforeOut]
    after: list[VoiceEditSentenceDraftOut]
    fallback: bool


class VoiceEditSentenceOut(BaseModel):
    id: str
    task_id: str
    section: SectionValue
    text: str
    edited: bool
    original_text: str | None
    masked: bool
    pii_check: bool
    changed_after_approval: bool


class VoiceEditApplyOut(BaseModel):
    document_changes: DocumentChangesOut
    sentences: list[VoiceEditSentenceOut]
